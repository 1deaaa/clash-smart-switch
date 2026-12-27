"""通过本机 Mihomo 代理执行有界 GET，禁止库自动跳转或绕过代理。"""
from __future__ import annotations

import http.client
import ssl
import time
from dataclasses import replace
from urllib.parse import urlsplit

from browser_probe import browser_check, storage_state_for
from site_rules import Outcome, Page, host_of, inspect_chain, rule_for


def fetch_page(port: int, url: str, deadline: float) -> Page:
    parts = urlsplit(url)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    if parts.scheme == "https":
        connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=remaining)
        connection.set_tunnel(host_of(url), parts.port or 443)
        path = parts._replace(scheme="", netloc="", fragment="").geturl() or "/"
        if path.startswith("?"):
            path = "/" + path
    else:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=remaining)
        path = parts._replace(fragment="").geturl()
    try:
        connection.request("GET", path, headers={
            "User-Agent": "Clash-Auto-Failover/1.0", "Accept": "*/*", "Accept-Encoding": "identity",
        })
        response = connection.getresponse()
        headers = {k.lower(): v for k, v in response.getheaders()}
        data = bytearray()
        if 200 <= response.status < 300:
            while len(data) < 192 * 1024:
                if time.monotonic() > deadline:
                    raise TimeoutError
                chunk = response.read1(8192)
                if not chunk:
                    break
                data.extend(chunk)
        return Page(response.status, headers, data.decode("utf-8", errors="replace"))
    finally:
        connection.close()


def web_check(port, url, timeout_ms, overrides):
    origin = host_of(url)
    rule = rule_for(origin, overrides)
    deadline = time.monotonic() + timeout_ms / 1000
    try:
        result = inspect_chain(url, rule, lambda target: fetch_page(port, target, deadline))
    except ssl.SSLError:
        return Outcome("tls", "TLS 校验失败，请检查系统时间与证书")
    except ConnectionRefusedError:
        return Outcome("portal", "本机代理端口拒绝连接")
    except (UnicodeError, ValueError, http.client.InvalidURL):
        return Outcome("unknown", "地址或响应格式不受支持")
    except (OSError, http.client.HTTPException):
        return Outcome("transport", "经代理请求超时或连接中断")
    if rule.browser and (result.kind in {"ok", "unknown"} or
                         (result.kind == "login" and storage_state_for(origin))):
        # 登录态只用于重新打开原站，绝不把登录跳转地址传给浏览器。
        verified = browser_check(url, f"http://127.0.0.1:{port}", rule, timeout_ms)
        return replace(verified, hops=result.hops)
    return result
