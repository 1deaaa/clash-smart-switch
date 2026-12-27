"""按需使用隔离的 Playwright 上下文，观察脚本导航和关键接口。"""
from __future__ import annotations

import os
import threading
import time
from html import escape

from site_rules import Outcome, Page, classify, destination, host_of

_BROWSER = threading.Lock()


def storage_state_for(host):
    if host == "aistudio.google.com":
        return os.environ.get("CLASH_SWITCH_STORAGE_STATE") or None
    return None


def browser_check(url, proxy, rule, timeout_ms):
    if not _BROWSER.acquire(blocking=False):
        return Outcome("unknown", "浏览器正在检查其他站点")
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, chromium_sandbox=True, proxy={"server": proxy},
                timeout=max(5000, timeout_ms),
            )
            try:
                state = storage_state_for(host_of(url))
                context = browser.new_context(storage_state=state, service_workers="block", accept_downloads=False)
                page = context.new_page()
                errors = []
                navigations = []

                def allow(route):
                    req = route.request
                    if req.is_navigation_request() and req.frame == page.main_frame:
                        navigations.append(req.url)
                        blocked = destination(url, req.url, rule)
                        if blocked or len(navigations) > 7 or req.method != "GET":
                            errors.append(blocked or Outcome("redirect", "导航过多或需要提交表单"))
                            route.abort()
                            return
                    if req.resource_type in {"media", "font", "image"}:
                        route.abort()
                    else:
                        route.continue_()

                def received(response):
                    req = response.request
                    if not req.url.startswith(("http://", "https://")):
                        return
                    main = req.is_navigation_request() and req.frame == page.main_frame
                    critical = req.resource_type in {"xhr", "fetch"} and host_of(req.url) in rule.api_hosts
                    if not (main or critical):
                        return
                    headers = response.headers
                    if response.status >= 400 or "cf-mitigated" in headers:
                        result = classify(url, req.url, Page(response.status, headers), rule)
                        if isinstance(result, Outcome) and not result.ok:
                            errors.append(result)

                page.route("**/*", allow)
                page.on("response", received)
                budget = max(3000, timeout_ms)
                end = time.monotonic() + budget / 1000
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=budget)
                    while time.monotonic() < end and not errors:
                        page.wait_for_timeout(150)
                        blocked = destination(url, page.url, rule)
                        if blocked:
                            return blocked
                        if rule.ready_selector and page.locator(rule.ready_selector).first.is_visible():
                            break
                except Exception:
                    return errors[0] if errors else Outcome("unknown", "脚本导航未完成")
                if errors:
                    return errors[0]
                if rule.ready_selector and not page.locator(rule.ready_selector).first.is_visible():
                    return Outcome("unknown", "页面未出现指定元素")
                title = page.title()
                if not title and not rule.ready_selector:
                    return Outcome("unknown", "浏览器未取得页面标题")
                return classify(url, page.url, Page(200, {}, f"<title>{escape(title)}</title>"), rule)
            finally:
                browser.close()
    except ImportError:
        return Outcome("unknown", "浏览器复核需要安装 Playwright 和 Chromium")
    except Exception:
        return Outcome("unknown", "浏览器不可用，请检查 Chromium、沙箱与可选登录态")
    finally:
        _BROWSER.release()
