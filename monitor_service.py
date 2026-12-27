from __future__ import annotations

import json
import hashlib
import logging
import logging.handlers
import signal
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait
from dataclasses import asdict, replace

from runtime_state import BusyError, LOG_PATH, STOP_PATH, exclusive, pause, paused_until, publish
from switch_guard import SelectionConflict, apply_selection, plan_changes
from mihomo_client import (
    ControllerSettings,
    MihomoClient,
    MihomoError,
    MihomoGlobalProbeError,
)


from settings import CONFIG_PATH, MonitorConfig
from site_rules import Outcome, host_of, rule_for

CACHE_MAX_AGE_SECONDS = 90.0
MAX_PROBE_WORKERS = 8
_VOLATILE_PROXY_FIELDS = frozenset({"alive", "history", "extra"})


def configure_logging() -> None:
    file_handler = logging.handlers.RotatingFileHandler(
        LOG_PATH,
        maxBytes=5 * 1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[file_handler, logging.StreamHandler()],
        force=True,
    )


def cache_node_result(
    node_cache: dict[str, dict[str, object]],
    name: str,
    result: dict[str, object],
    round_id: int,
) -> None:
    """最近一次失败覆盖成功记录，禁止凭失效证据切换。"""
    node_cache[name] = dict(result, checked_at=time.monotonic(), round_id=round_id)


def fresh_cached_candidates(config, current, node_cache, round_id=None):
    now = time.monotonic()
    return sorted(
        (item["delay"], name, item)
        for name in config.candidates
        if name != current
        and (item := node_cache.get(name))
        and item["status"] == "ok"
        and (round_id is None or item["round_id"] == round_id)
        and now - item["checked_at"] <= CACHE_MAX_AGE_SECONDS
    )


def switch_to_best_verified_candidate(
    client, config, current, node_cache, round_id, *, initial, can_write=lambda: True,
):
    """只使用本轮成功候选。手动、自动操作使用同一把锁和回滚逻辑。"""
    with exclusive("selection"):
        for delay, name, item in fresh_cached_candidates(config, current, node_cache, round_id):
            try:
                plan_changes(initial, config.group, name)
            except MihomoError as exc:
                logging.warning("跳过候选：%s", exc)
                continue

            checks = {}

            def verify():
                checks.update(check_websites(client, config))
                require_success(checks)

            try:
                apply_selection(client, config.group, name, initial, verify, can_write)
            except (SelectionConflict, MihomoGlobalProbeError):
                raise
            except MihomoError as exc:
                cache_node_result(node_cache, name, {"status": "failed", "error": str(exc)}, round_id)
                logging.warning("候选复核失败：%s（%s）", name, exc)
                continue
            logging.info("已切换：%s -> %s（%d ms）", current, name, delay)
            return {"selected": name, "delay": delay, "checks": checks, "cache_source": "本轮",
                    "cache_age_seconds": time.monotonic() - item["checked_at"]}
    return None


def check_websites(client, config):
    if not config.advanced_web_probe:
        return {}
    results = {}
    for index, url in enumerate(dict.fromkeys(config.test_urls), 1):
        host = host_of(url)
        try:
            verdict = client.web_probe(url, config.timeout_ms, config.site_rules)
        except MihomoGlobalProbeError as exc:
            verdict = Outcome("unknown", str(exc))
        except MihomoError:
            verdict = Outcome("unknown", "控制器不可用")
        results[f"{index} · {host}"] = asdict(verdict)
    return results


def require_success(checks):
    """权限、服务异常和未知结果优先阻止轮换，不让单个超时掩盖全局问题。"""
    failed = [(key, item) for key, item in checks.items() if item["kind"] != "ok"]
    for key, item in failed:
        if item["kind"] != "transport":
            raise MihomoGlobalProbeError(f"{key} · {item['message']}")
    if failed:
        key, item = failed[0]
        raise MihomoError(f"{key} · {item['message']}")


def resolve_runtime_group(config, groups, proxies=None):
    if config.group and config.group in groups:
        return config.group
    raise MihomoError(f"请指定有效的 Selector 策略组，当前配置：{config.group or '未选择'}")


def _resolve_live_candidates(configured, live_candidates):
    available = list(dict.fromkeys(item["name"] for item in live_candidates))
    if not configured:
        return available, True
    allowed = set(configured)
    return [name for name in available if name in allowed], False


def _live_candidate_signature(
    live_candidates: list[dict[str, str]],
    proxies: dict[str, dict[str, object]] | None,
) -> tuple[tuple[str, str, str], ...]:
    """生成节点名称、来源和实际代理定义的内存指纹。"""
    signature: list[tuple[str, str, str]] = []
    for item in live_candidates:
        name = str(item.get("name") or "")
        definition = (proxies or {}).get(name, {})
        # Mihomo 的 /proxies 会在探测后更新这些运行时状态，不能据此判断订阅定义变化。
        stable_definition = {
            key: value
            for key, value in definition.items()
            if key not in _VOLATILE_PROXY_FIELDS
        }
        try:
            payload = json.dumps(
                stable_definition,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        except (TypeError, ValueError):
            payload = repr(stable_definition).encode("utf-8", errors="replace")
        fingerprint = hashlib.sha256(payload).hexdigest()
        signature.append((name, str(item.get("provider") or ""), fingerprint))
    return tuple(sorted(signature))


class Monitor:
    def __init__(self, config: MonitorConfig, stop_event: threading.Event | None = None):
        self.config = config
        self.stop_event = stop_event or threading.Event()
        settings = ControllerSettings(
            url=config.controller_url,
            socket_path=config.controller_socket,
            pipe_path=config.controller_pipe,
        )
        self.client = MihomoClient(settings, timeout=max(5.0, config.timeout_ms / 1000 + 2.0))
        self.failures = 0
        self.failed_node = ""
        self.round_id = 0
        self.node_cache: dict[str, dict[str, object]] = {}
        self._last_live_signature: tuple[str, tuple[tuple[str, str, str], ...]] | None = None

        self._last_current = ""
        self._standby = []
        self._cursor = 0
        self._cooldown = {}
        self._last_started = 0.0

    def _ranked(self, candidates, current):
        available = set(candidates) - {current}
        warm = [n for n in self._standby if n in available]
        others = [n for n in candidates if n != current and n not in warm]
        self._cursor %= max(len(others), 1)
        ordered = warm + others[self._cursor:] + others[:self._cursor]
        now = time.monotonic()
        return sorted(ordered, key=lambda n: self._cooldown.get(n, 0) > now)

    def check_once(self, allow_switch=True, *, still_current=lambda: True):
        config = self.config
        proxies = self.client.proxies()
        groups = {key: item for key, item in proxies.items() if item.get("type") == "Selector"}
        group = resolve_runtime_group(config, groups)
        current, live = self.client.selector_group_snapshot(group, proxies=proxies)
        candidates, _ = _resolve_live_candidates(config.candidates, live)
        signature = (group, _live_candidate_signature(live, proxies))
        if signature != self._last_live_signature:
            self.node_cache.clear()
            self._standby.clear()
            self._cooldown.clear()
            self.failures = 0
            self._last_live_signature = signature

        if self._last_current and current != self._last_current:
            if allow_switch and config.manual_hold_minutes:
                pause(group, config.manual_hold_minutes)
            self.failures = 0
        self._last_current = current
        now = time.monotonic()
        if self._last_started and now - self._last_started > max(120, config.interval_seconds * 3):
            self.failures = 0
            self._standby.clear()
        self._last_started = now
        self.round_id += 1
        result = {"current": current, "nodes": {}, "switched": False, "eligible": len(candidates)}
        if current and proxies.get(current, {}).get("type", "").casefold() in {
            "direct", "reject", "pass", "compatible", "loadbalance",
        }:
            return dict(result, status="protected", error="当前为直连、拒绝或动态分流，保持原选择")

        if current:
            result["nodes"] = probe_nodes_delays(self.client, config, [current], stop_event=self.stop_event)
            if self.stop_event.is_set():
                return dict(result, status="stopped")
            measured = result["nodes"][current]
            checks = check_websites(self.client, config)
            result["checks"] = checks
            try:
                require_success(checks)
            except MihomoGlobalProbeError as exc:
                self.failures = 0
                return dict(result, status="probe_unavailable", error=str(exc))
            except MihomoError as exc:
                measured.update(status="failed", error=str(exc))
            else:
                if checks and measured["status"] == "failed":
                    self.failures = 0
                    return dict(result, status="probe_unavailable", error="网页可达，初筛失败，请核对分流或 HEAD 支持")
            _log_node_result(current, measured)
            if measured["status"] == "ok":
                self.failures = 0
                return self._healthy(result, measured, candidates, allow_switch)
            result["error"] = measured["error"]

        self.failures = self.failures + 1 if self.failed_node == current else 1
        self.failed_node = current
        result["failures"] = self.failures
        if not allow_switch or config.observe_only:
            return dict(result, status="observing")
        if paused_until(group):
            return dict(result, status="paused")
        if current and self.failures < config.failure_threshold:
            return dict(result, status="failed")
        ordered = self._ranked(candidates, current)
        if not ordered:
            return dict(result, status="no_candidate", error="已选范围内无其他节点")
        deadline = time.monotonic() + min(60, max(10, config.interval_seconds))
        attempts = 0
        switched = None

        def permitted():
            return (not self.stop_event.is_set() and still_current() and not paused_until(group)
                    and time.monotonic() < deadline)

        def assess(name, item):
            nonlocal attempts, switched
            cache_node_result(self.node_cache, name, item, self.round_id)
            if item["status"] != "ok":
                self._cooldown[name] = time.monotonic() + 300
                return False
            if not permitted():
                return True
            try:
                plan_changes(proxies, group, name)
            except MihomoError:
                return False
            attempts += 1
            switched = switch_to_best_verified_candidate(
                self.client, replace(config, candidates=[name]), current, self.node_cache, self.round_id,
                initial=proxies, can_write=permitted,
            )
            if not switched:
                self._cooldown[name] = time.monotonic() + 300
            return bool(switched) or attempts >= 3

        try:
            measured = probe_nodes_delays(self.client, config, ordered[:32], assess, self.stop_event, deadline)
        except MihomoGlobalProbeError as exc:
            return dict(result, status="probe_unavailable", error=str(exc))
        result["nodes"].update(measured)
        if switched:
            self.failures = 0
            self._last_current = switched["selected"]
            if current:
                self._cooldown[current] = time.monotonic() + 300
            result.pop("error", None)
            result["previous_checks"] = result.pop("checks", {})
            return dict(result, status="switched", switched=True, **switched)
        self._cursor += max(1, len(measured))
        return dict(result, status="no_candidate", error="本轮没有可确认的备用节点，保持原选择")

    def _healthy(self, result, measured, candidates, allow_switch):
        size = self.config.standby_count
        if allow_switch and size and not self.config.observe_only and not paused_until(self.config.group):
            # 稳态只刷新备用池，每五轮额外抽样，避免大订阅长期全量探测。
            extra = 5 if self.round_id % 5 == 0 else 0
            names = self._ranked(candidates, result["current"])[:size + extra]
            samples = probe_nodes_delays(self.client, self.config, names, stop_event=self.stop_event)
            result["nodes"].update(samples)
            healthy = []
            for name, item in samples.items():
                if item["status"] == "ok":
                    healthy.append((item["delay"], name))
                else:
                    self._cooldown[name] = time.monotonic() + 300
            self._standby = [name for _, name in sorted(healthy)[:size]]
            self._cursor += extra
            result["standby"] = len(self._standby)
        return dict(result, **measured)


def _delay_probe_target(url: str, strict: bool, rules=None) -> tuple[str, str]:
    """生成可由 Mihomo 独立节点探测的目标与期望状态码。"""
    if not strict:
        return url, ""
    parsed = urllib.parse.urlparse(url)
    if (parsed.hostname or "").lower() == "aistudio.google.com" and parsed.path in {"", "/"}:
        parsed = parsed._replace(path="/welcome")
        return urllib.parse.urlunparse(parsed), "200-299"
    if parsed.hostname == "registry-1.docker.io":
        return url, "200/401"
    expected = rule_for(host_of(url), rules or {}).expected
    return url, "/".join(map(str, expected)) or "200-399"


_POOL = ThreadPoolExecutor(max_workers=MAX_PROBE_WORKERS, thread_name_prefix="delay")


def probe_nodes_delays(client, config: MonitorConfig, nodes, on_result=None, stop_event=None, deadline=None):
    """进程内共享线程池，仅维持一个并发窗口。回调返回 True 后不再等待慢候选。"""
    names = list(dict.fromkeys(nodes))
    urls = list(dict.fromkeys(config.test_urls))
    targets = {url: _delay_probe_target(url, config.advanced_web_probe, config.site_rules) for url in urls}
    queue = iter((name, url) for name in names for url in urls)
    pending, partial, results = {}, {}, {}
    remaining = {name: len(urls) for name in names}

    def stopped():
        return ((stop_event is not None and stop_event.is_set())
                or (deadline is not None and time.monotonic() >= deadline))

    try:
        while not stopped():
            while len(pending) < MAX_PROBE_WORKERS:
                task = next(queue, None)
                if task is None:
                    break
                name, url = task
                target, expected = targets[url]
                future = _POOL.submit(client.test_delay, name, target, config.timeout_ms, expected)
                pending[future] = task
            if not pending:
                break
            done, _ = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
            ready = []
            for future in done:
                name, url = pending.pop(future)
                item = partial.setdefault(name, {"status": "ok", "delays": {}})
                try:
                    delay = future.result()
                    if delay <= 0:
                        raise MihomoError("无有效延迟")
                    item["delays"][url] = delay
                except (MihomoError, OSError, KeyError, ValueError) as exc:
                    item.update(status="failed", error=f"{host_of(url)} 初筛失败（{exc}）")
                remaining[name] -= 1
                if not remaining[name]:
                    if item["status"] == "ok":
                        item["delay"] = max(item["delays"].values())
                    ready.append((item.get("delay", float("inf")), name, item))
            for _, name, item in sorted(ready):
                results[name] = item
                if stopped() or (on_result and on_result(name, item) is True):
                    return results
        return results
    finally:
        for future in pending:
            future.cancel()


def _log_node_result(name: str, result: dict[str, object]) -> None:
    if result["status"] == "ok":
        logging.info("节点可用：%s，最大延迟 %d ms", name, result["delay"])
    else:
        logging.warning("节点不可用：%s（%s）", name, result["error"])


def _revision():
    stat = CONFIG_PATH.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def run_service(stop):
    """各组按各自节拍运行。修改配置立即使旧任务失去写权限。"""
    revision, monitors, due, pending, errors = None, {}, {}, {}, {}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="monitor") as executor:
        while not stop.is_set():
            if STOP_PATH.exists():
                stop.set()
                break
            try:
                current = _revision()
                if revision != current:
                    cfg = MonitorConfig.load()
                    profiles = list(cfg.profiles())
                    monitors = {p.group: Monitor(p, stop) for p in profiles}
                    revision = current
                    due.clear()
                    errors.clear()
                    logging.info("已载入 %d 个监控组", len(monitors))
            except (MihomoError, OSError, ValueError) as exc:
                logging.error("配置不可用，已暂停监控：%s", exc)
                stop.wait(3)
                continue
            for group, (future, generation) in list(pending.items()):
                if not future.done():
                    continue
                del pending[group]
                if generation != revision:
                    continue
                try:
                    result = future.result()
                except Exception as exc:
                    result = {"status": "error", "error": str(exc)}
                    logging.error("组 %s 检查失败：%s", group, exc)
                publish(group, result)
                interval = monitors[group].config.interval_seconds
                if result["status"] in {"no_candidate", "error", "probe_unavailable"}:
                    errors[group] = min(4, errors.get(group, 0) + 1)
                    interval = max(interval, min(900, interval * 2 ** errors[group]))
                else:
                    errors[group] = 0
                    if result["status"] == "failed":
                        interval = min(5, interval)
                due[group] = max(time.monotonic() + 1, monitors[group]._last_started + interval)
                if result["status"] == "error":
                    due[group] = time.monotonic() + interval

            def current_config(expected=revision):
                try:
                    return not stop.is_set() and not STOP_PATH.exists() and _revision() == expected
                except OSError:
                    return False

            for group, monitor in monitors.items():
                if group not in pending and due.get(group, 0) <= time.monotonic():
                    pending[group] = (executor.submit(monitor.check_once, still_current=current_config), revision)
            stop.wait(0.5)


def main() -> None:
    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop_event.set())
    try:
        with exclusive("monitor"):
            STOP_PATH.unlink(missing_ok=True)
            configure_logging()
            logging.info("监控服务启动")
            run_service(stop_event)
            logging.info("监控服务已停止")
    except BusyError as exc:
        raise SystemExit("已有监控服务正在运行") from exc


if __name__ == "__main__":
    main()
