from __future__ import annotations

import json
import ctypes
import os
import pathlib
import socket
import stat
import threading
import time
import urllib.parse
import http.client
from dataclasses import dataclass
from typing import Any

import yaml



DEFAULT_WINDOWS_PIPE_PATH = r"\\.\pipe\verge-mihomo"
WINDOWS_PIPE_MAX_CONCURRENCY = 16
WINDOWS_PIPE_OPEN_RETRIES = 3
WINDOWS_PIPE_RETRY_DELAY_SECONDS = 0.1
_WINDOWS_PIPE_SEMAPHORE = threading.BoundedSemaphore(WINDOWS_PIPE_MAX_CONCURRENCY)


class MihomoError(RuntimeError):
    """Mihomo 控制接口调用失败。"""


class MihomoTransportError(MihomoError):
    """Mihomo 控制连接暂时不可用，可安全重试请求。"""


class MihomoGlobalProbeError(MihomoError):
    """网页复核所需的本机登录态或浏览器不可用，和节点无关。"""


_NESTED_PROXY_TYPES = frozenset({"Selector", "URLTest", "Fallback", "LoadBalance"})
_NON_NODE_PROXY_TYPES = frozenset(
    {
        "Selector",
        "URLTest",
        "Fallback",
        "LoadBalance",
        "Direct",
        "Reject",
        "Pass",
        "Compatible",
    }
)
_EXCLUDED_TYPES = {kind.casefold() for kind in _NON_NODE_PROXY_TYPES}


@dataclass(slots=True)
class ControllerSettings:
    url: str = ""
    secret: str = ""
    socket_path: str = ""
    pipe_path: str = ""


def _verge_config_candidates() -> list[pathlib.Path]:
    home = pathlib.Path.home()
    if os.name == "nt":
        appdata = pathlib.Path(os.environ.get("APPDATA", home / "AppData/Roaming"))
        return [appdata / "io.github.clash-verge-rev.clash-verge-rev/config.yaml"]
    return [
        home / ".local/share/io.github.clash-verge-rev.clash-verge-rev/config.yaml",
        home / ".config/clash-verge-rev/config.yaml",
    ]


def _is_socket(path: pathlib.Path) -> bool:
    try:
        info = path.stat()
        return stat.S_ISSOCK(info.st_mode) and info.st_uid in {0, os.getuid()}
    except OSError:
        return False


def _is_connectable_unix_socket(path: pathlib.Path, timeout: float = 0.2) -> bool:
    """判断 Unix Socket 当前是否有控制器监听。"""
    if not _is_socket(path):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(max(0.05, timeout))
            sock.connect(str(path))
        return True
    except OSError:
        return False


def _runtime_socket_candidates() -> list[pathlib.Path]:
    """返回 Clash Verge Service 当前可能创建的 Unix Socket 路径。"""
    if os.name == "nt":
        return []
    uid = str(os.getuid())
    candidates = [
        pathlib.Path(f"/run/clash-verge-service/users/{uid}/verge-mihomo.sock"),
        pathlib.Path(f"/run/user/{uid}/clash-verge-service/users/{uid}/verge-mihomo.sock"),
        pathlib.Path("/tmp/verge/verge-mihomo.sock"),
        pathlib.Path("/tmp/clash-verge-rev/verge-mihomo.sock"),
    ]
    return list(dict.fromkeys(candidates))


def discover_settings(overrides: ControllerSettings | None = None) -> ControllerSettings:
    settings = overrides or ControllerSettings()
    secret = settings.secret or os.environ.get("CLASH_SWITCH_SECRET", "")
    url = settings.url
    overrides_url = bool(url)
    socket_path = settings.socket_path
    pipe_path = settings.pipe_path
    for path in _verge_config_candidates():
        if not path.exists():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        detected = str(data.get("external-controller") or "")
        if not (url or socket_path or pipe_path) or (url and url.removeprefix("http://") == detected.removeprefix("http://")):
            secret = secret or str(data.get("secret") or "")
        if url or socket_path or pipe_path:
            break
        url = detected
        socket_path = socket_path or str(data.get("external-controller-unix") or "")
        pipe_path = pipe_path or str(data.get("external-controller-pipe") or "")
        break
    if os.name != "nt" and not overrides_url:
        configured_socket = pathlib.Path(socket_path).expanduser() if socket_path else None
        runtime_sockets = [
            candidate
            for candidate in _runtime_socket_candidates()
            if _is_socket(candidate)
        ]
        # Clash Verge 重载核心后可能保留旧 Socket 文件，同时在 /run 下
        # 创建新的运行时 Socket。只检查文件类型会把请求持续发到旧地址。
        socket_candidates = []
        if configured_socket is not None and _is_socket(configured_socket):
            socket_candidates.append(configured_socket)
        socket_candidates.extend(
            candidate for candidate in runtime_sockets if candidate not in socket_candidates
        )
        connected = next(
            (
                candidate
                for candidate in socket_candidates
                if _is_connectable_unix_socket(candidate)
            ),
            None,
        )
        if connected is not None:
            socket_path = str(connected)
        elif configured_socket is not None and _is_socket(configured_socket):
            # 控制器可能正处于重启窗口，保留配置地址让 request() 的重试
            # 机制继续等待并重新发现；下一次发现会切换到可连接地址。
            socket_path = str(configured_socket)
        else:
            socket_path = ""
    if url and "://" not in url:
        url = f"http://{url}"
    if url:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.username is not None
                or parsed.scheme not in {"http", "https"} or parsed.query or parsed.fragment):
            if settings.url:
                raise MihomoError("控制地址必须指向本机回环地址")
            url = ""
    if os.name == "nt" and not pipe_path:
        pipe_path = DEFAULT_WINDOWS_PIPE_PATH
    return ControllerSettings(url=url, secret=secret, socket_path=socket_path, pipe_path=pipe_path)


def _decode_http(raw: bytes) -> tuple[int, bytes]:
    try:
        head, body = raw.split(b"\r\n\r\n", 1)
        status = int(head.split(b"\r\n", 1)[0].split()[1])
    except (ValueError, IndexError) as exc:
        raise MihomoError("控制器返回了无效的 HTTP 响应") from exc
    headers: dict[bytes, bytes] = {}
    for line in head.split(b"\r\n")[1:]:
        if b":" in line:
            key, value = line.split(b":", 1)
            headers[key.lower()] = value.strip().lower()
    if headers.get(b"transfer-encoding") == b"chunked":
        decoded = bytearray()
        while body:
            size_line, body = body.split(b"\r\n", 1)
            size = int(size_line.split(b";", 1)[0], 16)
            if size == 0:
                break
            decoded.extend(body[:size])
            body = body[size + 2 :]
        body = bytes(decoded)
    return status, body


class MihomoClient:
    def __init__(self, settings: ControllerSettings | None = None, timeout: float = 10.0):
        self._overrides = settings
        self.settings = discover_settings(settings)
        self.timeout = timeout

    @staticmethod
    def _windows_pipe_error(error_code: int, path: str) -> OSError:
        message = ctypes.FormatError(error_code).strip() or "Windows 命名管道操作失败"
        return OSError(error_code, message, path)

    @classmethod
    def _open_windows_pipe(cls, path: str, timeout: float):
        """使用 Win32 API 打开命名管道，避免并行探测触发 CRT 错误。"""
        import msvcrt

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        kernel32.WaitNamedPipeW.restype = ctypes.c_int
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        generic_read = 0x80000000
        generic_write = 0x40000000
        open_existing = 3
        invalid_handle = ctypes.c_void_p(-1).value
        retryable_errors = {2, 121, 231, 232}
        deadline = time.monotonic() + max(0.1, timeout)
        last_error = 2
        for attempt in range(WINDOWS_PIPE_OPEN_RETRIES):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            wait_ms = max(1, min(1000, round(remaining * 1000)))
            if not kernel32.WaitNamedPipeW(path, wait_ms):
                last_error = ctypes.get_last_error()
            else:
                handle = kernel32.CreateFileW(
                    path,
                    generic_read | generic_write,
                    0,
                    None,
                    open_existing,
                    0,
                    None,
                )
                if handle != invalid_handle:
                    try:
                        descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
                    except OSError:
                        kernel32.CloseHandle(handle)
                        raise
                    return os.fdopen(descriptor, "r+b", buffering=0)
                last_error = ctypes.get_last_error()
            if last_error not in retryable_errors:
                break
            if attempt + 1 < WINDOWS_PIPE_OPEN_RETRIES:
                time.sleep(min(
                    WINDOWS_PIPE_RETRY_DELAY_SECONDS * (attempt + 1),
                    max(0.0, deadline - time.monotonic()),
                ))
        raise cls._windows_pipe_error(last_error, path)

    def _windows_pipe_request(self, raw_request: bytes) -> tuple[int, bytes]:
        """限制本进程管道并发，并在管道暂时繁忙时重试打开。"""
        if not self.settings.pipe_path:
            raise MihomoTransportError("未配置 Clash Verge Rev 命名管道")
        acquired = _WINDOWS_PIPE_SEMAPHORE.acquire(timeout=max(0.1, self.timeout))
        if not acquired:
            raise MihomoTransportError("等待 Clash Verge Rev 命名管道并发槽位超时")
        try:
            try:
                with self._open_windows_pipe(self.settings.pipe_path, self.timeout) as pipe:
                    pipe.write(raw_request)
                    pipe.flush()
                    import msvcrt
                    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                    handle = ctypes.c_void_p(msvcrt.get_osfhandle(pipe.fileno()))
                    available = ctypes.c_uint32()
                    deadline = time.monotonic() + self.timeout
                    raw = bytearray()
                    # Windows 的同步 read() 会一直等到对端关管道，按已到达字节读取。
                    while time.monotonic() < deadline:
                        if not kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None):
                            error = ctypes.get_last_error()
                            if error in (109, 232, 233) and raw:
                                return _decode_http(bytes(raw))
                            raise self._windows_pipe_error(error, self.settings.pipe_path)
                        if available.value:
                            raw.extend(pipe.read(min(available.value, 65536)))
                        else:
                            time.sleep(0.005)
                    raise TimeoutError("命名管道读取超时")
            except OSError as exc:
                raise MihomoTransportError(f"无法连接 Clash Verge Rev 命名管道：{exc}") from exc
        finally:
            _WINDOWS_PIPE_SEMAPHORE.release()

    def _raw_request(self, method: str, path: str, payload: bytes | None) -> tuple[int, bytes]:
        headers = ["Host: localhost", "Connection: close", "Accept: application/json"]
        if self.settings.secret:
            headers.append(f"Authorization: Bearer {self.settings.secret}")
        if payload is not None:
            headers.extend(["Content-Type: application/json", f"Content-Length: {len(payload)}"])
        request = f"{method} {path} HTTP/1.1\r\n" + "\r\n".join(headers) + "\r\n\r\n"
        raw_request = request.encode("utf-8") + (payload or b"")
        if os.name == "nt":
            return self._windows_pipe_request(raw_request)
        if self.settings.socket_path:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                    sock.settimeout(self.timeout)
                    sock.connect(self.settings.socket_path)
                    sock.sendall(raw_request)
                    chunks = []
                    while chunk := sock.recv(65536):
                        chunks.append(chunk)
                return _decode_http(b"".join(chunks))
            except OSError as exc:
                raise MihomoTransportError(f"无法连接 Mihomo Unix Socket：{exc}") from exc
        raise MihomoTransportError("未发现可用的 Mihomo 控制器")

    def _request_once(self, method: str, path: str, payload: bytes | None) -> Any:
        """执行一次请求；本地 Socket 优先，避免使用已经失效的 TCP 控制地址。"""
        if self.settings.socket_path:
            try:
                status, body = self._raw_request(method, path, payload)
            except MihomoTransportError:
                if method != "GET" or not self.settings.url:
                    raise
                status, body = self._url_request(method, path, payload)
        elif self.settings.url:
            status, body = self._url_request(method, path, payload)
        else:
            status, body = self._raw_request(method, path, payload)
        if status < 200 or status >= 300:
            raise MihomoError(f"控制器返回 HTTP {status}")
        if not body.strip():
            return None
        return json.loads(body)

    def _url_request(self, method: str, path: str, payload: bytes | None) -> tuple[int, bytes]:
        if not self.settings.url:
            raise MihomoError("未配置 Mihomo HTTP 控制器")
        url = self.settings.url.rstrip("/") + path
        headers = {"Accept": "application/json"}
        if self.settings.secret:
            headers["Authorization"] = f"Bearer {self.settings.secret}"
        parsed = urllib.parse.urlsplit(url)
        connection = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = connection(parsed.hostname, parsed.port, timeout=self.timeout)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, parsed.path + ("?" + parsed.query if parsed.query else ""), payload, headers)
            response = conn.getresponse()
            return response.status, response.read()
        except (OSError, http.client.HTTPException) as exc:
            raise MihomoTransportError("本机 HTTP 控制器不可用") from exc
        finally:
            conn.close()

    def request(self, method: str, path: str, data: dict[str, Any] | None = None) -> Any:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
        last_error: MihomoError | None = None
        for attempt in range(2):
            try:
                return self._request_once(method, path, payload)
            except MihomoError as exc:
                last_error = exc
                if method != "GET" or attempt or not isinstance(exc, MihomoTransportError):
                    break
                refreshed = discover_settings(self._overrides)
                self.settings = refreshed
                # Clash 重载时可能复用同一个 Socket 路径；即使路径没变也短暂重试一次。
                time.sleep(0.15)
        raise last_error or MihomoError("控制器请求失败")

    def version(self) -> str:
        return str(self.request("GET", "/version").get("version", "未知"))

    def proxies(self) -> dict[str, dict[str, Any]]:
        return self.request("GET", "/proxies").get("proxies", {})

    def selector_groups(self) -> dict[str, dict[str, Any]]:
        return {name: item for name, item in self.proxies().items() if item.get("type") == "Selector"}

    def current_selector(self, group: str) -> str:
        group_data = self.selector_groups().get(group)
        if group_data is None:
            raise MihomoError(f"找不到 Selector 策略组：{group}")
        return str(group_data.get("now") or "")

    def selector_group_candidates(
        self,
        group: str,
        proxies: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, str]]]:
        """读取策略组当前节点及其可选的真实节点。"""
        return self._selector_group_data(group, resolve_current=False, proxies=proxies)

    def selector_group_snapshot(
        self,
        group: str,
        proxies: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, str]]]:
        """读取策略组最终生效的节点及其可选的真实节点。"""
        return self._selector_group_data(group, resolve_current=True, proxies=proxies)

    def _selector_group_data(
        self,
        group: str,
        resolve_current: bool,
        proxies: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[str, list[dict[str, str]]]:
        proxies = proxies if proxies is not None else self.proxies()
        return self.parse_selector(proxies, group, resolve_current)

    @staticmethod
    def parse_selector(proxies, group, resolve_current=True):
        group_data = proxies.get(group, {})
        if group_data.get("type") != "Selector":
            raise MihomoError(f"找不到 Selector 策略组：{group}")

        current = str(group_data.get("now") or "")
        if resolve_current:
            visited = {group}
            while current and current not in visited:
                visited.add(current)
                item = proxies.get(current, {})
                if item.get("type") not in {"Selector", "URLTest", "Fallback", "LoadBalance"}:
                    break
                nested = str(item.get("now") or "")
                if not nested:
                    break
                current = nested

        candidates = MihomoClient._selector_leaf_candidates(proxies, group)
        return current, candidates

    @staticmethod
    def _selector_leaf_candidates(
        proxies: dict[str, dict[str, Any]],
        group: str,
    ) -> list[dict[str, str]]:
        """展开嵌套策略组，返回去重后的真实节点。"""
        candidates: list[dict[str, str]] = []
        visited_groups: set[str] = set()
        seen_nodes: set[str] = set()

        def visit(group_name: str) -> None:
            if group_name in visited_groups:
                return
            visited_groups.add(group_name)
            group_data = proxies.get(group_name, {})
            for raw_name in group_data.get("all", []):
                name = str(raw_name)
                item = proxies.get(name, {})
                item_type = str(item.get("type") or "")
                # URLTest/Fallback/LoadBalance 由 Mihomo 自动选路，控制器不
                # 支持对其中的叶节点执行 PUT。只有 Selector 路径上的叶节
                # 点才是守护进程可以可靠切换并复核的候选。
                if item_type == "Selector":
                    visit(name)
                    continue
                if item_type in _NESTED_PROXY_TYPES:
                    continue
                if not item or "all" in item or item_type.casefold() in _EXCLUDED_TYPES or name in seen_nodes:
                    continue
                seen_nodes.add(name)
                candidates.append(
                    {"name": name, "provider": str(item.get("provider-name") or "本地配置")}
                )

        visit(group)
        return candidates

    def test_delay(self, proxy: str, url: str, timeout_ms: int, expected: str = "") -> int:
        params: dict[str, object] = {"url": url, "timeout": timeout_ms}
        if expected:
            params["expected"] = expected
        query = urllib.parse.urlencode(params)
        path = f"/proxies/{urllib.parse.quote(proxy, safe='')}/delay?{query}"
        return int(self.request("GET", path)["delay"])

    def select(self, group: str, proxy: str) -> None:
        path = f"/proxies/{urllib.parse.quote(group, safe='')}"
        self.request("PUT", path, {"name": proxy})

    def select_node(self, group: str, proxy: str, proxies=None) -> None:
        """通过完整路径切换并确认最终节点。"""
        from runtime_state import exclusive
        from switch_guard import apply_selection

        with exclusive("selection"):
            initial = proxies if proxies is not None else self.proxies()
            apply_selection(self, group, proxy, initial, lambda: None)

    def selector_group_for_host(
        self,
        host: str,
        proxies: dict[str, dict[str, Any]] | None = None,
    ) -> str | None:
        """根据当前生效规则找到指定域名实际使用的 Selector。"""
        host = host.strip().lower().rstrip(".")
        if not host:
            return None
        proxies = proxies if proxies is not None else self.proxies()
        rules = self.request("GET", "/rules").get("rules", [])
        for rule in sorted(
            (item for item in rules if isinstance(item, dict)),
            key=lambda item: int(item.get("index", 0)),
        ):
            rule_type = str(rule.get("type") or "").casefold()
            payload = str(rule.get("payload") or "").strip().lower().rstrip(".")
            matched = False
            if rule_type == "domain":
                matched = host == payload
            elif rule_type == "domainsuffix":
                matched = host == payload or host.endswith(f".{payload}")
            elif rule_type == "domainkeyword":
                matched = bool(payload) and payload in host
            elif rule_type in {"match", "final"}:
                matched = True
            if not matched:
                continue
            proxy = str(rule.get("proxy") or "")
            if proxies.get(proxy, {}).get("type") == "Selector":
                return proxy
            # DIRECT、REJECT 和下游非 Selector 组都不能作为切换目标。
            return None
        return None

    def proxy_port(self) -> int:
        config = self.request("GET", "/configs")
        port = int(config.get("mixed-port") or config.get("port") or 0)
        if not 1 <= port <= 65535:
            raise MihomoGlobalProbeError("缺少本机 mixed-port 或 HTTP 代理端口")
        return port

    def web_probe(self, url, timeout_ms, site_rules):
        from web_check import web_check
        return web_check(self.proxy_port(), url, timeout_ms, site_rules)

    def candidates(self, group: str) -> list[dict[str, str]]:
        return self.selector_group_candidates(group)[1]
