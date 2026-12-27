from __future__ import annotations

import json
import hashlib
import logging
import logging.handlers
import pathlib
import signal
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field, replace

from runtime_state import exclusive, write_json
from switch_guard import SelectionConflict, apply_selection, plan_changes
from mihomo_client import (
    ControllerSettings,
    MihomoClient,
    MihomoError,
    MihomoGlobalProbeError,
)


ROOT = pathlib.Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
PID_PATH = ROOT / "monitor.pid"
LOG_PATH = ROOT / "monitor.log"
CACHE_MAX_AGE_SECONDS = 90.0
MAX_PROBE_WORKERS = 8
AI_STUDIO_HOST = "aistudio.google.com"
_VOLATILE_PROXY_FIELDS = frozenset({"alive", "history", "extra"})


@dataclass(slots=True)
class MonitorConfig:
    test_urls: list[str] = field(
        default_factory=lambda: ["https://aistudio.google.com", "https://hub.docker.com/", "https://github.com/"]
    )
    interval_seconds: int = 60
    timeout_ms: int = 5000
    failure_threshold: int = 1
    advanced_web_probe: bool = True
    allowed_redirect_hosts: list[str] = field(
        default_factory=lambda: ["aistudio.google.com", "accounts.google.com", "github.com"]
    )
    blocked_url_keywords: list[str] = field(
        default_factory=lambda: ["available-regions"]
    )
    group: str = ""
    candidates: list[str] = field(default_factory=list)
    controller_url: str = ""
    controller_socket: str = ""
    controller_pipe: str = ""

    @classmethod
    def load(cls) -> "MonitorConfig":
        if not CONFIG_PATH.exists():
            return cls()
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in data.items() if key in allowed})

    def save(self) -> None:
        write_json(CONFIG_PATH, asdict(self))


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

            def verify():
                error = _ai_studio_page_error(client, config)
                if error:
                    if _is_global_probe_error(error):
                        raise MihomoGlobalProbeError(error)
                    raise MihomoError(error)

            try:
                apply_selection(client, config.group, name, initial, verify, can_write)
            except (SelectionConflict, MihomoGlobalProbeError):
                raise
            except MihomoError as exc:
                cache_node_result(node_cache, name, {"status": "failed", "error": str(exc)}, round_id)
                logging.warning("候选复核失败：%s（%s）", name, exc)
                continue
            logging.info("已切换：%s -> %s（%d ms）", current, name, delay)
            return {"selected": name, "delay": delay, "cache_source": "本轮",
                    "cache_age_seconds": time.monotonic() - item["checked_at"]}
    return None


def _ai_studio_test_url(config: MonitorConfig) -> str | None:
    if not config.advanced_web_probe:
        return None
    for url in config.test_urls:
        if (urllib.parse.urlparse(url).hostname or "").lower() == AI_STUDIO_HOST:
            return url
    return None


def _ai_studio_page_error(client, config: MonitorConfig) -> str | None:
    url = _ai_studio_test_url(config)
    if not url:
        return None
    try:
        client.web_probe(
            url,
            config.timeout_ms,
            config.allowed_redirect_hosts,
            config.blocked_url_keywords,
        )
    except MihomoGlobalProbeError as exc:
        return f"AI Studio 全局复核不可用：{exc}"
    except Exception as exc:
        return f"AI Studio 网页复核失败：{exc}"
    return None


def _is_global_probe_error(error: object) -> bool:
    """识别登录态/浏览器等全局问题，避免把所有节点误判为故障。"""
    return "AI Studio 全局复核不可用" in str(error)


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
        self.client = MihomoClient(settings)
        self.failures = 0
        self.failed_node = ""
        self.round_id = 0
        self.node_cache: dict[str, dict[str, object]] = {}
        self._last_live_signature: tuple[str, tuple[tuple[str, str, str], ...]] | None = None

    def _reload_config(self) -> None:
        try:
            latest = MonitorConfig.load()
        except Exception:
            logging.exception("重新读取监控配置失败，继续使用上一份有效配置")
            return
        if latest == self.config:
            return

        previous = self.config
        probe_settings_changed = any(
            getattr(previous, field_name) != getattr(latest, field_name)
            for field_name in (
                "group",
                "candidates",
                "test_urls",
                "timeout_ms",
                "advanced_web_probe",
                "allowed_redirect_hosts",
                "blocked_url_keywords",
            )
        )
        controller_changed = any(
            getattr(previous, field_name) != getattr(latest, field_name)
            for field_name in ("controller_url", "controller_socket", "controller_pipe")
        )
        self.config = latest
        if probe_settings_changed or controller_changed:
            self.node_cache.clear()
            self.failures = 0
            self.failed_node = ""
        if controller_changed:
            settings = ControllerSettings(
                url=latest.controller_url,
                socket_path=latest.controller_socket,
                pipe_path=latest.controller_pipe,
            )
            self.client = MihomoClient(settings)
        logging.info("监控配置已重新加载")

    def _update_cache(self, name: str, result: dict[str, object], round_id: int) -> None:
        cache_node_result(self.node_cache, name, result, round_id)

    def check_once(self, allow_switch: bool = True) -> dict[str, object]:
        proxies = self.client.proxies()
        groups = {name: item for name, item in proxies.items() if item.get("type") == "Selector"}
        group = resolve_runtime_group(self.config, groups)
        current, live = self.client.selector_group_snapshot(group, proxies=proxies)
        candidates, _ = _resolve_live_candidates(self.config.candidates, live)
        signature = (group, _live_candidate_signature(live, proxies))
        if signature != self._last_live_signature:
            self.node_cache.clear()
            self.failures = 0
            self._last_live_signature = signature
        self.round_id += 1
        config = replace(self.config, candidates=candidates)
        results = probe_nodes_delays(self.client, config, ([current] if current else []) + candidates,
                                     stop_event=self.stop_event)
        for name, result in results.items():
            self._update_cache(name, result, self.round_id)
        summary = {"current": current, "nodes": results, "switched": False}
        if current:
            result = results[current]
            if result["status"] == "ok":
                error = _ai_studio_page_error(self.client, config)
                if _is_global_probe_error(error):
                    self.failures = 0
                    return dict(summary, status="probe_unavailable", error=error)
                if error:
                    result.update(status="failed", error=error)
            _log_node_result(current, result)
            if result["status"] == "ok":
                self.failures = 0
                return dict(summary, **result)
        self.failures = self.failures + 1 if self.failed_node == current else 1
        self.failed_node = current
        if not allow_switch or self.failures < config.failure_threshold:
            return dict(summary, status="failed")
        switched = switch_to_best_verified_candidate(
            self.client, config, current, self.node_cache, self.round_id, initial=proxies,
            can_write=lambda: not self.stop_event.is_set(),
        )
        if switched:
            self.failures = 0
            return dict(summary, status="switched", switched=True, **switched)
        return dict(summary, status="no_candidate")

    def run(self) -> None:
        PID_PATH.write_text(str(__import__("os").getpid()), encoding="ascii")
        logging.info("监控服务启动：组=%s，网址=%s，间隔=%d 秒", self.config.group, self.config.test_urls, self.config.interval_seconds)
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                try:
                    self._reload_config()
                    self.check_once()
                except Exception:
                    logging.exception("本轮监控发生错误")
                elapsed = time.monotonic() - started
                self.stop_event.wait(_seconds_until_next_round(elapsed, self.config.interval_seconds))
        finally:
            PID_PATH.unlink(missing_ok=True)
            logging.info("监控服务已停止")


def _delay_probe_target(url: str, strict: bool) -> tuple[str, str]:
    """生成可由 Mihomo 独立节点探测的目标与期望状态码。"""
    if not strict:
        return url, ""
    parsed = urllib.parse.urlparse(url)
    if (parsed.hostname or "").lower() == "aistudio.google.com" and parsed.path in {"", "/"}:
        parsed = parsed._replace(path="/welcome")
        return urllib.parse.urlunparse(parsed), "200-299"
    return url, "200-399"


def _seconds_until_next_round(elapsed: float, interval_seconds: int) -> float:
    """按轮次起点保持目标间隔；轮次超时后立即开始下一轮。"""
    interval = max(5, interval_seconds)
    return max(0.0, interval - elapsed)


def _probe_worker_count(task_count: int) -> int:
    """限制探测线程数量，避免大量线程栈长期占用虚拟地址空间。"""
    return max(1, min(MAX_PROBE_WORKERS, task_count))


def probe_nodes_delays(client, config: MonitorConfig, nodes, on_result=None, stop_event=None) -> dict[str, dict[str, object]]:
    """在同一线程池中并行测试全部节点与全部目标网址。"""
    names = list(dict.fromkeys(str(node) for node in nodes))
    urls = list(dict.fromkeys(str(url) for url in config.test_urls if str(url).strip()))
    results = {name: {"status": "ok", "delays": {}} for name in names}
    tasks = []
    for name in names:
        for original_url in urls:
            target_url, expected = _delay_probe_target(original_url, config.advanced_web_probe)
            tasks.append((name, original_url, target_url, expected))

    def probe(task):
        if stop_event is not None and stop_event.is_set():
            raise MihomoError("监控已停止，取消探测")
        name, original_url, target_url, expected = task
        delay = client.test_delay(name, target_url, config.timeout_ms, expected)
        return name, original_url, delay

    remaining = {name: len(urls) for name in names}
    if not urls:
        for name in names:
            results[name] = {"status": "failed", "error": "没有配置有效测试网址"}
            if on_result:
                on_result(name, results[name])
        return results
    with ThreadPoolExecutor(max_workers=_probe_worker_count(len(tasks))) as pool:
        futures = {pool.submit(probe, task): task for task in tasks}
        for future in as_completed(futures):
            task = futures[future]
            name, original_url, _, _ = task
            try:
                _, _, delay = future.result()
                results[name]["delays"][original_url] = delay
            except Exception as exc:
                results[name]["status"] = "failed"
                results[name].setdefault("error", str(exc))
            remaining[name] -= 1
            if remaining[name] == 0:
                item = results[name]
                if item["status"] == "ok":
                    item["delay"] = max(item["delays"].values())
                if on_result:
                    on_result(name, item)
    return results


def probe_node_delays(client, config: MonitorConfig, node: str) -> tuple[int, dict[str, int]]:
    """测试一个节点对全部目标网址的 Mihomo 延迟。"""
    result = probe_nodes_delays(client, config, [node])[node]
    if result["status"] != "ok":
        raise MihomoError(str(result["error"]))
    return int(result["delay"]), dict(result["delays"])


def _log_node_result(name: str, result: dict[str, object]) -> None:
    if result["status"] == "ok":
        logging.info("节点可用：%s，最大延迟 %d ms，明细=%s", name, result["delay"], result["delays"])
    else:
        logging.warning("节点不可用：%s（%s）", name, result["error"])


def probe_selected_web(client, config: MonitorConfig) -> dict[str, dict[str, object]]:
    """并发检查当前已选节点对全部目标网址的网页落点。"""
    def probe(url: str) -> tuple[str, dict[str, object]]:
        page = client.web_probe(
            url,
            config.timeout_ms,
            config.allowed_redirect_hosts,
            config.blocked_url_keywords,
        )
        return url, page

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(config.test_urls)))) as pool:
        return dict(pool.map(probe, config.test_urls))


def main() -> None:
    configure_logging()
    stop_event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop_event.set())
    Monitor(MonitorConfig.load(), stop_event).run()


if __name__ == "__main__":
    main()
