"""控制器回放仅使用内存拓扑，不依赖用户配置。"""
import copy
import unittest
from unittest.mock import patch

from mihomo_client import MihomoClient, MihomoError
from monitor_service import Monitor, MonitorConfig
from switch_guard import SelectionConflict, apply_selection, plan_changes


class MemoryController(MihomoClient):
    def __init__(self):
        self.graph = {
            "开发": {"type": "Selector", "now": "A", "all": ["A", "子组"]},
            "子组": {"type": "Selector", "now": "B", "all": ["B", "C"]},
            "会议": {"type": "Selector", "now": "D", "all": ["D", "E", "F", "G"]},
            **{name: {"type": "Vless"} for name in "ABCDEFG"},
        }
        self.writes = []
        self.failed = set()

    def proxies(self):
        return copy.deepcopy(self.graph)

    def select(self, group, proxy):
        assert proxy in self.graph[group]["all"]
        self.graph[group]["now"] = proxy
        self.writes.append((group, proxy))

    def test_delay(self, proxy, *args):
        if proxy in self.failed:
            raise MihomoError("模拟超时")
        return 10


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.client = MemoryController()
        self.initial = self.client.proxies()

    def apply(self, verify=lambda: None):
        apply_selection(self.client, "开发", "C", self.initial, verify)

    def monitor(self, candidates):
        config = MonitorConfig(group="开发", candidates=candidates, advanced_web_probe=False)
        with patch("monitor_service.MihomoClient", return_value=self.client):
            return Monitor(config)

    def test_nested_switch(self):
        self.apply()
        self.assertEqual(self.client.writes, [("子组", "C"), ("开发", "子组")])
        self.assertEqual(self.client.selector_group_snapshot("开发")[0], "C")

    def test_shared_child(self):
        self.initial["会议"]["all"].append("子组")
        with self.assertRaises(MihomoError):
            plan_changes(self.initial, "开发", "C")

    def test_rollback_restores_all_steps(self):
        def failed():
            raise MihomoError("复核失败")
        with self.assertRaises(MihomoError):
            self.apply(failed)
        self.assertEqual(self.client.graph, self.initial)

    def test_external_choice_before_write(self):
        self.client.graph["开发"]["now"] = "子组"
        with self.assertRaises(SelectionConflict):
            self.apply()
        self.assertFalse(self.client.writes)

    def test_external_choice_during_verify(self):
        def changed():
            self.client.graph["子组"]["now"] = "B"
        with self.assertRaises(SelectionConflict):
            self.apply(changed)
        self.assertEqual(len(self.client.writes), 2)

    def test_subscription_removed(self):
        self.client.failed = {"A", "D"}
        self.monitor(["A", "已删除"]).check_once()
        self.assertFalse(self.client.writes)

    def test_all_failed_after_healthy_round(self):
        monitor = self.monitor(["A", "B", "C"])
        monitor.check_once()
        self.client.failed = set("ABC")
        monitor.check_once()
        self.assertFalse(self.client.writes)
