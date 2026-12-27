import os
import unittest
from unittest.mock import patch

from settings import MonitorConfig
from site_rules import Outcome, Page, Rule, classify, destination, inspect_chain, rule_for
from web_check import web_check


class RuleTests(unittest.TestCase):
    url = "https://aistudio.google.com/"
    rule = rule_for("aistudio.google.com", {})

    def chain(self, *pages):
        responses = iter(pages)
        return inspect_chain(self.url, self.rule, lambda _: next(responses))

    def test_same_site_and_relative(self):
        result = self.chain(Page(301, {"Location": "welcome"}), Page(200))
        self.assertEqual(result.kind, "ok")
        self.assertEqual(len(result.hops), 2)

    def test_login_return_parameter(self):
        target = "https://accounts.google.com/ServiceLogin?continue=/docs/available-regions"
        result = self.chain(Page(302, {"Location": target}))
        self.assertEqual(result.kind, "login")
        self.assertNotIn("continue", str(result))

    def test_footer_does_not_block(self):
        page = Page(200, body="<a href='/docs/available-regions'>Available regions for Google AI Studio</a>")
        self.assertTrue(self.chain(page).ok)

    def test_hash_routes_ignore_return_parameters(self):
        for route in ("#/signin?next=/docs/available-regions", "#!/signin"):
            self.assertEqual(destination(self.url, self.url + route, self.rule).kind, "login")
        for route in ("#help", "#/home?return=/signin", "#/signing"):
            self.assertIsNone(destination(self.url, self.url + route, self.rule))

    def test_login_retry_requires_opt_in_and_uses_original_url(self):
        login = Page(302, {"Location": "https://accounts.google.com/ServiceLogin"})
        rules = {"aistudio.google.com": {"browser": True}, "example.org": {"browser": True}}
        with patch("web_check.fetch_page", return_value=login), patch(
            "web_check.browser_check", return_value=Outcome("ok", "通过")
        ) as browser, patch.dict(os.environ, {"CLASH_SWITCH_STORAGE_STATE": ""}):
            self.assertEqual(web_check(7890, self.url, 1200, rules).kind, "login")
            os.environ["CLASH_SWITCH_STORAGE_STATE"] = "example.json"
            self.assertEqual(web_check(7890, self.url, 1200, {}).kind, "login")
            with patch("web_check.fetch_page", return_value=Page(401)):
                self.assertEqual(web_check(7890, "https://example.org/", 1200, rules).kind, "login")
            browser.assert_not_called()
            result = web_check(7890, self.url, 1200, rules)
            self.assertTrue(result.ok)
            self.assertEqual(result.hops, ("aistudio.google.com · 302",))
            browser.assert_called_once()
            self.assertEqual(browser.call_args.args[0], self.url)

    def test_refresh_header_and_html(self):
        for page in [Page(200, {"Refresh": "0; URL=/docs/available-regions/"}),
                     Page(200, body='<meta http-equiv="Refresh" content="1;url=/docs/available-regions">')]:
            self.assertEqual(self.chain(page).kind, "access")

    def test_boundaries(self):
        for target in ["https://github.com/", "http://aistudio.google.com/", "https://accounts.google.com.evil.com",
                       "https://aistudio.google.com:8080/"]:
            self.assertEqual(self.chain(Page(307, {"Location": target})).kind, "redirect")

    def test_age_and_permissions(self):
        self.assertEqual(destination(self.url, self.url + "docs/troubleshoot-ai-studio#age-requirements",
                                     self.rule).kind, "access")
        self.assertEqual(self.chain(Page(403)).kind, "access")

    def test_loop(self):
        self.assertEqual(self.chain(Page(308, {"Location": "/"})).kind, "loop")

    def test_blocking_signals(self):
        for status, expected in [(429, "limited"), (503, "server"), (511, "portal"), (401, "login")]:
            self.assertEqual(self.chain(Page(status)).kind, expected)
        self.assertEqual(self.chain(Page(200, {"cf-mitigated": "challenge"})).kind, "challenge")

    def test_registry_challenge_is_scoped(self):
        url = "https://registry-1.docker.io/v2/"
        page = Page(401, {"www-authenticate": 'Bearer realm="https://auth.docker.io/token"'})
        self.assertTrue(classify(url, url, page, Rule()).ok)
        self.assertEqual(self.chain(page).kind, "login")

    def test_json_and_custom_rule(self):
        rule = Rule(json_key="data")
        for body, kind in [('{"data":[]}', "ok"), ('{"errors":[1]}', "api_error"), ('{}', "unknown")]:
            self.assertEqual(classify(self.url, self.url, Page(200, {}, body), rule).kind, kind)
        custom = rule_for("example.org", {"example.org": {"title_contains": "Home"}})
        self.assertEqual(classify(self.url, self.url, Page(200), custom).kind, "unknown")

    def test_invalid_configuration(self):
        for field, value in [("timeout_ms", False), ("interval_seconds", 1),
                             ("test_urls", ["https://user:secret@example.com"]),
                             ("site_rules", {"example.com": {"browser": "no"}}),
                             ("additional_groups", [{"group": "A"}])]:
            with self.assertRaises(ValueError):
                MonitorConfig.from_dict({"group": "A", field: value})

    def test_legacy_hosts_do_not_leak(self):
        config = MonitorConfig.from_dict({"group": "AI", "allowed_redirect_hosts": ["github.com"]})
        self.assertEqual(config.version, 2)
        self.assertEqual(config.site_rules, {})

    def test_no_browser_by_default(self):
        with patch("web_check.fetch_page", return_value=Page(200)), patch("web_check.browser_check") as browser:
            self.assertTrue(web_check(7890, self.url, 1000, {}).ok)
            browser.assert_not_called()
