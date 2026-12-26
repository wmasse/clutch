"""Look & feel: palette, fonts, stylesheet and a few custom-painted widgets.

Direction: a dark, low-saturation shell so the clips are the brightest thing on screen; one hot
accent; condensed italic type and slanted (parallelogram) shapes for an esports-HUD feel.
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QFontMetrics, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QSizePolicy, QWidget

# ---- colour. Contrast on BG / PANEL / RAISED is in the comments; text needs 4.5, control edges 3.
BG = "#0B0E14"            # page
PANEL = "#121722"         # sidebar, cards
RAISED = "#1A2130"        # controls, the selected row
HOVER = "#232C3F"         # under the mouse
LINE = "#252E40"          # dividers and card edges: decoration only
CONTROL = "#66738C"       # edge of buttons, fields and checkboxes: 4.0 / 3.8 / 3.4
TEXT = "#E9EDF4"
TEXT_2 = "#A9B3C6"        # secondary text, and any quiet text on HOVER
MUTED = "#8691A6"         # captions and placeholders; not on HOVER
DISABLED = "#7C879C"      # disabled text, on BG or PANEL
ACCENT = "#FF9A1F"        # hot orange: the main action, the current page, selection
ACCENT_HOVER = "#FFB04D"
ACCENT_DOWN = "#E8860F"
ACCENT_2 = "#33C6FF"      # cool cyan: keyboard focus, playback position, information
DANGER = "#FF6472"
GOOD = "#3DDC97"
WARN = "#FFCF5C"          # needs attention, but isn't broken
SCRIM = (11, 14, 20, 204)  # behind words on a picture: QColor(*SCRIM)
# Words on ACCENT, DANGER, GOOD, ACCENT_2 and WARN are always BG.

# ---- space, size, radius (pixels)
S1, S2, S3, S4, S5, S6, S7, S8 = 4, 8, 12, 16, 24, 32, 40, 48
MARGIN, MARGIN_COMPACT = S5, S4       # around a page
H_CONTROL, H_SMALL, H_MAIN, H_ROW = 36, 28, 48, 44
R_CONTROL, R_THUMB, R_CARD = 6, 8, 10
SLANT, SLANT_CHIP = 14, 7


def pick_font(*families: str) -> str:
    have = set(QFontDatabase.families())
    for f in families:
        if f in have:
            return f
    return QApplication.font().family()


class Fonts:
    """Bahnschrift ships with Windows 10 and 11; its semi-condensed cut reads like a game HUD.
    Text that isn't a title, a figure, a clip name or a main button is plain Segoe UI."""
    display = "Segoe UI"
    body = "Segoe UI"
    _cut: QFont | None = None  # the display face, any size

    ROLES = {  # name: (display face?, pixels, weight)
        "hero_num": (True, 40, QFont.Bold), "stat": (True, 32, QFont.Bold), "title": (True, 28, QFont.Bold),
        "play": (True, 18, QFont.Bold), "button": (True, 18, QFont.Bold), "nav": (True, 16, QFont.Bold),
        "chip": (True, 13, QFont.Bold), "section": (False, 15, QFont.DemiBold), "body": (False, 13, QFont.Normal),
        "strong": (False, 13, QFont.DemiBold), "caption": (False, 12, QFont.Normal),
    }

    @classmethod
    def init(cls) -> None:
        cls.body = pick_font("Segoe UI Variable Text", "Segoe UI")
        cls._cut = None
        for family, style in (("Bahnschrift", "Bold SemiCondensed"), ("Bahnschrift", "SemiBold SemiCondensed"),
                              ("Bahnschrift SemiBold SemiConden", ""), ("Bahnschrift", "Bold"), ("Bahnschrift", "")):
            if family not in QFontDatabase.families() or (style and style not in QFontDatabase.styles(family)):
                continue
            f = QFontDatabase.font(family, style, 10) if style else QFont(family)
            if QFontInfo(f).family() == family:  # Windows really has it, not a stand-in
                cls._cut, cls.display = f, family
                return
        cls.display = pick_font("Segoe UI Semibold", "Segoe UI")

    @classmethod
    def _make(cls, px: int, italic: bool, weight) -> QFont:
        f = QFont(cls._cut) if cls._cut else QFont(cls.display)
        f.setPixelSize(px)
        f.setItalic(italic)
        if not cls._cut or weight != QFont.Bold:
            f.setWeight(weight)
        return f

    @classmethod
    def role(cls, name: str) -> QFont:
        """The font for a job: hero_num, stat, title, play (clip names), button, nav, chip, section, body, strong,
        caption. Nothing in the app is smaller than caption."""
        display, px, weight = cls.ROLES[name]
        if display:
            return cls._make(px, True, weight)
        f = QFont(cls.body)
        f.setPixelSize(px)
        f.setWeight(weight)
        return f

    @classmethod
    def disp(cls, size: int, italic: bool = True, weight=QFont.Bold) -> QFont:
        """Display face at a size in points (older code; new code asks for a role)."""
        return cls._make(round(size * 4 / 3), italic, weight)


def stylesheet() -> str:
    return f"""
    * {{ font-family: "{Fonts.body}"; color: {TEXT}; outline: none; }}
    QMainWindow, #root {{ background: {BG}; }}
    QToolTip {{ background: {RAISED}; border: 1px solid {LINE}; padding: 6px; }}
    #sidebar {{ background: {PANEL}; border-right: 1px solid {LINE}; }}
    #page {{ background: {BG}; }}
    #card {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 10px; }}
    #muted {{ color: {MUTED}; }}
    #h1 {{ font-family: "{Fonts.display}"; font-size: 30px; font-weight: 700; font-style: italic; }}
    #h2 {{ font-family: "{Fonts.display}"; font-size: 18px; font-weight: 700; font-style: italic; color: {MUTED}; letter-spacing: 1px; }}
    #kbd {{ background: {RAISED}; border: 1px solid {LINE}; border-bottom: 2px solid {LINE};
            border-radius: 4px; padding: 1px 6px; color: {MUTED}; font-size: 11px; }}

    QPushButton#nav {{ text-align: left; padding: 11px 18px; border: none; border-left: 3px solid transparent;
        font-family: "{Fonts.display}"; font-size: 16px; font-style: italic; font-weight: 700; color: {MUTED}; }}
    QPushButton#nav:hover {{ color: {TEXT}; background: {RAISED}; }}
    QPushButton#nav:checked {{ color: {TEXT}; border-left: 3px solid {ACCENT};
        background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(255,154,31,40), stop:1 transparent); }}

    QPushButton#ghost {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 6px; padding: 7px 14px; }}
    QPushButton#ghost:hover {{ border-color: {ACCENT}; }}
    QPushButton#mini {{ background: transparent; border: none; color: {MUTED}; font-size: 11px; padding: 2px 8px; }}
    QPushButton#mini:hover {{ color: {ACCENT}; }}

    QPushButton#primary {{ background: {ACCENT}; color: {BG}; border: none; border-radius: 6px; padding: 8px 22px;
        font-family: "{Fonts.display}"; font-size: 15px; font-style: italic; font-weight: 700; }}
    QPushButton#primary:hover {{ background: #FFB04D; }}
    QPushButton#primary:disabled {{ background: {LINE}; color: {MUTED}; }}
    QDialog {{ background: {BG}; }}
    QRadioButton {{ spacing: 10px; padding: 4px 6px; border-radius: 6px; }}
    QRadioButton:hover {{ background: {PANEL}; }}
    QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 8px; border: 1px solid {LINE}; background: {RAISED}; }}
    QRadioButton::indicator:checked {{ background: {ACCENT}; border: 3px solid {RAISED}; }}
    QProgressBar {{ background: {RAISED}; border: none; border-radius: 4px; }}
    QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}

    QListWidget {{ background: transparent; border: none; outline: none; }}
    QListWidget::item {{ border-radius: 10px; margin: 3px 2px; }}
    QListWidget::item:selected {{ background: {RAISED}; border: 1px solid {ACCENT}; }}
    QListWidget::item:hover:!selected {{ background: {PANEL}; }}

    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {RAISED}; border: 1px solid {LINE};
        border-radius: 6px; padding: 6px 8px; selection-background-color: {ACCENT}; }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border-color: {ACCENT}; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
        width: 0; border: none; }}
    QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid {LINE}; selection-background-color: {ACCENT}; selection-color: {BG}; }}
    QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {LINE}; background: {RAISED}; }}
    QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

    QSlider::groove:horizontal {{ height: 4px; background: {LINE}; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: {TEXT}; }}

    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 4px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: {MUTED}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    QGroupBox {{ border: 1px solid {LINE}; border-radius: 10px; margin-top: 14px; padding: 14px 12px 10px 12px; background: {PANEL}; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {ACCENT};
        font-family: "{Fonts.display}"; font-size: 15px; font-style: italic; font-weight: 700; }}
    QMenu {{ background: {RAISED}; border: 1px solid {LINE}; padding: 4px; }}
    QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
    QMenu::item:selected {{ background: {ACCENT}; color: {BG}; }}
    """


def slant_path(r: QRectF, skew: float) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(r.left() + skew, r.top())
    p.lineTo(r.right(), r.top())
    p.lineTo(r.right() - skew, r.bottom())
    p.lineTo(r.left(), r.bottom())
    p.closeSubpath()
    return p


class SlantButton(QPushButton):
    """Parallelogram button. filled=True for the primary action, outline otherwise."""

    def __init__(self, text: str, color: str = ACCENT, filled: bool = True, hint: str = "", parent=None):
        super().__init__(text, parent)
        self.color = QColor(color)
        self.filled = filled
        self.hint = hint
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(48)
        self.setAttribute(Qt.WA_Hover)
        sp = self.sizePolicy()  # may shrink to minimumSizeHint (text still fits), not just to sizeHint
        sp.setHorizontalPolicy(QSizePolicy.Preferred)
        self.setSizePolicy(sp)

    def _text_w(self) -> int:
        """Width of what paintEvent actually draws (display font, upper case, plus the hint line)."""
        w = QFontMetrics(Fonts.disp(15)).horizontalAdvance(self.text().upper())
        if self.hint:
            w = max(w, QFontMetrics(QFont(Fonts.body, 8)).horizontalAdvance(self.hint))
        return w

    def sizeHint(self) -> QSize:
        return QSize(self._text_w() + 90, 50)

    def minimumSizeHint(self) -> QSize:
        return QSize(self._text_w() + 48, 48)  # 14px slant each side + breathing room: text never clips

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        path = slant_path(r, 14)
        c = QColor(self.color) if self.isEnabled() else QColor(LINE)
        hover, down = self.underMouse(), self.isDown()
        if self.filled:
            fill = c.darker(115) if down else (c.lighter(112) if hover else c)
            g = QLinearGradient(r.topLeft(), r.bottomLeft())
            g.setColorAt(0, fill.lighter(108))
            g.setColorAt(1, fill.darker(108))
            p.fillPath(path, g)
            fg = QColor(BG)
        else:
            if hover:
                tint = QColor(c)
                tint.setAlpha(40)
                p.fillPath(path, tint)
            p.setPen(QPen(c, 2))
            p.drawPath(path)
            fg = c
        p.setPen(fg)
        p.setFont(Fonts.disp(15))
        txt_rect = self.rect().adjusted(0, 0, 0, -10 if self.hint else 0)
        p.drawText(txt_rect, Qt.AlignCenter, self.text().upper())
        if self.hint:
            f = QFont(Fonts.body, 8)
            p.setFont(f)
            fg.setAlpha(170)
            p.setPen(fg)
            p.drawText(self.rect().adjusted(0, 22, 0, 0), Qt.AlignCenter, self.hint)


class StatusDot(QWidget):
    """Pulsing status light."""

    COLORS = {"watching": GOOD, "waiting": ACCENT_2, "paused": MUTED, "error": DANGER, "combo": ACCENT}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self.state = "waiting"
        self._phase = 0.0
        self._timer = QTimer(self, interval=50, timeout=self._tick)
        self._timer.start()

    def set_state(self, s: str) -> None:
        self.state = s
        self.update()

    def set_animating(self, on: bool) -> None:
        # stop the animation while playing so the UI thread does no work at all
        (self._timer.start if on else self._timer.stop)()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.06) % 1.0
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QColor(self.COLORS.get(self.state, MUTED))
        if self.state in ("watching", "combo"):
            halo = QColor(c)
            halo.setAlphaF(0.45 * (1 - self._phase))
            rad = 4 + 5 * self._phase
            p.setBrush(halo)
            p.setPen(Qt.NoPen)
            p.drawEllipse(QRectF(9 - rad, 9 - rad, rad * 2, rad * 2))
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(5, 5, 8, 8))


class HeroChip(QLabel):
    """Small slanted role-coloured hero tag."""

    def __init__(self, hero: str = "", color: str = MUTED, parent=None):
        super().__init__(parent)
        self.set(hero, color)

    def set(self, hero: str, color: str) -> None:
        self.hero, self.color = hero, QColor(color)
        self.setText(hero)
        fm = self.fontMetrics()
        self.setFixedSize(fm.horizontalAdvance(hero.upper()) + 34, 24)
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        bg = QColor(self.color)
        bg.setAlpha(45)
        path = slant_path(r, 7)
        p.fillPath(path, bg)
        p.setPen(QPen(self.color, 1.2))
        p.drawPath(path)
        p.setFont(Fonts.disp(11))
        p.setPen(self.color.lighter(120))
        p.drawText(self.rect(), Qt.AlignCenter, self.hero.upper())


class Toast(QWidget):
    """Click-through notification that slides in bottom-right (visible over borderless-windowed games)."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(380, 92)
        self.title, self.sub, self.color = "", "", QColor(ACCENT)
        self._hide = QTimer(self, singleShot=True, timeout=self._out)
        self._anim = QPropertyAnimation(self, b"pos", self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._leaving = False
        self._anim.finished.connect(self._done)

    def _anchor(self) -> tuple[QPoint, QPoint]:
        # just above the ability bar: it must not cover your ammo or the icons the hero scan reads
        g = QApplication.primaryScreen().geometry()
        end = QPoint(g.right() - self.width() - 24, g.top() + int(g.height() * 0.83) - self.height())
        return QPoint(g.right() + 10, end.y()), end

    def pop(self, title: str, sub: str, color: str = ACCENT, ms: int = 3200) -> None:
        self.title, self.sub, self.color = title, sub, QColor(color)
        # grow taller for longer messages (e.g. OBS instructions) instead of cutting them off
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(QFont(Fonts.body, 10))
        text_h = fm.boundingRect(QRect(0, 0, 300, 400), Qt.TextWordWrap, sub).height()
        self.setFixedSize(380, max(92, 58 + text_h + 14))
        start, end = self._anchor()
        self._anim.stop()
        self._leaving = False  # a pending slide-out must not hide this new toast
        self.move(start)
        self.show()
        self._anim.setStartValue(start)
        self._anim.setEndValue(end)
        self._anim.start()
        self._hide.start(ms)
        self.update()

    def _out(self) -> None:
        start, end = self._anchor()
        self._anim.stop()
        self._anim.setStartValue(self.pos())
        self._anim.setEndValue(start)
        self._leaving = True
        self._anim.start()

    def _done(self) -> None:
        if self._leaving:
            self._leaving = False
            self.hide()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        body = slant_path(r, 18)
        g = QLinearGradient(r.topLeft(), r.topRight())
        g.setColorAt(0, QColor(18, 23, 34, 245))
        g.setColorAt(1, QColor(11, 14, 20, 235))
        p.fillPath(body, g)
        p.setPen(QPen(QColor(LINE), 1))
        p.drawPath(body)
        bar = slant_path(QRectF(r.left() + 10, r.top(), 26, r.height()), 18)
        p.fillPath(bar, self.color)
        p.setPen(QColor(TEXT))
        p.setFont(Fonts.disp(22))
        p.drawText(QRect(52, 12, 310, 36), Qt.AlignLeft | Qt.AlignVCenter, self.title.upper())
        p.setFont(QFont(Fonts.body, 10))
        p.setPen(QColor(MUTED))
        p.drawText(QRect(54, 50, 300, self.height() - 58), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self.sub)


def paint_icon(size: int = 256) -> QPixmap:
    """The CLUTCH mark: dark rounded tile, slanted orange blade, crosshair cut out of it."""
    s = size / 64.0
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(s, s)
    tile = QPainterPath()
    tile.addRoundedRect(QRectF(1, 1, 62, 62), 14, 14)
    g = QLinearGradient(0, 0, 0, 64)
    g.setColorAt(0, QColor("#1B2232"))
    g.setColorAt(1, QColor(BG))
    p.fillPath(tile, g)
    blade = slant_path(QRectF(8, 14, 48, 36), 12)
    bg = QLinearGradient(0, 14, 0, 50)
    bg.setColorAt(0, QColor("#FFB347"))
    bg.setColorAt(1, QColor("#FF7A00"))
    p.fillPath(blade, bg)
    p.setPen(QPen(QColor(BG), 4.2, Qt.SolidLine, Qt.RoundCap))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QRectF(23, 23, 18, 18))
    for a, b in (((32, 16), (32, 23)), ((32, 41), (32, 48)), ((16, 32), (23, 32)), ((41, 32), (48, 32))):
        p.drawLine(*a, *b)
    p.end()
    return pm


def app_icon() -> QIcon:
    from .settings import RES_DIR
    ico = RES_DIR / "assets" / "clutch.ico"
    if ico.exists():
        return QIcon(str(ico))
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(paint_icon(sz))
    return icon
