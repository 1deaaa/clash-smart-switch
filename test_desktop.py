"""使用离屏 Qt 和临时文件测试桌面操作。"""
import os
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import ConfigApp, MonitorConfig, Qt, create_app
from test_switch_guard import MemoryController


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = create_app()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = pathlib.Path(temp.name)
        for key, value in [
            ("runtime_state.STATE_DIR", path), ("settings.STATE_DIR", path),
            ("settings.CONFIG_PATH", path / "config.json"), ("app.CONFIG_PATH", path / "config.json"),
            ("app.ConfigApp._tray", lambda _: None), ("app.ConfigApp.refresh", lambda _: None),
        ]:
            mock = patch(key, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.window = ConfigApp()
        self.addCleanup(self.window.deleteLater)
        self.window.graph = MemoryController().graph
        self.window._set_groups()
        self.window.groups.setCurrentIndex(self.window.groups.findData("开发"))

    def wait(self):
        deadline = time.monotonic() + 3
        while self.window.busy and time.monotonic() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)
        self.assertFalse(self.window.busy)

    def test_switch_view_keeps_group_selection(self):
        w = self.window
        w.follow.setChecked(False)
        w.model.setData(w.model.index(1, 0), Qt.Unchecked, Qt.CheckStateRole)
        self.assertTrue(w.save())
        w.groups.setCurrentIndex(w.groups.findData("会议"))
        self.assertTrue(w.observe.isChecked())
        self.assertTrue(w.save())
        w.groups.setCurrentIndex(w.groups.findData("开发"))
        self.assertEqual(w.model.selected, {"A", "C"})
        self.assertEqual(len(list(MonitorConfig.load().profiles())), 2)

    def test_filtered_toggle(self):
        w = self.window
        w.follow.setChecked(False)
        w.search.setText("b")
        self.assertEqual(w.filter.rowCount(), 1)
        w.toggle_visible()
        self.assertEqual(w.model.selected, {"A", "C"})
        w.search.clear()
        self.assertEqual(w.filter.rowCount(), 3)

    def test_subscription_replacement_does_not_restore_all(self):
        w = self.window
        w.follow.setChecked(False)
        self.assertTrue(w.save())
        w.graph["开发"]["all"] = ["D", "E"]
        w._update_nodes()
        self.assertFalse(w.model.follow)
        self.assertEqual(set(w._collect().candidates), {"A", "B", "C"})

    def test_service_start_and_stop(self):
        w = self.window
        with patch.object(w.manager, "start") as start, patch.object(w.manager, "stop") as stop:
            w.service_button.click()
            self.wait()
            self.assertTrue(w.running)
            w.service_button.click()
            self.wait()
            self.assertFalse(w.running)
            start.assert_called_once()
            stop.assert_called_once()

    def test_background_failure_restores_controls(self):
        def fail():
            raise ValueError("模拟错误")
        w = self.window
        w.task("测试", fail, self.fail)
        self.wait()
        self.assertTrue(w.pages.isEnabled())
        self.assertEqual(w.notice.text(), "模拟错误")

    def test_preset_and_retest(self):
        w = self.window
        w.preset.setCurrentText("Docker Registry")
        w.add_url()
        w.add_url()
        self.assertEqual(len(w._targets()), 2)
        with patch("app.client_for", return_value=MemoryController()):
            w.scan_button.click()
            self.wait()
        self.assertEqual(len(w.model.results), 3)

    def test_bundled_font_coverage(self):
        from PySide6.QtGui import QTextLayout
        self.window.current.ensurePolished()
        self.window.notice.ensurePolished()
        layout = QTextLayout("节点监控 120 ms", self.window.current.font())
        layout.beginLayout()
        layout.createLine()
        layout.endLayout()
        runs = layout.glyphRuns()
        self.assertTrue(runs)
        for run in runs:
            self.assertNotIn(0, run.glyphIndexes())
            self.assertEqual(run.rawFont().styleName(), "SemiBold")
        body = QTextLayout("站点 120 ms", self.window.notice.font())
        body.beginLayout()
        body.createLine()
        body.endLayout()
        for run in body.glyphRuns():
            self.assertEqual(run.rawFont().styleName(), "Regular")
        self.assertTrue({"Noto Sans SC", "Outfit"} <= {r.rawFont().familyName() for r in runs})

    def test_chart_gaps_and_target_status(self):
        w = self.window
        history = [{"time": 10, "status": "ok", "delay": 30},
                   {"time": 9, "status": "failed"}, {"time": 8, "status": "ok", "delay": 80}]
        w._show_record({"time": 10, "history": history,
                        "checks": {"1 · github.com": {"message": "正常", "kind": "ok", "hops": []}}})
        self.assertEqual(w.targets_view.item(0, 1).text(), "通过")
        self.assertIsNone(w.plot.samples[1].get("delay"))
        self.assertFalse(w.plot.grab().isNull())

    def test_layout_and_navigation(self):
        w = self.window
        w.resize(840, 540)
        for i in range(4):
            w.nav.button(i).click()
            self.qt.processEvents()
            self.assertEqual(w.pages.currentIndex(), i)
            self.assertLessEqual(w.minimumSizeHint().width(), 840)
