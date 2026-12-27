import io
import json
import pathlib
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import clash_switch
import runtime_state
from monitor_service import Monitor, MonitorConfig, probe_nodes_delays
from test_switch_guard import MemoryController


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = pathlib.Path(temp.name)
        for key, value in [("runtime_state.STATE_DIR", self.path), ("settings.STATE_DIR", self.path),
                           ("settings.CONFIG_PATH", self.path / "config.json"),
                           ("clash_switch.CONFIG_PATH", self.path / "config.json")]:
            p = patch(key, value)
            p.start()
            self.addCleanup(p.stop)
        self.controller = MemoryController()

    def monitor(self, **settings):
        cfg = MonitorConfig(group="开发", advanced_web_probe=False, failure_threshold=1, **settings)
        with patch("monitor_service.MihomoClient", return_value=self.controller):
            return Monitor(cfg)

    def test_stable_budget(self):
        names = [f"node-{i}" for i in range(100)]
        self.controller.graph = {name: {"type": "Vless"} for name in names}
        self.controller.graph["开发"] = {"type": "Selector", "all": names, "now": names[0]}
        monitor = self.monitor(test_urls=["https://one.test", "https://two.test", "https://three.test"])
        with patch.object(self.controller, "test_delay", wraps=self.controller.test_delay) as calls:
            for _ in range(10):
                self.assertEqual(monitor.check_once()["status"], "ok")
            self.assertEqual(calls.call_count, 120)
        self.assertFalse(self.controller.writes)

    def test_emergency_does_not_wait_for_slow_tail(self):
        release = threading.Event()
        def delay(proxy, *args):
            if proxy == "C":
                release.wait(3)
            return 35
        self.controller.test_delay = delay
        try:
            results = probe_nodes_delays(self.controller, MonitorConfig(), ["B", "C"], lambda *_: True)
            self.assertEqual(list(results), ["B"])
        finally:
            release.set()

    def test_paused_and_observing(self):
        self.controller.failed.add("A")
        runtime_state.pause("开发", 1)
        self.assertEqual(self.monitor().check_once()["status"], "paused")
        runtime_state.pause("开发", 0)
        self.assertEqual(self.monitor(observe_only=True).check_once()["status"], "observing")
        self.assertEqual(self.monitor().check_once(allow_switch=False)["status"], "observing")
        self.assertFalse(self.controller.writes)

    def test_actual_manual_change_causes_hold(self):
        monitor = self.monitor()
        monitor.check_once()
        self.controller.graph["开发"]["now"] = "子组"
        self.controller.failed.add("B")
        self.assertEqual(monitor.check_once()["status"], "paused")
        self.assertTrue(runtime_state.paused_until("开发"))
        self.assertFalse(self.controller.writes)

    def test_cli_creates_read_only_profile_and_never_overwrites(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(clash_switch.main(["init", "--group", "开发", "--json"]), 0)
            self.assertEqual(clash_switch.main(["init", "--group", "会议", "--json"]), 2)
        config = MonitorConfig.load()
        self.assertTrue(config.observe_only)
        self.assertEqual(config.group, "开发")

    def test_multi_group_roundtrip(self):
        cfg = MonitorConfig.combine([MonitorConfig(group="开发"), MonitorConfig(group="会议", observe_only=True)])
        cfg.save()
        self.assertEqual(list(cfg.profiles()), list(MonitorConfig.load().profiles()))
        cfg.group = "工具"
        cfg.save()
        self.assertEqual(json.loads((self.path / "previous.json").read_text(encoding="utf-8"))["group"], "开发")

    def test_service_lock(self):
        self.assertFalse(runtime_state.is_running())
        with runtime_state.exclusive("monitor"):
            self.assertTrue(runtime_state.is_running())
        self.assertFalse(runtime_state.is_running())

    def test_status_does_not_store_measurement_urls(self):
        runtime_state.publish("开发", {"status": "ok", "delays": {"https://x/?private=1": 2}, "nodes": {}})
        self.assertNotIn("private", str(runtime_state.status("开发")))
