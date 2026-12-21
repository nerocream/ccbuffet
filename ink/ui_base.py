from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QThread, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

DARK = dict(
    bg="#14181e",
    panel="#1c2129",
    card="#242b35",
    line="#323a47",
    fg="#edf1f7",
    soft="#a1adbb",
    dim="#828fa0",
    mint="#73e2c1",
    mintbg="#203d3a",
    hover="#2b3441",
    canvas="#11151b",
    amber="#f6bd76",
    red="#ff9183",
    active="#183932",
)
LIGHT = dict(
    bg="#f1f4f6",
    panel="#ffffff",
    card="#f0f3f6",
    line="#dbe1e6",
    fg="#192331",
    soft="#536274",
    dim="#627186",
    mint="#08765f",
    mintbg="#d8f2ea",
    hover="#e7ecf2",
    canvas="#e1e6eb",
    amber="#98530d",
    red="#ad3431",
    active="#d3f2e7",
)
C = dict(DARK)
ICON_PATHS = {
    "plus": "M12 5v14M5 12h14",
    "up": "M5 15l7-7 7 7",
    "left": "M15 6l-6 6 6 6",
    "right": "M9 6l6 6-6 6",
    "down": "M6 9l6 6 6-6",
    "x": "M6 6l12 12M18 6L6 18",
    "minus": "M5 12h14",
    "folder": "M3 19V5h6l2 2h10v12z M3 10h18",
    "open": "M3 19V5h6l2 2h9v3M3 19l3-8h16l-3 8z",
    "book": "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14",
    "archive": "M3 4h18v4H3z M5 8v12h14V8 M10 12h4",
    "merge": "M5 19v-2q0-5 7-5V4m-4 4 4-4 4 4M19 19v-2q0-5-7-5",
    "edit": "M4 16l12-12 4 4-12 12H4zM13 7l4 4M13 20h7",
    "box": "M3 3h18v18H3z M12 7v10M7 12h10",
    "settings": "M3 6h4m4 0h10M3 12h10m4 0h4M3 18h4m4 0h10 M7 4h4v4H7z M13 10h4v4h-4z M7 16h4v4H7z",
    "stats": "M4 20V10h3v10z M11 20V4h3v16z M18 20v-7h3v7z",
    "play": "M6 4l14 8-14 8z",
    "pause": "M8 5v14M16 5v14",
    "stop": "M5 5h14v14H5z",
    "scan": "M3 8V3h5m8 0h5v5M3 16v5h5m8 0h5v-5 M6 12h12M9 8h6m-6 8h6",
    "fit": "M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6M8 8h8v8H8z",
    "upload": "M4 16v4h16v-4M12 15V4l-5 5m5-5 5 5",
    "refresh": "M20 10A8 8 0 1 0 19 16 M20 4v6h-6",
    "eye": "M2 12q10-16 20 0-10 16-20 0zM15 12a3 3 0 1 0-6 0 3 3 0 1 0 6 0",
    "more": "M5 12h1m5 0h1m5 0h1",
    "check": "M4 12l5 5L20 6",
    "back": "M4 12h16M4 12l7-7M4 12l7 7",
}


def icon(name, color=None, size=18):
    color = color or C["soft"]
    path = ICON_PATHS.get(name, "")
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" stroke="{color}" fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="{3 if name == "more" else 1.8}"><path d="{path}"/></svg>'
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    QSvgRenderer(svg.encode()).render(p)
    p.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


def logo(size=64):
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 32, size / 32)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#73e2c1"))
    p.drawRoundedRect(QRectF(2, 2, 60, 60), 16, 16)
    p.setBrush(QColor("#142923"))
    p.drawRoundedRect(QRectF(12, 15, 40, 30), 6, 6)
    p.drawPolygon([QPointF(21, 43), QPointF(21, 53), QPointF(32, 43)])
    p.setPen(QPen(QColor("#73e2c1"), 3.5, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(21, 26, 43, 26)
    p.drawLine(21, 34, 34, 34)
    p.end()
    pix.setDevicePixelRatio(2)
    return pix


def style(app, theme):
    from PySide6.QtGui import QFontDatabase

    if "Microsoft YaHei UI" not in QFontDatabase.families():
        for name in ["msyh.ttc", "msyhbd.ttc"]:
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + name)
    C.update(LIGHT if theme == "light" else DARK)
    C["icons"] = Path(__file__).with_name("icons").as_posix()
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(
        """
    QWidget {color:%(fg)s; font-family:"Microsoft YaHei UI"; font-size:13px;}
    QMainWindow, QDialog, QWidget#Root {background:%(bg)s;}
    QToolTip {background:%(card)s; color:%(fg)s; padding:5px; border:1px solid %(line)s;}
    QLabel{background:transparent;}
    QLabel#muted {color:%(soft)s;}
    QLabel#fine {font-size:12px; color:%(dim)s;}
    QLabel#section {font-weight:600; font-size:14px;}
    QLabel#title {font-weight:700; font-size:20px;}
    QLabel#big {font-size:24px; font-weight:700;}
    QLabel#accent {color:%(mint)s;font-weight:600;}
    QLabel#warning {color:%(amber)s;}
    QWidget#panel, QFrame#panel {background:%(panel)s;}
    QFrame#sidebar {background:%(panel)s;border-right:1px solid %(line)s;}
    QFrame#bar {background:%(panel)s;border-top:1px solid %(line)s;}
    QFrame#line {background:%(line)s;}
    QFrame#card {background:%(panel)s; border-radius:12px; border:1px solid %(line)s;}
    QFrame#info {background:%(card)s; border-radius:8px;}
    QFrame#viewer {background:%(canvas)s; border:1px solid %(line)s;border-radius:11px;}
    QGroupBox {font-weight:600;border:1px solid %(line)s;border-radius:9px;margin-top:14px;padding:16px 12px 10px;}
    QGroupBox::title {subcontrol-origin:margin;left:12px;padding:0 5px;}
    QPushButton,QToolButton {border:1px solid %(line)s;border-radius:7px;padding:7px 11px;background:%(card)s;min-height:18px;}
    QPushButton:hover,QToolButton:hover {background:%(hover)s; border-color:%(dim)s;}
    QPushButton#ghost {background:transparent;border-color:transparent;color:%(soft)s;padding:6px 8px;}
    QPushButton#ghost:hover {background:%(hover)s;color:%(fg)s;}
    QPushButton:checked,QPushButton#ghost:checked {color:%(mint)s;background:%(mintbg)s;border-color:transparent;font-weight:600;}
    QPushButton#primary {background:#73e2c1;color:#0e3028;font-weight:700;border-color:#73e2c1;padding:8px 15px;}
    QPushButton#primary:hover {background:#96eed0;}
    QPushButton:disabled,QPushButton#primary:disabled,QPushButton#ghost:disabled,QComboBox:disabled {color:%(dim)s;background:%(card)s;border-color:transparent;}
    QPushButton#danger {color:%(red)s;}
    QPushButton::menu-indicator {width:0;}
    QComboBox,QLineEdit,QSpinBox,QDoubleSpinBox,QPlainTextEdit {background:%(canvas)s; border:1px solid %(line)s; border-radius:6px;padding:6px 9px;min-height:19px;selection-background-color:%(mintbg)s;selection-color:%(mint)s;}
    QComboBox:hover,QLineEdit:focus,QPlainTextEdit:focus,QSpinBox:focus,QDoubleSpinBox:focus {border-color:%(mint)s;}
    QComboBox::drop-down {width:21px;border:none;}
    QComboBox::down-arrow,QSpinBox::down-arrow,QDoubleSpinBox::down-arrow {image:url("%(icons)s/down.svg");width:13px;height:13px;}
    QSpinBox::up-arrow,QDoubleSpinBox::up-arrow {image:url("%(icons)s/up.svg");width:13px;height:13px;}
    QSpinBox::up-button,QDoubleSpinBox::up-button,QSpinBox::down-button,QDoubleSpinBox::down-button {border:0;width:23px;background:transparent;}
    QComboBox QAbstractItemView,QMenu {background:%(panel)s;border:1px solid %(line)s;selection-background-color:%(mintbg)s;selection-color:%(mint)s;padding:5px;}
    QMenu::item {padding:7px 20px;border-radius:4px;}
    QMenu::item:selected {background:%(mintbg)s;color:%(mint)s;}
    QMenu::separator {height:1px;background:%(line)s;margin:5px;}
    QCheckBox,QRadioButton {spacing:7px;}
    QCheckBox::indicator {width:15px;height:15px;border:1px solid %(dim)s;border-radius:4px;background:%(card)s;}
    QCheckBox::indicator:checked {background:#73e2c1;border:1px solid #73e2c1;image:url("%(icons)s/check.svg");}
    QListWidget,QScrollArea {background:transparent;border:0;outline:0;}
    QListWidget::item {padding:9px 8px;border-radius:7px;margin:2px 0;}
    QListWidget::item:hover {background:%(hover)s;}
    QListWidget::item:selected {background:%(mintbg)s;color:%(mint)s;}
    QListWidget#rich::item {padding:0;margin:2px 0;}
    QTableWidget {background:%(canvas)s;gridline-color:%(line)s;border:1px solid %(line)s;border-radius:6px;selection-background-color:%(mintbg)s;selection-color:%(mint)s;}
    QHeaderView::section {border:0;background:%(card)s;padding:7px;color:%(soft)s;}
    QTabWidget::pane {border:0;border-top:1px solid %(line)s;}
    QTabBar::tab {color:%(soft)s;padding:10px 14px;border-bottom:2px solid transparent;}
    QTabBar::tab:selected {color:%(mint)s;border-color:%(mint)s;font-weight:600;}
    QScrollBar:vertical {background:transparent;width:8px;}
    QScrollBar:horizontal {background:transparent;height:8px;}
    QScrollBar::handle {background:%(line)s;min-height:26px;min-width:26px;border-radius:4px;}
    QScrollBar::add-line,QScrollBar::sub-line {height:0;width:0;}
    QScrollBar::add-page,QScrollBar::sub-page {background:transparent;}
    QProgressBar {background:%(line)s;border:0;border-radius:3px;height:6px;max-height:6px;}
    QProgressBar::chunk {background:%(mint)s;border-radius:3px;}
    QGraphicsView {border:none;background:transparent;}
    """
        % C
    )


def label(text, role="", wrap=False):
    w = QLabel(str(text))
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(role)
    w.setWordWrap(wrap)
    return w


def button(text, fn=None, kind="", glyph="", tip=None):
    b = QPushButton(text)
    b.setObjectName(kind)
    b.setCursor(Qt.PointingHandCursor)
    b.setAutoDefault(False)
    if glyph:
        b.setIcon(icon(glyph, "#112e27" if kind == "primary" else None))
        b.setIconSize(QSize(17, 17))
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    if fn:
        b.clicked.connect(lambda checked=False: fn())
    return b


class _WheelGuard(QObject):
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel:
            # Skip the editor's handler, leaving the wheel for the parent scroll area.
            event.ignore()
            return True
        return False


def prevent_wheel_edit(field):
    """Keep click and keyboard editing, even when the pointer moves across a scrollable form."""
    field.setFocusPolicy(Qt.StrongFocus)
    field.installEventFilter(_WheelGuard(field))
    return field


def choose_item(parent, title, prompt, items):
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(prompt)
    dialog.setComboBoxItems(items)
    dialog.setComboBoxEditable(False)
    prevent_wheel_edit(dialog.findChild(QComboBox))
    accepted = dialog.exec() == QInputDialog.Accepted
    answer = dialog.textValue()
    dialog.deleteLater()
    return answer, accepted


def combo(values, selected=None):
    b = prevent_wheel_edit(QComboBox())
    b.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    b.setMinimumContentsLength(6)
    for k, v in values.items() if isinstance(values, dict) else [(v, v) for v in values]:
        b.addItem(str(v), k)
    if selected is not None and b.findData(selected) >= 0:
        b.setCurrentIndex(b.findData(selected))
    return b


def layout(typ, parent=None, m=0, gap=8):
    box = typ(parent) if parent else typ()
    box.setContentsMargins(*(m if isinstance(m, tuple) else (m,) * 4))
    box.setSpacing(gap)
    return box


def row(*widgets, gap=8):
    box = layout(QHBoxLayout, gap=gap)
    for w in widgets:
        if isinstance(w, int):
            box.addStretch(w)
        elif isinstance(w, QWidget):
            box.addWidget(w)
        else:
            box.addLayout(w)
    return box


def frame(role="card", m=14, gap=10, horizontal=False):
    w = QFrame()
    w.setObjectName(role)
    return w, layout(QHBoxLayout if horizontal else QVBoxLayout, w, m, gap)


def scrollbox(m=12):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    body = QWidget()
    body.setObjectName("Root")
    box = layout(QVBoxLayout, body, m, 12)
    scroll.setWidget(body)
    return scroll, box


def divider():
    w = QFrame()
    w.setObjectName("line")
    w.setFixedHeight(1)
    return w


def browse(path):
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.resolve())))


def alert(parent, text, title="ccbuffet"):
    msg = QMessageBox(parent)
    msg.setTextFormat(Qt.PlainText)
    msg.setWindowTitle(title)
    msg.setText(str(text)[:800])
    msg.addButton("知道了", QMessageBox.AcceptRole)
    msg.exec()


def confirm(parent, text, accept="继续"):
    msg = QMessageBox(parent)
    msg.setTextFormat(Qt.PlainText)
    msg.setWindowTitle("ccbuffet")
    msg.setText(text)
    ok = msg.addButton(accept, QMessageBox.AcceptRole)
    cancel = msg.addButton("取消", QMessageBox.RejectRole)
    msg.setDefaultButton(cancel)
    msg.exec()
    return msg.clickedButton() is ok


class Task(QThread):
    ok = Signal(object)
    fail = Signal(str)
    progress = Signal(int, int, int, str)

    def __init__(self, parent, func):
        super().__init__(parent)
        self.func = func

    def run(self):
        try:
            self.ok.emit(self.func(self.progress.emit))
        except Exception as e:
            self.fail.emit(str(e)[:400] or type(e).__name__)
