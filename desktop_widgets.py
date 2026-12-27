"""桌面组件与视觉样式。列表使用模型，避免为每个节点创建控件。"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QLinearGradient, QPen, QPolygonF
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QWidget,
)

ACCENT = "#304FDB"
INK = "#191D2C"
MUTED = "#626A7C"
BAD = "#B53B28"

STYLE = """
QWidget { color: #191D2C; font-size: 14px; }
QMainWindow, QWidget#base, QDialog { background: #F5F6F9; }
QFrame#mast { background: #FFFFFF; border-bottom: 1px solid #DFE2EB; }
QLabel#brand { font-size: 25px; font-weight: 700; color: #161A29; }
QFrame#mast QPushButton#tab { padding: 15px 10px 13px; border-radius: 0; border: 0; border-bottom: 3px solid transparent; background: transparent; color: #5F6374; font-weight: 500; }
QFrame#mast QPushButton#tab:checked { color: #263FC3; border-color: #304FDB; font-weight: 650; }
QFrame#mast QPushButton#tab:hover, QFrame#mast QPushButton#tab:focus { color: #304FDB; background: #F3F5FF; }
QLabel#online { color: #2942C3; font-weight: 500; font-size: 13px; }
QFrame#card { background: #FFFFFF; border: 1px solid #E2E4EB; border-radius: 10px; }
QLabel#lead { font-size: 27px; font-weight: 650; }
QLabel#number { font-size: 17px; font-weight: 600; }
QLabel#section { font-size: 16px; font-weight: 600; }
QLabel#muted, QLabel#badge { color: #626A7C; font-size: 13px; }
QLabel#badge { color: #364DC4; font-weight: 500; }
QPushButton, QToolButton { background: #FFFFFF; border-radius: 6px; border: 1px solid #CFD2DD; padding: 7px 14px; font-weight: 500; }
QPushButton#quiet { background: transparent; padding: 4px 6px; border-color: transparent; color: #535F78; font-size: 13px; }
QPushButton#quiet:hover { color: #213EDE; background: #E8ECFF; }
QPushButton:hover { color: #263FC3; border-color: #8795EB; background: #F3F5FF; }
QPushButton:pressed { background: #E1E6FF; }
QPushButton#primary { background: #304FDB; border-color: #304FDB; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #233FC5; }
QPushButton#danger { color: #B53B28; border-color: #E6C8C1; }
QPushButton:disabled, QPushButton#primary:disabled { background: #EDEFF5; color: #81889C; border-color: #E2E5EF; }
QComboBox, QLineEdit, QSpinBox, QPlainTextEdit { border: 1px solid #CFD3DE; background: white; border-radius: 6px; padding: 7px; selection-background-color: #304FDB; }
QComboBox { padding: 6px 12px; padding-right: 22px; }
QComboBox QAbstractItemView, QMenu { background: white; selection-background-color: #E8EDFF; selection-color: #1D329F; }
QMenu::item { padding: 7px 15px; }
QMenu::item:selected { background: #E8EDFF; }
QTableView { background: white; alternate-background-color: #F8F9FC; border: 0; selection-color: #15256B; selection-background-color: #E6EBFF; }
QHeaderView::section { font-size: 13px; font-weight: 500; color: #61677A; border: none; padding: 8px 5px; background: #F3F4F8; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator, QTableView::indicator { width: 15px; height: 15px; }
QCheckBox::indicator:unchecked, QTableView::indicator:unchecked { background: white; border: 1px solid #949AAF; border-radius: 4px; }
QCheckBox::indicator:checked, QTableView::indicator:checked { border: 1px solid #304FDB; border-radius: 4px; background: #304FDB; image: url("@assets/check.svg"); }
QComboBox::drop-down { width: 22px; border: 0; }
QComboBox::down-arrow, QSpinBox::down-arrow { image: url("@assets/down.svg"); width: 14px; height: 14px; }
QSpinBox::up-arrow { image: url("@assets/up.svg"); width: 14px; height: 14px; }
QSpinBox::up-button, QSpinBox::down-button { width: 22px; border-left: 1px solid #DFE2EB; background: #F3F4F9; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: #E8ECFF; }
QPushButton:focus, QPushButton#quiet:focus, QComboBox:focus, QPlainTextEdit:focus, QSpinBox:focus, QLineEdit:focus { border-color: #304FDB; }
QPushButton#primary:focus { border: 2px solid #122770; padding: 6px 13px; }
QToolTip { border: 1px solid #D6D9E6; padding: 6px; background: white; color: #171E35; }
""".replace("@assets", (Path(__file__).resolve().parent / "assets").as_posix())


def logo():
    svg = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">
        <path d="M3 21L11 8C14 3 21 3 24 8L25 10L17 23C13 30 5 29 3 21Z" fill="#304FDB"/>
        <path d="M33 15L25 28C22 33 15 33 12 28L11 26L19 13C23 6 31 7 33 15Z" fill="#6F86FF"/>
        <path d="M11 26L19 13Q21 10 25 10L17 23Q15 26 11 26Z" fill="#192D99"/>
        <circle cx="10.4" cy="20.3" r="2.7" fill="white"/>
        <circle cx="25.6" cy="15.7" r="2.7" fill="white"/>
    </svg>"""
    pix = QPixmap(128, 128)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg).render(painter, QRectF(0, 0, 128, 128))
    painter.end()
    return QIcon(pix)


class LatencyPlot(QWidget):
    """按采样顺序绘图，失败处断线，不伪造缺失的延迟。"""
    def __init__(self):
        super().__init__()
        self.samples = []
        self.setMinimumHeight(88)
        self.setMouseTracking(True)
        self.setAccessibleName("最近检查的延迟曲线")

    def load(self, history):
        self.samples = list(reversed(history[:32]))
        self.update()

    def x_at(self, index):
        return 8 + (self.width() - 76) * index / max(1, len(self.samples) - 1)

    def mouseMoveEvent(self, event):
        if self.samples:
            sample = min(enumerate(self.samples), key=lambda pair: abs(self.x_at(pair[0]) - event.position().x()))[1]
            value = f"{sample['delay']} ms" if sample.get("delay") else sample.get("error", "无数据")
            self.setToolTip(time.strftime("%H:%M:%S", time.localtime(sample["time"])) + "   " + value)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        low, high = 10, self.height() - 14
        maximum = max([40] + [s.get("delay") or 0 for s in self.samples])
        ceiling = ((maximum * 11 // 10 + 19) // 20) * 20
        for i in range(3):
            y = low + (high - low) * i / 2
            painter.setPen(QPen(QColor("#E4E6F0"), 1, Qt.DashLine))
            painter.drawLine(QPointF(8, y), QPointF(self.width() - 62, y))
            painter.setPen(QColor(MUTED))
            painter.drawText(QRectF(self.width() - 65, y - 10, 65, 20), Qt.AlignRight | Qt.AlignVCenter,
                             f"{ceiling * (2 - i) // 2} ms")
        if not self.samples:
            painter.setPen(QColor(MUTED))
            painter.fillRect(QRectF(8, (low + high)/2-13, self.width()-70, 26), QColor("white"))
            painter.drawText(self.rect().adjusted(0, 0, -55, 0), Qt.AlignCenter, "检查后显示延迟变化")
        previous = None
        for index, sample in enumerate(self.samples):
            ms, x = sample.get("delay"), self.x_at(index)
            if not ms:
                previous = None
                painter.setPen(QPen(QColor(BAD), 2.8, Qt.SolidLine, Qt.RoundCap))
                painter.drawLine(QPointF(x, high-6), QPointF(x, high))
                continue
            point = QPointF(x, high - (high - low) * ms / ceiling)
            if previous is not None:
                fill = QLinearGradient(0, low, 0, high)
                fill.setColorAt(0, QColor("#39304FDB"))
                fill.setColorAt(1, QColor("#02304FDB"))
                painter.setPen(Qt.NoPen)
                painter.setBrush(fill)
                painter.drawPolygon(QPolygonF([previous, point, QPointF(x, high), QPointF(previous.x(), high)]))
                painter.setPen(QPen(QColor(ACCENT), 2.2, Qt.SolidLine, Qt.RoundCap))
                painter.drawLine(previous, point)
            if previous is None or index == len(self.samples) - 1 or sample["status"] == "switched":
                painter.setPen(QPen(QColor("white"), 1.8))
                painter.setBrush(QColor(ACCENT))
                painter.drawEllipse(point, 4.5, 4.5)
            previous = point
        painter.end()


def label(text="", style=""):
    widget = QLabel()
    widget.setTextFormat(Qt.PlainText)
    widget.setText(text)
    widget.setObjectName(style)
    return widget


def button(text, action, style=""):
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.setCursor(Qt.PointingHandCursor)
    widget.clicked.connect(action)
    return widget


def card():
    box = QFrame()
    box.setObjectName("card")
    return box


def setup_table(table, sizes):
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(36)
    header = table.horizontalHeader()
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    header.setMinimumSectionSize(36)
    for i, width in enumerate(sizes):
        if width:
            table.setColumnWidth(i, width)
        else:
            header.setSectionResizeMode(i, QHeaderView.Stretch)


def table(headers, sizes):
    view = QTableWidget(0, len(headers))
    view.setHorizontalHeaderLabels(headers)
    setup_table(view, sizes)
    return view


def rows(view, data):
    view.setRowCount(len(data))
    for i, row in enumerate(data):
        for j, value in enumerate(row):
            cell = QTableWidgetItem(str(value))
            cell.setToolTip(str(value))
            view.setItem(i, j, cell)


class NodeModel(QAbstractTableModel):
    headers = ("使用", "节点名称", "订阅来源", "初筛延迟", "检查结果")

    def __init__(self):
        super().__init__()
        self.nodes = []
        self.indexes = {}
        self.selected = set()
        self.results = {}
        self.current = ""
        self.follow = False

    def load(self, nodes, selected, follow, current):
        self.beginResetModel()
        self.nodes = nodes
        self.indexes = {node["name"]: i for i, node in enumerate(nodes)}
        self.selected = set(selected)
        self.current = current
        self.follow = follow
        self.results.clear()
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.nodes)

    def columnCount(self, parent=QModelIndex()):
        return len(self.headers)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headers[section]

    def data(self, index, role):
        if not index.isValid():
            return
        node = self.nodes[index.row()]
        name, col = node["name"], index.column()
        item = self.results.get(name, {})
        if role == Qt.CheckStateRole and col == 0:
            return Qt.Checked if self.follow or name in self.selected else Qt.Unchecked
        if role == Qt.UserRole:
            return item.get("delay", 1000000) if col == 3 else self.data(index, Qt.DisplayRole)
        if role == Qt.ForegroundRole:
            if col in (3, 4):
                return QColor(BAD if item.get("error") else ACCENT if item.get("delay") else MUTED)
            if name == self.current:
                return QColor(ACCENT)
        if role in (Qt.DisplayRole, Qt.ToolTipRole):
            return ("", ("●  " if self.current == name else "") + name, node["provider"],
                    f"{item['delay']} ms" if "delay" in item else "—",
                    item.get("error") or ("通过" if item.get("delay") else "未测"))[col]

    def flags(self, index):
        flags = super().flags(index)
        if index.column() == 0 and not self.follow:
            flags |= Qt.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role):
        if self.follow or role != Qt.CheckStateRole or index.column() != 0:
            return False
        name = self.nodes[index.row()]["name"]
        if value in (Qt.Checked, Qt.Checked.value):
            self.selected.add(name)
        else:
            self.selected.discard(name)
        self.dataChanged.emit(index, index, [Qt.CheckStateRole])
        return True

    def update_result(self, name, result):
        if name in self.indexes:
            self.results[name] = result
            row = self.indexes[name]
            self.dataChanged.emit(self.index(row, 3), self.index(row, 4))
