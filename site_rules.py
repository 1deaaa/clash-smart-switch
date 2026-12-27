"""站点证据与判定。每个规则只作用于一个起始主机，未确认的结果不触发轮换。"""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit


@dataclass(frozen=True)
class Rule:
    hosts: tuple[str, ...] = ()
    login_hosts: tuple[str, ...] = ()
    login_paths: tuple[str, ...] = ()
    blocked_paths: tuple[str, ...] = ()
    blocked_titles: tuple[str, ...] = ()
    expected: tuple[int, ...] = ()
    title_contains: str = ""
    json_key: str = ""
    browser: bool = False
    ready_selector: str = ""
    api_hosts: tuple[str, ...] = ()


GOOGLE_LOGIN = ("accounts.google.com",)
PRESETS = {
    "aistudio.google.com": Rule(
        hosts=("ai.google.dev",), login_hosts=GOOGLE_LOGIN,
        login_paths=("/signin", "/servicelogin"),
        blocked_paths=("/docs/available-regions", "/gemini-api/docs/available-regions"),
        blocked_titles=("available regions for google ai studio", "user location is not supported"),
        api_hosts=("alkalimakersuite-pa.clients6.google.com",),
    ),
    "gemini.google.com": Rule(login_hosts=GOOGLE_LOGIN),
    "www.google.com": Rule(login_hosts=GOOGLE_LOGIN + ("consent.google.com",)),
    "www.youtube.com": Rule(login_hosts=GOOGLE_LOGIN + ("consent.youtube.com",)),
    "chatgpt.com": Rule(login_hosts=("auth.openai.com",), login_paths=("/auth/login",)),
    "claude.ai": Rule(login_paths=("/login",)),
    "github.com": Rule(hosts=("release-assets.githubusercontent.com", "objects.githubusercontent.com"),
                       login_paths=("/login", "/session", "/sessions")),
    "hub.docker.com": Rule(login_hosts=("login.docker.com",)),
    "registry-1.docker.io": Rule(),
}
TARGETS = {
    "GitHub": "https://github.com/",
    "Docker Registry": "https://registry-1.docker.io/v2/",
    "Docker Hub": "https://hub.docker.com/",
    "Google AI Studio": "https://aistudio.google.com/",
    "Gemini": "https://gemini.google.com/",
    "ChatGPT": "https://chatgpt.com/",
    "Claude": "https://claude.ai/",
    "Google": "https://www.google.com/",
    "YouTube": "https://www.youtube.com/",
}


def host_of(url: str) -> str:
    parts = urlsplit(url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.port == 0 or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url)):
        raise ValueError("测试网址必须是无账号密码的完整 HTTP 或 HTTPS 地址")
    return parts.hostname.lower().rstrip(".").encode("idna").decode("ascii")


def rule_for(host: str, overrides: dict) -> Rule:
    rule = PRESETS.get(host, Rule())
    custom = overrides.get(host, {})
    if not isinstance(custom, dict):
        raise ValueError(f"{host} 的规则需要是对象")
    values = {}
    for name, value in custom.items():
        if name not in Rule.__dataclass_fields__:
            raise ValueError(f"未知站点规则字段：{name}")
        default = getattr(rule, name)
        if isinstance(default, tuple):
            if not isinstance(value, list):
                raise ValueError(f"{name} 需要是数组")
            for entry in value:
                if name == "expected":
                    if type(entry) is not int or not 100 <= entry <= 599:
                        raise ValueError("expected 需要有效的 HTTP 状态码")
                elif not isinstance(entry, str) or not entry.strip():
                    raise ValueError(f"{name} 需要非空字符串")
                elif name.endswith("hosts") and host_of("https://" + entry) != entry:
                    raise ValueError(f"{name} 只接受小写主机名")
                elif name.endswith("paths") and not entry.startswith("/"):
                    raise ValueError(f"{name} 需要以 / 开头")
            value = tuple(value)
        elif type(value) is not type(default):
            raise ValueError(f"{name} 类型错误")
        values[name] = value
    rule = replace(rule, **values)
    if rule.ready_selector and not rule.browser:
        raise ValueError("ready_selector 需要同时开启 browser")
    return rule


@dataclass(frozen=True)
class Outcome:
    kind: str
    message: str
    hops: tuple[str, ...] = ()

    @property
    def ok(self):
        return self.kind == "ok"


@dataclass
class Page:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""


class Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.refresh = ""
        self._title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._title = True
        if tag == "meta":
            info = dict(attrs)
            if (info.get("http-equiv") or "").lower() == "refresh":
                self.refresh = info.get("content") or ""

    def handle_data(self, data):
        if self._title:
            self.title += data

    def handle_endtag(self, tag):
        if tag == "title":
            self._title = False


def destination(origin: str, url: str, rule: Rule) -> Outcome | None:
    try:
        host = host_of(url)
        source, target = urlsplit(origin), urlsplit(url)
        initial_host = host_of(origin)
    except (UnicodeError, ValueError):
        return Outcome("redirect", "目标地址格式异常")
    if source.scheme == "https" and target.scheme != "https":
        return Outcome("redirect", "已阻止 HTTPS 降级")
    if host != initial_host:
        if target.scheme != "https" or target.port not in (None, 443):
            return Outcome("redirect", "跨站协议或端口不符合规则")
        if host in rule.login_hosts:
            return Outcome("login", "需要登录、授权或选择账号")
        if host not in rule.hosts:
            return Outcome("redirect", "未批准的跨站跳转")
        try:
            if not ipaddress.ip_address(host).is_global:
                return Outcome("redirect", "拒绝跳转到本地地址")
        except ValueError:
            if host == "localhost" or host.endswith(".localhost"):
                return Outcome("redirect", "拒绝跳转到本机")
    elif (target.port or (443 if target.scheme == "https" else 80)) != (
            source.port or (443 if source.scheme == "https" else 80)):
        if not (source.scheme == "http" and target.scheme == "https" and target.port in (None, 443)):
            return Outcome("redirect", "目标端口变化")
    path = unquote(target.path).lower().rstrip("/") or "/"
    paths = [path]
    # 只识别路由形式的片段，忽略文档锚点和回跳参数。
    if target.fragment.startswith(("/", "!/")):
        route = target.fragment.removeprefix("!").partition("?")[0]
        paths.append(unquote(route).lower().rstrip("/") or "/")

    def matches(prefixes):
        return any(part == p.lower() or part.startswith(p.lower().rstrip("/") + "/")
                   for part in paths for p in prefixes)

    if matches(rule.login_paths):
        return Outcome("login", "需要登录或确认账号")
    if initial_host == "aistudio.google.com" and "troubleshoot-ai-studio" in path:
        return Outcome("access", "请检查年龄验证、组织权限或账号资格")
    if matches(rule.blocked_paths):
        return Outcome("access", "访问受限，请核对地区、账号与服务资格")
    if host == "www.google.com" and matches(("/sorry",)):
        return Outcome("challenge", "搜索服务需要人工验证")
    return None


def classify(origin: str, url: str, page: Page, rule: Rule) -> Outcome | str:
    """字符串代表待检查的下一跳。依据实际落点和指定信号判定，忽略查询参数中的回跳地址。"""
    headers = {key.lower(): value.strip() for key, value in page.headers.items()}
    code = page.status
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return Outcome("challenge", "站点要求人机验证")
    if code in (407, 511):
        return Outcome("portal", f"HTTP {code}，检查代理或网络认证")
    if code == 429:
        return Outcome("limited", "HTTP 429，触发限流或额度不足")
    if code >= 500:
        return Outcome("server", f"服务返回 HTTP {code}")
    if code in (301, 302, 303, 307, 308):
        return headers.get("location") or Outcome("redirect", "重定向缺少目标地址")
    if (host_of(url) == "registry-1.docker.io" and urlsplit(url).path.rstrip("/") == "/v2"
            and code == 401 and re.match(r'(?i)^Bearer\s+realm="https://auth\.docker\.io/token"',
                                         headers.get("www-authenticate", ""))):
        return Outcome("ok", "Registry 已响应认证挑战，未验证拉取权限")
    if code == 401:
        return Outcome("login", "HTTP 401，需要登录或认证")
    if code in (403, 451):
        return Outcome("access", f"HTTP {code}，访问被拒绝，请核对权限与服务限制")
    if not (code in rule.expected if rule.expected else 200 <= code < 300):
        return Outcome("unexpected", f"未预期的 HTTP {code}")
    head = Head()
    if "<" in page.body:
        head.feed(page.body)
    refresh = headers.get("refresh") or head.refresh
    if refresh:
        match = re.fullmatch(r"""(?is)\s*[\d.]+\s*;\s*url\s*=\s*(.+?)\s*""", refresh)
        if match:
            return match.group(1).strip("'\"") or Outcome("redirect", "刷新地址为空")
        return Outcome("unknown", "页面自动刷新，未确认最终状态")
    title = " ".join(head.title.lower().split())
    if any(token.lower() in title for token in rule.blocked_titles):
        return Outcome("access", "页面标题提示访问限制")
    if rule.title_contains and rule.title_contains.lower() not in title:
        return Outcome("unknown", "页面缺少预期标题")
    if rule.json_key or "json" in headers.get("content-type", "").lower():
        try:
            payload = json.loads(page.body)
        except (ValueError, RecursionError):
            return Outcome("unknown", "未取得完整的 JSON 响应")
        if isinstance(payload, dict) and (payload.get("errors") or payload.get("error")):
            if headers.get("x-ratelimit-remaining") == "0":
                return Outcome("limited", "接口额度已耗尽")
            return Outcome("api_error", "接口返回业务错误")
        if rule.json_key and (not isinstance(payload, dict) or rule.json_key not in payload):
            return Outcome("unknown", "缺少预期 JSON 字段")
    if code == 200 and "text/html" in headers.get("content-type", "") and not page.body.strip():
        return Outcome("unknown", "页面内容为空")
    return Outcome("ok", f"HTTP {code}，网页检查通过")


def inspect_chain(origin, rule, fetch, limit=6):
    url = origin
    seen, hops = set(), []
    for _ in range(limit + 1):
        outcome = destination(origin, url, rule)
        if outcome:
            return replace(outcome, hops=tuple(hops))
        key = urlsplit(url)._replace(fragment="").geturl()
        if key in seen:
            return Outcome("loop", "检测到循环跳转", tuple(hops))
        seen.add(key)
        response = fetch(url)
        hops.append(f"{host_of(url)} · {response.status}")
        result = classify(origin, url, response, rule)
        if isinstance(result, Outcome):
            return replace(result, hops=tuple(hops))
        try:
            url = urljoin(url, result)
        except ValueError:
            return Outcome("redirect", "无法解析跳转目标", tuple(hops))
    return Outcome("loop", "跳转次数超过限制", tuple(hops))
