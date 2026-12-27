"""桌面组件与视觉样式。列表使用模型，避免为每个节点创建控件。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
)

ACCENT = "#087E71"
INK = "#102239"
MUTED = "#607287"
BAD = "#B43B26"

STYLE = """
QWidget { color: #162C43; font-size: 14px; }
QMainWindow, QWidget#base, QDialog { background: #F3F6F9; }
QFrame#sidebar { background: #10253B; }
#sidebar QLabel { color: #9DB6CC; font-size: 12px; }
#sidebar QLabel#brand { color: white; font-size: 21px; font-weight: 700; }
#sidebar QPushButton { color: #C8D8E7; text-align: left; border: 0; background: transparent; padding: 11px 13px; }
#sidebar QPushButton:hover { background: #1A334F; }
#sidebar QPushButton:checked { background: #1C4353; color: #81E5CB; font-weight: 600; }
#sidebar QLabel#online { color: #81E5CB; font-size: 14px; font-weight: 600; }
QFrame#card { background: white; border: 1px solid #DFE6ED; border-radius: 12px; }
QLabel#pageTitle { font-size: 22px; font-weight: 700; color: #102239; }
QLabel#lead { font-size: 21px; font-weight: 700; }
QLabel#section { font-size: 15px; font-weight: 650; }
QLabel#muted { color: #5A6E84; font-size: 13px; }
QLabel#badge { background: #E3F5F0; color: #076C62; padding: 5px 10px; border-radius: 6px; font-size: 13px; }
QPushButton, QToolButton { background: white; border-radius: 7px; border: 1px solid #CAD5DF; padding: 8px 14px; font-weight: 500; }
QPushButton:hover { color: #087E71; border-color: #087E71; background: #F1FAF8; }
QPushButton:pressed { background: #D5EDE7; }
QPushButton#primary { background: #087E71; border: 1px solid #087E71; color: white; font-weight: 600; }
QPushButton#primary:hover { background: #05675C; }
QPushButton#danger { color: #AE3A27; border-color: #EDC5BB; }
QPushButton:disabled, QPushButton#primary:disabled { background: #E8EDF2; color: #8496A7; border-color: #DCE4EB; }
QPushButton:focus, QComboBox:focus, QPlainTextEdit:focus, QSpinBox:focus, QLineEdit:focus { border-color: #087E71; }
QComboBox, QLineEdit, QSpinBox, QPlainTextEdit { border: 1px solid #CDD8E2; background: white; border-radius: 6px; padding: 7px; selection-background-color: #087E71; }
QComboBox QAbstractItemView, QMenu { background: white; selection-background-color: #DCF3EE; selection-color: #076C62; }
QMenu::item { padding: 7px 15px; }
QMenu::item:selected { background: #DCF3EE; }
QTableView { background: white; alternate-background-color: #F7F9FB; border: 0; selection-color: #17394B; selection-background-color: #E0F4EF; outline: none; }
QHeaderView::section { font-size: 12px; color: #5B7187; border: none; padding: 7px 5px; background: #EFF4F8; text-align: left; }
QCheckBox { spacing: 7px; }
QCheckBox::indicator, QTableView::indicator { width: 14px; height: 14px; }
QCheckBox::indicator:unchecked, QTableView::indicator:unchecked { background: white; border: 1px solid #91A7B7; border-radius: 3px; }
QCheckBox::indicator:checked, QTableView::indicator:checked { border: 1px solid #087E71; border-radius: 3px; background: #087E71; image: url("@assets/check.svg"); }
QComboBox::drop-down { width: 20px; border: 0; }
QComboBox::down-arrow, QSpinBox::down-arrow { image: url("@assets/down.svg"); width: 14px; height: 14px; }
QSpinBox::up-arrow { image: url("@assets/up.svg"); width: 14px; height: 14px; }
QSpinBox::up-button, QSpinBox::down-button { width: 22px; border-left: 1px solid #DCE2EB; background: #EFF4F8; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover { background: #D8EFEA; }
QToolTip { border: 1px solid #BFCFDC; padding: 4px; background: white; color: #18374F; }
QSplitter::handle { background: transparent; }
""".replace("@assets", (Path(__file__).resolve().parent / "assets").as_posix())


def symbol(name, color="#ADD0DA"):
    paths = {
        "overview": "M3 3h7v10H3z M14 3h7v6h-7z M14 13h7v8h-7z M3 17h7v4H3z",
        "nodes": "M12 8v5M5 16v-3h14v3M9 2h6v6H9zM2 16h6v6H2zM16 16h6v6h-6z",
        "sites": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M2 12h20M12 2q-9 10 0 20 9-10 0-20",
        "settings": "M3 6h4m4 0h10M3 12h11m4 0h3M3 18h4m4 0h10M7 4h4v4H7zM14 10h4v4h-4zM7 16h4v4H7z",
        "logo": "M2 13h4l4-8 4.5 14 3-8H22",
    }
    logo = name == "logo"
    bg = '<rect width="24" height="24" rx="7" fill="#25B89D"/>' if logo else ""
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{bg}'
           f'<path d="{paths[name]}" stroke="{color}" stroke-width="{2 if logo else 1.65}" '
           'fill="none" stroke-linejoin="round" stroke-linecap="round"/></svg>')
    pix = QPixmap(96, 96)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter, QRectF(0, 0, 96, 96))
    painter.end()
    return QIcon(pix)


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
