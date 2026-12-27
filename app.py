"""Clash 节点自动切换 桌面控制台。耗时任务只接收配置快照，界面更新统一回到主线程。"""
from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import replace

from PySide6.QtCore import QObject, QSortFilterProxyModel, Qt, QTimer, Signal, QSize
from PySide6.QtGui import QFont, QPalette, QFontDatabase, QColor
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QScrollArea, QSizePolicy, QSpinBox, QStackedWidget, QSystemTrayIcon, QTableView, QVBoxLayout, QWidget,
)

from desktop_widgets import ACCENT, BAD, INK, STYLE, NodeModel, button, card, label, rows, setup_table, logo, LatencyPlot, table
from mihomo_client import MihomoClient
from monitor_service import (
    Monitor, cache_node_result, probe_nodes_delays, switch_to_best_verified_candidate,
)
from clash_switch import client_for, diagnose
from runtime_state import CONFIG_PATH, ROOT, pause, paused_until, status
from service_manager import APP_NAME, MonitorServiceManager
from settings import MonitorConfig
from site_rules import TARGETS, host_of
from pathlib import Path

TITLES = ["运行概览", "候选节点", "站点检查", "监控设置"]
EVENTS = {
    "ok": "检查通过", "switched": "已切换", "failed": "等待复查", "probe_unavailable": "需要检查",
    "observing": "观察到故障", "paused": "已暂停", "protected": "保持选择",
    "no_candidate": "无可用备用", "error": "检查出错", "stopped": "已停止",
}


class Bus(QObject):
    call = Signal(object)


class NodeFilter(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.query = ""
        self.provider = ""

    def filterAcceptsRow(self, row, parent):
        node = self.sourceModel().nodes[row]
        return (not self.provider or self.provider == node["provider"]) and self.query in node["name"].casefold()


def line(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(10)
    for w in widgets:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def clock(timestamp):
    return time.strftime("%H:%M:%S", time.localtime(timestamp)) if timestamp else "—"


def spin(low, high, suffix=""):
    box = QSpinBox()
    box.setRange(low, high)
    box.setSuffix(suffix)
    box.setMinimumWidth(100)
    return box


class ConfigApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(logo())
        screen = self.screen().availableGeometry()
        self.resize(min(screen.width() - 40, 1080), min(screen.height() - 64, 728))
        self.setMinimumSize(840, 540)
        self.bus = Bus()
        self.bus.call.connect(lambda callback: callback(), Qt.QueuedConnection)
        self.closed = threading.Event()
        self.cancel = threading.Event()
        self.manager = MonitorServiceManager(ROOT)
        self.running = self.refreshing = self.busy = False
        self.active = ""
        self.graph = {}
        self.stamp = None
        self.local_events = []
        self.config_error = ""
        try:
            self.base = MonitorConfig.load()
        except (ValueError, OSError) as exc:
            self.base = MonitorConfig(observe_only=True)
            self.config_error = f"配置读取失败，请修复后重新打开：{exc}"
        self.profiles = {p.group: p for p in self.base.profiles() if p.group}
        self.saved_revision = self._revision()
        self._build()
        self._tray()
        self._set_groups()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(5000)
        QTimer.singleShot(0, self.refresh)

    def _build(self):
        base = QWidget()
        base.setObjectName("base")
        self.setCentralWidget(base)
        root = QVBoxLayout(base)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        mast = QFrame()
        mast.setObjectName("mast")
        header = QHBoxLayout(mast)
        header.setContentsMargins(20, 0, 23, 0)
        header.setSpacing(4)
        mark = label()
        mark.setPixmap(self.windowIcon().pixmap(36, 36))
        header.addWidget(mark)
        header.addWidget(label("Clash 自动切换", "brand"))
        header.addSpacing(16)
        self.nav = QButtonGroup(self)
        for i, title in enumerate(TITLES):
            tab = button(title, lambda _, n=i: self.show_page(n), "tab")
            tab.setShortcut(f"Ctrl+{i+1}")
            tab.setToolTip(f"{title}  Ctrl+{i+1}")
            tab.setCheckable(True)
            self.nav.addButton(tab, i)
            header.addWidget(tab)
        header.addStretch()
        self.service_state = label("正在读取", "online")
        header.addWidget(self.service_state)
        header.addSpacing(9)
        self.service_button = button("启动服务", self.toggle_service, "primary")
        header.addWidget(self.service_button)
        root.addWidget(mast)
        body = QVBoxLayout()
        body.setContentsMargins(24, 14, 24, 8)
        body.setSpacing(12)
        root.addLayout(body, 1)
        self.groups = QComboBox()
        self.groups.setMinimumWidth(196)
        self.groups.setMaximumWidth(305)
        self.groups.setAccessibleName("当前策略组")
        self.groups.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.groups.setToolTip("选择策略组。保存新组后会加入监控列表。")
        self.groups.currentIndexChanged.connect(self._change_group)
        self.save_button = button("保存配置", self.save)
        self.save_button.setShortcut("Ctrl+S")
        self.mode = label("仅观察", "badge")
        self.pause_button = button("暂停切换", self.toggle_pause, "quiet")
        body.addLayout(line(label("策略组", "muted"), self.groups, self.mode, None, self.pause_button, self.save_button))
        self.pages = QStackedWidget()
        self._overview()
        self._nodes()
        self._sites()
        self._settings()
        self.show_page(0)
        body.addWidget(self.pages, 1)
        self.controller_state = label("连接 Mihomo…", "muted")
        self.notice = label("", "muted")
        self.notice.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.notice.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.cancel_button = button("取消检查", self.cancel_task, "quiet")
        self.cancel_button.hide()
        self.footer = line(self.controller_state, self.notice, self.cancel_button, button("刷新连接", self.refresh, "quiet"))
        self.footer.setStretch(1, 1)
        body.addLayout(self.footer)

    def _page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.pages.addWidget(page)
        return layout

    def _overview(self):
        layout = self._page()
        block = card()
        top = QHBoxLayout(block)
        top.setContentsMargins(22, 17, 22, 18)
        top.setSpacing(24)
        left = QVBoxLayout()
        left.setSpacing(9)
        self.current = label("等待连接", "lead")
        self.current.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.current.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.test_button = button("检查当前节点", self.check, "primary")
        self.switch_button = button("立即切换", self.switch)
        self.test_button.setShortcut("Ctrl+Return")
        self.stats = [label("—", "number"), label("—", "muted"), label("—", "muted"), label("—", "muted")]
        left.addWidget(label("当前节点", "muted"))
        left.addWidget(self.current)
        left.addLayout(line(label("候选", "muted"), self.stats[1], None))
        left.addStretch()
        left.addLayout(line(self.test_button, self.switch_button, None))
        top.addLayout(left, 4)
        chart = QVBoxLayout()
        chart.setSpacing(6)
        chart.addLayout(line(label("最大延迟", "muted"), self.stats[0], None, label("上次检查", "muted"), self.stats[3]))
        self.plot = LatencyPlot()
        chart.addWidget(self.plot, 1)
        top.addLayout(chart, 6)
        layout.addWidget(block)
        bottom = QHBoxLayout()
        bottom.setSpacing(14)
        history = card()
        content = QVBoxLayout(history)
        content.setContentsMargins(16, 13, 16, 14)
        content.setSpacing(10)
        recent = label("最近活动", "section")
        recent.setMinimumHeight(30)
        content.addLayout(line(recent, None))
        self.events = table(["时间", "结果", "节点", "说明"], [75, 96, 0, 0])
        self.events.verticalHeader().setDefaultSectionSize(34)
        content.addWidget(self.events)
        self.empty = label("检查当前节点后，这里会显示监控记录。", "muted")
        self.empty.setAlignment(Qt.AlignCenter)
        content.addWidget(self.empty, 1)
        bottom.addWidget(history, 6)
        info = card()
        panel = QVBoxLayout(info)
        panel.setContentsMargins(16, 13, 16, 14)
        panel.setSpacing(10)
        panel.addLayout(line(label("站点状态", "section"), self.stats[2], None,
                             button("查看详情", lambda: self.show_page(2), "quiet")))
        self.targets_view = table(["目标站点", "结果"], [0, 94])
        self.targets_view.setAlternatingRowColors(False)
        self.targets_view.verticalHeader().setDefaultSectionSize(42)
        panel.addWidget(self.targets_view, 1)
        bottom.addWidget(info, 4)
        layout.addLayout(bottom, 1)

    def _nodes(self):
        layout = self._page()
        frame = card()
        body = QVBoxLayout(frame)
        body.setContentsMargins(16, 16, 16, 16)
        body.setSpacing(12)
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索节点名称")
        self.search.setPlaceholderText("搜索节点名称")
        self.provider = QComboBox()
        self.provider.setMaximumWidth(195)
        self.scan_button = button("全组测速", self.scan, "primary")
        self.pick = button("全选 / 取消可见项", self.toggle_visible)
        self.follow = QCheckBox("跟随整组")
        self.follow.setToolTip("包括将来加入该组的新节点")
        self.follow.toggled.connect(self._follow)
        body.addLayout(line(self.search, self.provider, self.scan_button))
        self.count = label("", "muted")
        body.addLayout(line(self.follow, self.pick, None, self.count))
        self.model = NodeModel()
        self.filter = NodeFilter()
        self.filter.setSourceModel(self.model)
        self.filter.setSortRole(Qt.UserRole)
        self.node_view = QTableView()
        self.node_view.setModel(self.filter)
        setup_table(self.node_view, [54, 0, 126, 106, 0])
        self.node_view.setSortingEnabled(True)
        self.node_view.sortByColumn(-1, Qt.AscendingOrder)
        self.model.dataChanged.connect(self._selection_changed)
        self.provider.currentIndexChanged.connect(self._filter)
        self.search.textChanged.connect(self._filter)
        body.addWidget(self.node_view, 1)
        self.pick_node = button("切换到选中行", self.switch_selected)
        body.addLayout(line(label("全组测速仅做初筛，不会改选节点。", "muted"), None, self.pick_node))
        layout.addWidget(frame)

    def _sites(self):
        layout = self._page()
        frame = card()
        body = QVBoxLayout(frame)
        body.setContentsMargins(16, 14, 16, 14)
        self.preset = QComboBox()
        self.preset.addItems(TARGETS)
        self.preset.setMinimumWidth(156)
        body.addLayout(line(label("测试网址", "section"), None, self.preset, button("添加目标", self.add_url)))
        self.urls = QPlainTextEdit()
        self.urls.setAccessibleName("测试网址，每行填写一个")
        self.urls.setPlaceholderText("每行一个 HTTP 或 HTTPS 网址")
        self.urls.setMaximumHeight(96)
        self.urls.textChanged.connect(self._counts)
        self.urls.textChanged.connect(lambda: self._target_summary({}))
        body.addWidget(self.urls)
        self.web = QCheckBox("复核 HTTP 响应、网页跳转与站点规则")
        body.addLayout(line(self.web, None, button("编辑规则", self.edit_rules)))
        layout.addWidget(frame)
        section = card()
        checks = QVBoxLayout(section)
        checks.setContentsMargins(16, 12, 16, 12)
        self.diagnose_button = button("诊断网站", self.diagnose, "primary")
        checks.addLayout(line(label("实际代理路径", "section"), None, self.diagnose_button))
        self.sites = table(["目标", "结果", "经过的站点"], [0, 0, 0])
        checks.addWidget(self.sites)
        self.routes = label("单次诊断会经本机代理访问网站，并查看相关活动连接。", "muted")
        self.routes.setWordWrap(True)
        self.routes.setMaximumHeight(54)
        checks.addWidget(self.routes)
        layout.addWidget(section, 1)

    def _settings(self):
        layout = self._page()
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        frame = card()
        body = QVBoxLayout(frame)
        body.setContentsMargins(20, 18, 20, 18)
        body.setSpacing(16)
        self.observe = QCheckBox("仅观察，后台不会自动切换节点")
        body.addWidget(label("自动切换", "section"))
        body.addWidget(self.observe)
        form = QGridLayout()
        form.setHorizontalSpacing(15)
        form.setVerticalSpacing(14)
        self.interval = spin(5, 86400, " 秒")
        self.threshold = spin(1, 20, " 次")
        self.timeout = spin(500, 30000, " ms")
        self.standby = spin(0, 32, " 个")
        self.hold = spin(0, 1440, " 分钟")
        for i, (title, widget) in enumerate([
            ("检查间隔", self.interval), ("连续失败", self.threshold), ("请求超时", self.timeout),
            ("备用池大小", self.standby), ("手动改选后暂停", self.hold),
        ]):
            widget.setAccessibleName(title)
            form.addWidget(label(title, "muted"), i // 2, i % 2 * 2)
            form.addWidget(widget, i // 2, i % 2 * 2 + 1)
        body.addLayout(form)
        hint = label("备用池越小，日常探测越少。设为 0 时仅在故障后寻找备用节点。", "muted")
        hint.setWordWrap(True)
        body.addWidget(hint)
        body.addWidget(label("已配置的策略组", "section"))
        self.profile_list = label("", "muted")
        self.profile_list.setWordWrap(True)
        body.addWidget(self.profile_list)
        self.remove_button = button("移除当前组", self.remove_group, "danger")
        body.addLayout(line(self.remove_button, None, button("控制接口", self.edit_controller)))
        if sys.platform.startswith("linux"):
            body.addWidget(button("取消用户级服务登录自启", self.disable_autostart))
        body.addStretch()
        scroll.setWidget(frame)
        layout.addWidget(scroll)


    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        self.nav.button(index).setChecked(True)


    def _tray(self):
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(self)
        menu.addAction("显示控制台", self.restore)
        menu.addAction("暂停或恢复当前组", self.toggle_pause)
        menu.addAction("关闭控制台", self.close)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip(APP_NAME)
        self.tray.activated.connect(lambda reason: self.restore() if reason == QSystemTrayIcon.Trigger else None)
        self.tray.show()
        self.footer.addWidget(button("收至托盘", self.hide, "quiet"))

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def notify(self, text, *, error=False):
        self.notice.setStyleSheet(f"color: {BAD if error else ACCENT};")
        self.notice.setText(text.splitlines()[0][:170] if text else "")
        self.notice.setToolTip(text)

    @staticmethod
    def _revision():
        if CONFIG_PATH.exists():
            info = CONFIG_PATH.stat()
            return info.st_mtime_ns, info.st_size, info.st_ino
        return None

    def _set_groups(self):
        names = list(dict.fromkeys([*self.profiles, *(g for g, p in self.graph.items() if p.get("type") == "Selector")]))
        chosen = self.active or next(iter(self.profiles), "")
        self.groups.blockSignals(True)
        self.groups.clear()
        self.groups.addItem("选择策略组…", "")
        for group in names:
            self.groups.addItem(group if group in self.profiles else f"{group}  (未保存)", group)
        self.groups.setCurrentIndex(max(0, self.groups.findData(chosen)))
        self.groups.blockSignals(False)
        if not hasattr(self, "draft") or chosen != self.active:
            self._load(chosen)

    def _change_group(self):
        name = self.groups.currentData() or ""
        if name == self.active:
            return
        if not self.discard():
            self.groups.blockSignals(True)
            self.groups.setCurrentIndex(self.groups.findData(self.active))
            self.groups.blockSignals(False)
            return
        self._load(name)
        self.notify("保存后将新增此组，其他组继续运行。" if name and name not in self.profiles else "已切换视图")

    def _load(self, name):
        self.active = name
        self.draft = self.profiles.get(name, replace(
            MonitorConfig(group=name, observe_only=True), controller_url=self.base.controller_url,
            controller_socket=self.base.controller_socket, controller_pipe=self.base.controller_pipe,
        ))
        self.local_events.clear()
        self.stamp = None
        cfg = self.draft
        self.rules = cfg.site_rules
        self.urls.setPlainText("\n".join(cfg.test_urls))
        self.web.setChecked(cfg.advanced_web_probe)
        self.observe.setChecked(cfg.observe_only)
        self.interval.setValue(cfg.interval_seconds)
        self.timeout.setValue(cfg.timeout_ms)
        self.threshold.setValue(cfg.failure_threshold)
        self.standby.setValue(cfg.standby_count)
        self.hold.setValue(cfg.manual_hold_minutes)
        self.search.clear()
        self.sites.setRowCount(0)
        self._target_summary({})
        self.routes.setText("单次诊断会经本机代理访问网站，并查看相关活动连接。")
        self._update_nodes(reset=True)
        self._show_record(status(name) if name else {})
        self._mode()

    def _update_nodes(self, reset=False):
        name = self.active
        if name and self.graph.get(name, {}).get("type") == "Selector":
            current, nodes = MihomoClient.parse_selector(self.graph, name)
        else:
            current, nodes = "", []
        self.current.setText(current or ("策略组未连接" if name else "请选择要监控的策略组"))
        self.current.setToolTip(self.current.text())
        if reset or nodes != self.model.nodes:
            selected = self.draft.candidates if reset else self.model.selected
            follow = not self.draft.candidates if reset else self.model.follow
            self.model.load(nodes, selected, follow, current)
            self.follow.setChecked(follow)
            self.pick.setEnabled(not follow)
            self.provider.clear()
            self.provider.addItem("全部订阅", "")
            for provider in sorted({n["provider"] for n in nodes}):
                self.provider.addItem(provider, provider)
            self._counts()
        elif self.model.current != current:
            self.model.current = current
            self.model.results.clear()
            self.model.layoutChanged.emit()
        self._buttons()

    def _filter(self):
        self.filter.query = self.search.text().strip().casefold()
        self.filter.provider = self.provider.currentData() or ""
        self.filter.invalidate()
        self._counts()

    def _follow(self, enabled):
        if self.model.follow and not enabled and not self.model.selected:
            self.model.selected = set(self.model.indexes)
        self.model.follow = enabled
        self.model.layoutChanged.emit()
        self.pick.setEnabled(not enabled)
        self._counts()

    def toggle_visible(self):
        shown = {self.model.nodes[self.filter.mapToSource(self.filter.index(i, 0)).row()]["name"]
                 for i in range(self.filter.rowCount())}
        if shown <= self.model.selected:
            self.model.selected -= shown
        else:
            self.model.selected |= shown
        self.model.layoutChanged.emit()
        self._counts()

    def _targets(self):
        return list(dict.fromkeys(v.strip() for v in self.urls.toPlainText().splitlines() if v.strip()))

    def _selection_changed(self, first, last, roles):
        if first.column() == 0:
            self._counts()

    def _counts(self, *_):
        total = len(self.model.nodes)
        selected = total if self.model.follow else len(self.model.selected & self.model.indexes.keys())
        stale = 0 if self.model.follow else len(self.model.selected - self.model.indexes.keys())
        self.stats[1].setText(f"{selected} / {total}")
        self.stats[2].setText(str(len(self._targets())))
        self.count.setText(f"已选 {selected} / {total}" + (f"  ·  {stale} 个已离线" if stale else ""))
        self.count.setToolTip("、".join(sorted(self.model.selected - self.model.indexes.keys())))

    def _mode(self):
        until = paused_until(self.active) if self.active else 0
        self.pause_button.setText("恢复切换" if until else "暂停切换")
        self.mode.setText("暂停至 " + clock(until) if until else
                          "未加入监控" if self.active not in self.profiles else
                          "仅观察" if self.draft.observe_only else "自动切换")
        self.profile_list.setText("  ·  ".join(self.profiles) or "尚未配置。选择策略组并保存即可加入监控。")
        self.remove_button.setEnabled(self.active in self.profiles and len(self.profiles) > 1)

    def _collect(self):
        if not self.active:
            raise ValueError("请先选择策略组")
        if not self.model.follow and not self.model.selected:
            raise ValueError("请至少勾选一个节点，或启用跟随整组")
        candidates = [] if self.model.follow else sorted(self.model.selected)
        cfg = replace(self.draft, group=self.active, candidates=candidates, test_urls=self._targets(),
                      observe_only=self.observe.isChecked(), advanced_web_probe=self.web.isChecked(),
                      timeout_ms=self.timeout.value(), interval_seconds=self.interval.value(),
                      standby_count=self.standby.value(), failure_threshold=self.threshold.value(),
                      manual_hold_minutes=self.hold.value(), site_rules=self.rules)
        cfg.validate()
        return cfg

    def discard(self):
        if not self.active:
            return True
        try:
            if self._collect() == replace(self.draft, candidates=sorted(self.draft.candidates)):
                return True
        except ValueError:
            pass
        return QMessageBox.question(self, "尚未保存", "放弃对当前组的修改？",
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _persist(self, profiles):
        if self.config_error:
            raise ValueError(self.config_error)
        if self.saved_revision != self._revision():
            raise ValueError("配置文件已被其他程序修改，请重新打开控制台后再保存")
        cfg = MonitorConfig.combine(list(profiles.values()))
        cfg.save()
        self.saved_revision = self._revision()
        self.profiles = profiles
        self.base = cfg

    def save(self):
        try:
            cfg = self._collect()
            if not cfg.observe_only and cfg.group not in self.graph:
                raise ValueError("策略组尚未连接，暂不能启用自动切换")
            self._persist({**self.profiles, self.active: cfg})
        except (ValueError, RuntimeError, OSError) as exc:
            self.notify(str(exc), error=True)
            return False
        self.draft = cfg
        self._set_groups()
        self._mode()
        self.notify("已保存 · " + ("仅观察，不会自动切换" if cfg.observe_only else "自动切换已启用"))
        return True

    def remove_group(self):
        if len(self.profiles) < 2 or self.active not in self.profiles:
            return
        if QMessageBox.question(self, "移除监控", f"停止监控 {self.active} 并移除它的配置？") != QMessageBox.Yes:
            return
        try:
            self._persist({key: cfg for key, cfg in self.profiles.items() if key != self.active})
        except (ValueError, RuntimeError, OSError) as exc:
            self.notify(str(exc), error=True)
            return
        self.active = ""
        self._set_groups()
        self.notify("已从监控列表移除")

    def add_url(self):
        url = TARGETS[self.preset.currentText()]
        if url not in self._targets():
            self.urls.appendPlainText(url)

    def edit_rules(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("当前组的站点规则")
        dialog.resize(580, 410)
        layout = QVBoxLayout(dialog)
        guide = label('按主机名覆盖内置规则。留空对象 {} 表示使用预设。\n示例  {"example.org": {"login_paths": ["/signin"], "expected": [200]}}', "muted")
        guide.setWordWrap(True)
        layout.addWidget(guide)
        editor = QPlainTextEdit(json.dumps(self.rules, ensure_ascii=False, indent=2))
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        while dialog.exec():
            try:
                rules = json.loads(editor.toPlainText())
                replace(self.draft, group=self.active or "预览", site_rules=rules).validate()
            except (ValueError, TypeError) as exc:
                QMessageBox.warning(self, "规则格式错误", str(exc))
                continue
            self.rules = rules
            self.notify("规则已更新，请保存配置")
            break

    def edit_controller(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("本机控制接口")
        form = QFormLayout(dialog)
        dialog.setMinimumWidth(470)
        form.addRow(label("所有组共用一个接口。全部留空时自动发现。", "muted"))
        fields = {}
        for key, title in [("controller_url", "本机 HTTP"), ("controller_pipe", "Windows 管道"),
                           ("controller_socket", "Unix Socket")]:
            edit = QLineEdit(getattr(self.base, key))
            fields[key] = edit
            form.addRow(title, edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            values = {key: edit.text().strip() for key, edit in fields.items()}
            if sum(bool(v) for v in values.values()) > 1:
                self.notify("只能填写一个控制接口", error=True)
                return
            self.base = replace(self.base, **values)
            self.profiles = {name: replace(cfg, **values) for name, cfg in self.profiles.items()}
            self.draft = replace(self.draft, **values)
            self.graph = {}
            self._update_nodes()
            self.refresh()
            self.notify("正在重新连接，确认后请保存配置")


    def _buttons(self):
        active = bool(self.active and self.active in self.graph)
        self.test_button.setEnabled(active)
        self.scan_button.setEnabled(active and bool(self.model.nodes))
        self.switch_button.setEnabled(active and bool(self.model.nodes))
        self.pick_node.setEnabled(active)
        self.pause_button.setEnabled(self.active in self.profiles)
        self.save_button.setEnabled(bool(self.active))
        self.service_button.setEnabled(self.running or bool(self.active))
        self.service_button.setText("停止服务" if self.running else "启动服务")
        self.service_state.setText("服务运行中" if self.running else "服务已停止")
        self.service_state.setStyleSheet(f"color: {ACCENT if self.running else '#626A7C'};")
        self.service_button.setObjectName("danger" if self.running else "primary")
        self.service_button.style().unpolish(self.service_button)
        self.service_button.style().polish(self.service_button)

    def _target_summary(self, checks):
        kinds = {"ok": "通过", "transport": "网络异常", "access": "访问受限", "limited": "已限流",
                 "login": "需登录", "server": "服务异常", "challenge": "需验证", "portal": "需认证"}
        entries = []
        for index, url in enumerate(self._targets(), 1):
            try:
                host = host_of(url)
            except ValueError:
                continue
            item = checks.get(f"{index} · {host}", {})
            text = kinds.get(item.get("kind"), "待确认" if item else "未检查")
            entries.append((host, text))
        rows(self.targets_view, entries)
        for row, (_, text) in enumerate(entries):
            self.targets_view.item(row, 1).setForeground(QColor(
                ACCENT if text == "通过" else "#767A8C" if text == "未检查" else BAD))

    def _show_checks(self, checks):
        self._target_summary(checks)
        rows(self.sites, [(host, info["message"], " → ".join(info["hops"]) or "—")
                          for host, info in checks.items()])

    def _show_record(self, record):
        history = sorted([*self.local_events, *record.get("history", [])], key=lambda r: r["time"], reverse=True)
        latest = history[0] if history else {}
        self.plot.load(history)
        self.stats[0].setText(f"{latest['delay']} ms" if latest.get("delay") else "—")
        self.stats[3].setText(clock(latest.get("time")))
        self.events.setVisible(bool(history))
        self.empty.setVisible(not history)
        rows(self.events, [
            (clock(item["time"]), EVENTS.get(item["status"], item["status"]), item.get("current", "—"),
             item.get("error") or ("→ " + item["selected"] if item.get("selected") else
                                   f"{item['delay']} ms" if item.get("delay") else "—"))
            for item in history[:50]
        ])
        for index, event in enumerate(history[:50]):
            kind = event["status"]
            if kind != "ok":
                self.events.item(index, 1).setForeground(QColor(ACCENT if kind == "switched" else BAD))
        if record.get("checks") and latest.get("time") == record.get("time"):
            self._show_checks(record["checks"])
        self.stamp = record.get("time")

    def _event(self, result):
        self.local_events.insert(0, {**result, "time": time.time()})
        del self.local_events[20:]
        self._show_record(status(self.active))
        if "checks" in result:
            self._show_checks(result["checks"])

    def post(self, callback):
        if not self.closed.is_set():
            self.bus.call.emit(callback)

    def background(self, task, done, fail):
        def worker():
            try:
                result = task()
            except Exception as exc:
                self.post(lambda error=str(exc): fail(error))
            else:
                self.post(lambda: done(result))
        threading.Thread(target=worker, daemon=True).start()

    def refresh(self):
        if self.busy or self.refreshing:
            return
        self.refreshing = True
        cfg = self.base
        active = self.active
        self._mode()

        def read():
            running = self.manager.is_running()
            record = status(active) if active else {}
            try:
                graph = client_for(cfg).proxies()
            except Exception as exc:
                return running, record, {}, str(exc)
            return running, record, graph, ""

        def done(data):
            self.refreshing = False
            if self.busy or cfg is not self.base:
                return
            running, record, graph, error = data
            self.running = running
            first = not self.graph
            self.graph = graph
            self.controller_state.setText("Mihomo 已连接" if graph else "Mihomo 未连接")
            if list(self.groups.itemData(i) for i in range(1, self.groups.count())) != list(
                    dict.fromkeys([*self.profiles, *(g for g, p in graph.items() if p.get("type") == "Selector")])):
                self._set_groups()
            self._update_nodes()
            if active == self.active and record.get("time") != self.stamp:
                self._show_record(record)
            if self.config_error or error:
                self.notify(self.config_error or error, error=True)
            elif not self.active:
                self.notify("先选择右上角的策略组，再检查当前节点。新组默认仅观察。")
            elif self.active not in graph:
                self.notify("策略组已从订阅中移除，请核对配置", error=True)
            elif first:
                self.notify("")

        def failed(message):
            self.refreshing = False
            self.notify(message, error=True)
        self.background(read, done, failed)

    def cancel_task(self):
        self.cancel.set()
        self.notify("已请求取消，正在等待在途请求结束")

    def task(self, text, worker, success, *, cancellable=True):
        if self.busy:
            return
        self.busy = True
        self.cancel = threading.Event()
        self.notify(text)
        for widget in (self.pages, self.groups, self.save_button, self.service_button, self.pause_button):
            widget.setEnabled(False)
        self.cancel_button.setVisible(cancellable)

        def finish():
            self.busy = False
            self.cancel_button.hide()
            for widget in (self.pages, self.groups, self.save_button, self.service_button):
                widget.setEnabled(True)
            self._buttons()
            QTimer.singleShot(300, self.refresh)

        def done(result):
            finish()
            if self.cancel.is_set():
                self.notify("操作已取消，请核对当前节点")
                return
            success(result)

        def failed(message):
            finish()
            self.notify(message, error=True)
            if self.active:
                self._event({"status": "error", "error": message, "current": self.current.text()})
        self.background(worker, done, failed)

    def config_for_task(self):
        try:
            return self._collect()
        except ValueError as exc:
            self.notify(str(exc), error=True)

    def check(self):
        cfg = self.config_for_task()
        if not cfg:
            return

        def done(result):
            self._event(result)
            if result.get("status") == "ok":
                self.notify(f"当前节点通过检查，最大延迟 {result['delay']} ms")
            else:
                self.notify(result.get("error") or "当前没有可检查的节点", error=True)
        self.task("正在检查当前节点…", lambda: Monitor(cfg, self.cancel).check_once(False), done)

    def diagnose(self):
        cfg = self.config_for_task()
        if not cfg:
            return

        def done(result):
            self._show_checks(result["checks"])
            lines = [f"{item['host']} · {item['rule']} · " + " / ".join(item["chains"])
                     for item in result["connections"]]
            detail = "\n".join([*lines, result.get("note", "")]).strip()
            self.routes.setText(detail)
            self.routes.setToolTip(detail)
            self.notify(f"Mihomo {result['version']}  ·  代理端口 {result['port']}  ·  诊断完成")
        self.task("正在检查响应与活动连接…", lambda: diagnose(client_for(cfg), cfg), done)

    def scan(self):
        cfg = self.config_for_task()
        if not cfg:
            return
        names = list(self.model.indexes)
        self.model.results.clear()
        self.model.layoutChanged.emit()

        def worker():
            index = 0

            def report(name, result):
                nonlocal index
                index += 1
                self.post(lambda i=index: self.notify(f"正在测速  {i} / {len(names)}"))
                self.post(lambda: self.model.update_result(name, result))
            return probe_nodes_delays(client_for(cfg), cfg, names, report, self.cancel)

        def done(data):
            count = sum(r["status"] == "ok" for r in data.values())
            self.notify(f"测速完成 · {count} 个通过，{len(data) - count} 个未通过")
        self.task("正在测速…", worker, done)

    def switch_selected(self):
        selected = self.node_view.currentIndex()
        if not selected.isValid():
            self.notify("请先选中一行", error=True)
            return
        self.switch(target=self.model.nodes[self.filter.mapToSource(selected).row()]["name"])

    def switch(self, checked=False, *, target=None):
        cfg = self.config_for_task()
        if not cfg:
            return
        current = self.model.current
        names = [name for name in self.model.indexes if name != current and (
            not cfg.candidates or name in cfg.candidates)]
        if target:
            names = [target] if target in names else []
        if not names:
            self.notify("没有可切换的其他节点，请先检查候选勾选状态", error=True)
            return
        action = f"切换到 {target}" if target else "从候选中选择第一个通过复核的节点"
        if QMessageBox.question(self, "确认手动切换",
                                f"将对 {cfg.group} {action}。手动操作也会在仅观察或暂停时生效，继续？",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return

        def worker():
            client = client_for(cfg)
            initial = client.proxies()
            now, _ = client.selector_group_snapshot(cfg.group, proxies=initial)
            if now != current:
                raise ValueError("当前选择已变化，请刷新")
            selected = None
            attempts = 0

            def report(name, item):
                nonlocal selected, attempts
                if item["status"] != "ok":
                    return False
                cache = {}
                cache_node_result(cache, name, item, 1)
                selected = switch_to_best_verified_candidate(
                    client, replace(cfg, candidates=[name]), current, cache, 1, initial=initial,
                    can_write=lambda: not self.cancel.is_set() and not self.closed.is_set())
                attempts += 1
                return bool(selected) or attempts >= 3
            probe_nodes_delays(client, cfg, names, report, self.cancel)
            if not selected:
                raise ValueError("没有通过复核的可写候选，已停止尝试")
            if cfg.manual_hold_minutes:
                pause(cfg.group, cfg.manual_hold_minutes)
            return selected

        def done(result):
            self._event(dict(result, status="switched", current=current))
            self.notify("已切换并复核 · " + result["selected"])
        self.task("正在复测候选并确认切换结果…", worker, done)

    def toggle_pause(self):
        if self.active not in self.profiles or self.busy:
            return
        if paused_until(self.active):
            pause(self.active, 0)
            self.notify("已取消暂停，按已保存的监控模式运行")
        else:
            from PySide6.QtWidgets import QInputDialog
            value, ok = QInputDialog.getInt(self, "暂停自动切换", "暂停分钟数", 30, 1, 1440)
            if not ok:
                return
            pause(self.active, value)
            self.notify("后台继续检查，暂停期间不会自动切换")
        self._mode()

    def toggle_service(self):
        if self.running:
            self.task("正在停止服务…", self.manager.stop, lambda _: self.service_done(False), cancellable=False)
        elif self.save():
            self.task("正在启动服务…", self.manager.start, lambda _: self.service_done(True), cancellable=False)

    def service_done(self, running):
        self.running = running
        self._buttons()
        self.notify("已请求启动后台服务" if running else "后台服务已停止")

    def disable_autostart(self):
        self.task("正在检查登录自启…", self.manager.disable_autostart,
                  lambda _: self.notify("用户级登录自启已关闭"), cancellable=False)

    def closeEvent(self, event):
        if self.busy:
            self.cancel_task()
            self.notify("已请求停止本次操作，收尾后即可关闭窗口")
            event.ignore()
            return
        if not self.discard():
            event.ignore()
            return
        self.closed.set()
        self.timer.stop()
        if self.tray:
            self.tray.hide()
        event.accept()


def create_app():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, "#F5F6F9")
    palette.setColor(QPalette.Base, "#FFFFFF")
    palette.setColor(QPalette.Text, INK)
    palette.setColor(QPalette.WindowText, INK)
    palette.setColor(QPalette.Button, "#FFFFFF")
    palette.setColor(QPalette.ButtonText, INK)
    palette.setColor(QPalette.Highlight, ACCENT)
    app.setPalette(palette)
    fonts = Path(__file__).resolve().parent / "assets" / "fonts"
    # Linux 的部分 Qt 字体后端会把可变字体固定在最细轴，显式加载两个静态字重。
    for face in ("NotoSansSC", "Outfit"):
        for weight in ("Regular", "SemiBold"):
            QFontDatabase.addApplicationFont(str(fonts / f"{face}-{weight}.ttf"))
    font = QFont()
    font.setFamilies(["Outfit", "Noto Sans SC", "Microsoft YaHei UI", "Noto Sans CJK SC", "WenQuanYi Micro Hei"])
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyleSheet(STYLE)
    return app


def main():
    app = create_app()
    window = ConfigApp()
    window.show()
    return app.exec()


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        qt = create_app()
        window = ConfigApp()
        from PySide6.QtGui import QTextLayout
        layout = QTextLayout("节点检查 123", window.current.font())
        layout.beginLayout()
        layout.createLine()
        layout.endLayout()
        fonts = {run.rawFont().familyName() for run in layout.glyphRuns()}
        if window.grab().isNull() or not {"Noto Sans SC", "Outfit"} <= fonts:
            sys.exit(1)
    elif "--service" in sys.argv:
        from monitor_service import main as run_service
        run_service()
    else:
        main()
