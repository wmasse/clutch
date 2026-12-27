"""Look & feel: palette, fonts, stylesheet and a few custom-painted widgets.

Direction: a dark, low-saturation shell so the clips are the brightest thing on screen, and one hot accent.
Condensed italic type and slanted shapes give the esports-HUD feel, and are kept for the logo, titles, clip names,
hero tags and one main action per screen. Everything else is calm and upright. Nothing moves by itself.
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QFontMetrics, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QPushButton, QSizePolicy, QWidget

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
EDGE = "#3A455C"          # around menus, and the lines in them
PICKED = "#313C54"        # the row you're on in a menu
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
    _axes = False              # or it's made with the font's own weight and width

    ROLES = {  # name: (display face?, pixels, weight)
        "hero_num": (True, 40, QFont.Bold), "stat": (True, 32, QFont.Bold), "title": (True, 28, QFont.Bold),
        "play": (True, 18, QFont.Bold), "button": (True, 18, QFont.Bold), "nav": (True, 16, QFont.Bold),
        "chip": (True, 13, QFont.Bold), "section": (False, 15, QFont.DemiBold), "body": (False, 13, QFont.Normal),
        "strong": (False, 13, QFont.DemiBold), "caption": (False, 12, QFont.Normal),
    }

    @classmethod
    def init(cls) -> None:
        cls.body = pick_font("Segoe UI Variable Text", "Segoe UI")
        cls._cut, cls._axes = None, False
        # Slanting a named cut makes Windows fall back to the thin, wide one. Setting the font's own axes doesn't.
        f = cls._axis_font(QFont.Bold)
        if QFontInfo(f).family() == "Bahnschrift" and QFontInfo(f).weight() >= QFont.DemiBold:
            cls._axes, cls.display = True, "Bahnschrift"
            return
        for family, style in (("Bahnschrift", "Bold SemiCondensed"), ("Bahnschrift", "SemiBold SemiCondensed"),
                              ("Bahnschrift SemiBold SemiConden", ""), ("Bahnschrift", "Bold"), ("Bahnschrift", "")):
            if family not in QFontDatabase.families() or (style and style not in QFontDatabase.styles(family)):
                continue
            f = QFontDatabase.font(family, style, 10) if style else QFont(family)
            if QFontInfo(f).family() == family:  # Windows really has it, not a stand-in
                cls._cut, cls.display = f, family
                return
        cls.display = pick_font("Segoe UI Semibold", "Segoe UI")

    @staticmethod
    def _axis_font(weight, italic: bool = True) -> QFont:
        f = QFont("Bahnschrift")
        f.setItalic(italic)
        f.setVariableAxis(QFont.Tag("wght"), min(int(weight), 700))
        f.setVariableAxis(QFont.Tag("wdth"), 87.5)
        return f

    @classmethod
    def _make(cls, px: int, italic: bool, weight) -> QFont:
        if cls._axes:
            f = cls._axis_font(weight, italic)
            f.setPixelSize(px)
            return f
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


def use_dark(app: QApplication) -> None:
    """Tell Windows the app is dark, so message boxes and dialogs get a dark title bar too. Qt only believes it when the
    app's own colours are dark as well; the stylesheet doesn't count."""
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    p = app.palette()
    p.setColor(QPalette.Window, QColor(BG))
    p.setColor(QPalette.WindowText, QColor(TEXT))
    app.setPalette(p)


def stylesheet() -> str:
    """The whole app's look. Fonts come from setFont: a font-family on * would override it everywhere."""
    from .icons import qss_images
    img = qss_images()
    _watch_focus()
    tick, down, up, spin, check, more = (f'image: url("{img[k]}");' if k in img else "" 
                                         for k in ("tick", "down", "up", "spin", "check", "more"))
    step = 22 if img else 0  # no arrows to draw: no room for them either
    button, ring = "padding: 8px 14px;", f"border: 2px solid {ACCENT_2};"
    return f"""
    * {{ color: {TEXT}; outline: none; }}
    QMainWindow, QDialog, #root, #page {{ background: {BG}; }}
    QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {CONTROL}; padding: 6px;
        font-family: "{Fonts.body}"; font-size: 12px; }}
    #sidebar {{ background: {PANEL}; border-right: 1px solid {LINE}; }}
    #card {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: {R_CARD}px; }}
    #muted {{ color: {MUTED}; }}
    #sub {{ color: {TEXT_2}; }}
    #h1 {{ font-family: "{Fonts.display}"; font-size: 28px; font-weight: 700; font-style: italic; }}
    #h2 {{ font-family: "{Fonts.body}"; font-size: 15px; font-weight: 600; color: {TEXT_2}; }}
    #kbd {{ background: {RAISED}; border: 1px solid {CONTROL}; border-bottom-width: 2px; border-radius: 4px;
        padding: 1px 6px; color: {TEXT_2}; font-size: 12px; }}

    QPushButton {{ background: {RAISED}; color: {TEXT}; border: 1px solid {CONTROL}; border-radius: {R_CONTROL}px;
        {button} }}
    QPushButton:hover {{ background: {HOVER}; border-color: {MUTED}; }}
    QPushButton:pressed {{ background: {LINE}; }}
    QPushButton:checked {{ border-color: {ACCENT}; color: {ACCENT}; }}
    QPushButton:disabled {{ background: {PANEL}; color: {DISABLED}; border-color: {LINE}; }}

    QPushButton#primary, QPushButton[variant="primary"], QMessageBox QPushButton:default,
    QInputDialog QPushButton:default {{ background: {ACCENT}; color: {BG}; border-color: {ACCENT}; font-weight: 600; }}
    QPushButton#primary:hover, QPushButton[variant="primary"]:hover, QMessageBox QPushButton:default:hover,
    QInputDialog QPushButton:default:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
    QPushButton#primary:pressed, QPushButton[variant="primary"]:pressed {{ background: {ACCENT_DOWN}; }}
    QPushButton#primary:disabled, QPushButton[variant="primary"]:disabled {{ background: {PANEL}; color: {DISABLED};
        border-color: {LINE}; }}
    QPushButton[variant="danger"] {{ background: transparent; color: {DANGER}; border-color: {DANGER}; }}
    QPushButton[variant="danger"]:hover {{ background: rgba(255,100,114,36); }}
    QPushButton[variant="danger"]:disabled {{ color: {DISABLED}; border-color: {LINE}; }}
    QPushButton#mini, QPushButton[variant="quiet"] {{ background: transparent; border-color: transparent;
        color: {TEXT_2}; }}
    QPushButton#mini {{ font-size: 12px; padding: 2px 8px; }}
    QPushButton#mini:hover, QPushButton[variant="quiet"]:hover {{ background: {HOVER}; color: {TEXT}; }}
    QPushButton[variant="quiet"]:disabled {{ color: {DISABLED}; }}
    QPushButton[square="true"] {{ padding: 0; }}

    QPushButton[seg="first"] {{ border-top-right-radius: 0; border-bottom-right-radius: 0; border-right: none; }}
    QPushButton[seg="mid"] {{ border-radius: 0; border-right: none; }}
    QPushButton[seg="last"] {{ border-top-left-radius: 0; border-bottom-left-radius: 0; }}
    QPushButton[seg]:checked {{ background: {ACCENT}; color: {BG}; border-color: {ACCENT}; font-weight: 600; }}

    QPushButton[ring="true"]:focus, QPushButton#primary[ring="true"]:focus, #confirm QPushButton:focus,
    QMessageBox QPushButton:focus, QInputDialog QPushButton:focus, QMessageBox QPushButton:default:focus,
    QInputDialog QPushButton:default:focus {{ {ring} padding: 7px 13px; }}
    QPushButton#mini[ring="true"]:focus {{ {ring} padding: 1px 7px; }}
    QPushButton[square="true"][ring="true"]:focus {{ padding: 0; }}

    QPushButton#nav {{ text-align: left; padding: 11px 18px; border: none; border-left: 3px solid transparent;
        border-radius: 0; background: transparent; font-family: "{Fonts.display}"; font-size: 16px;
        font-style: italic; font-weight: 700; color: {TEXT_2}; }}
    QPushButton#nav:hover {{ color: {TEXT}; background: {HOVER}; }}
    QPushButton#nav:checked {{ color: {TEXT}; background: {RAISED}; border-left-color: {ACCENT}; }}
    QPushButton#nav[ring="true"]:focus {{ color: {ACCENT_2}; }}

    QRadioButton, QCheckBox {{ spacing: 10px; padding: 3px 3px 3px 0; border: 1px solid transparent; border-radius: 4px; }}
    QRadioButton[ring="true"]:focus, QCheckBox[ring="true"]:focus {{ border-color: {ACCENT_2}; }}
    QRadioButton:disabled, QCheckBox:disabled {{ color: {DISABLED}; }}
    QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {CONTROL};
        background: {RAISED}; }}
    QCheckBox::indicator {{ border-radius: 4px; }}
    QRadioButton::indicator {{ border-radius: 9px; }}
    QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ background: {HOVER}; border-color: {MUTED}; }}
    QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; {tick} }}
    QRadioButton::indicator:checked {{ border-color: {ACCENT}; background: qradialgradient(cx:0.5, cy:0.5,
        radius:0.5, fx:0.5, fy:0.5, stop:0 {ACCENT}, stop:0.5 {ACCENT}, stop:0.6 {RAISED}, stop:1 {RAISED}); }}
    QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{ background: {PANEL}; border-color: {LINE}; }}
    QCheckBox::indicator:checked:disabled {{ background: {DISABLED}; }}

    QLineEdit, QComboBox, QAbstractSpinBox, QPlainTextEdit, QTextEdit {{ background: {RAISED};
        border: 1px solid {CONTROL}; border-radius: {R_CONTROL}px; padding: 8px 10px;
        selection-background-color: {ACCENT}; selection-color: {BG}; placeholder-text-color: {MUTED}; }}
    QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover {{ border-color: {MUTED}; }}
    QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{ {ring}
        padding: 7px 9px; }}
    QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{ background: {PANEL}; color: {DISABLED};
        border-color: {LINE}; }}
    QLineEdit[bad="true"] {{ border-color: {DANGER}; }}
    QAbstractSpinBox QLineEdit, QAbstractSpinBox QLineEdit:focus {{ background: transparent; border: none;
        padding: 0; }}
    QComboBox::drop-down {{ border: none; width: 26px; }}
    QComboBox::down-arrow {{ {down} width: 10px; height: 10px; }}
    QComboBox {{ combobox-popup: 0; }}
    QComboBoxPrivateContainer {{ background: transparent; border: none; }}
    QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid {EDGE}; border-radius: {R_THUMB}px;
        padding: 4px; outline: none; }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ subcontrol-origin: border; width: {step}px;
        border: none; background: transparent; margin: 2px 2px 2px 0; }}
    QAbstractSpinBox::up-button {{ subcontrol-position: top right; }}
    QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; }}
    QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {HOVER}; }}
    QAbstractSpinBox::up-arrow {{ {up} width: 8px; height: 8px; }}
    QAbstractSpinBox::down-arrow {{ {spin} width: 8px; height: 8px; }}

    QSlider::groove:horizontal {{ height: 4px; background: {LINE}; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {ACCENT_2}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px;
        background: {TEXT}; }}
    QSlider::handle:horizontal:focus {{ background: {ACCENT_2}; }}
    QProgressBar {{ background: {RAISED}; border: none; border-radius: 4px; text-align: center; }}
    QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}

    QListView {{ background: transparent; border: none; }}
    QListWidget::item {{ border: 1px solid transparent; border-radius: {R_CARD}px; margin: 3px 2px; }}
    QListWidget::item:selected {{ background: {RAISED}; border-color: {ACCENT}; }}
    QListWidget::item:hover:!selected {{ background: {HOVER}; }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
    QScrollBar::handle {{ background: {CONTROL}; border-radius: 3px; }}
    QScrollBar::handle:vertical {{ min-height: 30px; }}
    QScrollBar::handle:horizontal {{ min-width: 30px; }}
    QScrollBar::handle:hover {{ background: {MUTED}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

    QGroupBox {{ border: 1px solid {LINE}; border-radius: {R_CARD}px; margin-top: 14px;
        padding: 14px 12px 10px 12px; background: {PANEL}; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 6px; color: {TEXT}; }}
    QMenu {{ background: {RAISED}; border: 1px solid {EDGE}; padding: 4px; font-family: "{Fonts.body}";
        font-size: 13px; }}
    Menu {{ border-radius: {R_THUMB}px; }}
    QMenu::item {{ padding: 7px 26px 7px 12px; border-radius: 5px; }}
    QMenu::item:selected {{ background: {PICKED}; }}
    QMenu::icon {{ padding-left: 10px; }}
    QMenu::indicator {{ width: 12px; height: 12px; margin-left: 10px; }}
    QMenu::indicator:checked {{ {check} }}
    QMenu::right-arrow {{ {more} width: 10px; height: 10px; margin-right: 8px; }}
    QMenu::item:disabled {{ color: {DISABLED}; }}
    QMenu::separator {{ height: 1px; background: {EDGE}; margin: 4px 8px; }}
    QMessageBox QLabel#qt_msgbox_label {{ min-width: 320px; }}
    QInputDialog QLineEdit, QInputDialog QComboBox {{ min-width: 380px; }}
    """


# ---- the focus ring appears for people using the keyboard. Qt also moves focus when a page changes or a button is
# clicked, and a ring jumping around after the mouse looks like a fault. Text fields always show theirs.
_KEYS = (0x09, 0x0D, 0x20, 0x25, 0x26, 0x27, 0x28)  # Tab, Enter, Space, arrows
_watching = None  # the QApplication being listened to


def keyboard_moved_focus() -> bool:
    try:
        import ctypes
        return any(ctypes.windll.user32.GetKeyState(k) & 0x8000 for k in _KEYS)
    except (AttributeError, OSError):
        return True


def _focus_changed(_old, new) -> None:
    if not isinstance(new, QAbstractButton):
        return
    ring = keyboard_moved_focus()
    if bool(new.property("ring")) != ring:
        new.setProperty("ring", ring)
        new.style().unpolish(new)
        new.style().polish(new)
        new.update()


def _watch_focus() -> None:
    global _watching
    app = QApplication.instance()
    if app is not None and app is not _watching:
        app.focusChanged.connect(_focus_changed)
        _watching = app


def shows_focus(w: QWidget) -> bool:
    """Should a button that paints itself draw the ring now?"""
    return w.hasFocus() and bool(w.property("ring"))


def focus_ring(p: QPainter, shape: QRectF | QPainterPath) -> None:
    """The keyboard-focus outline, for widgets that paint themselves."""
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(ACCENT_2), 2))
    if isinstance(shape, QPainterPath):
        p.drawPath(shape)
    else:
        p.drawRoundedRect(shape, R_CONTROL, R_CONTROL)


def slant_path(r: QRectF, skew: float) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(r.left() + skew, r.top())
    p.lineTo(r.right(), r.top())
    p.lineTo(r.right() - skew, r.bottom())
    p.lineTo(r.left(), r.bottom())
    p.closeSubpath()
    return p


class SlantButton(QPushButton):
    """The slanted button: filled=True is a screen's one main action, outline otherwise."""

    def __init__(self, text: str, color: str = ACCENT, filled: bool = True, hint: str = "", parent=None):
        super().__init__(text, parent)
        self.color = QColor(color)
        self.filled = filled
        self.hint = hint
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)  # a click leaves the keyboard with the page's shortcuts
        self.setMinimumHeight(H_MAIN)
        self.setAttribute(Qt.WA_Hover)
        sp = self.sizePolicy()  # may shrink to minimumSizeHint (text still fits), not just to sizeHint
        sp.setHorizontalPolicy(QSizePolicy.Preferred)
        self.setSizePolicy(sp)

    def _text_w(self) -> int:
        """Width of what paintEvent actually draws (display font, upper case, plus the hint line)."""
        w = QFontMetrics(Fonts.role("button")).horizontalAdvance(self.text().upper())
        if self.hint:
            w = max(w, QFontMetrics(Fonts.role("caption")).horizontalAdvance(self.hint))
        return w

    def sizeHint(self) -> QSize:
        return QSize(self._text_w() + 72, H_MAIN)

    def minimumSizeHint(self) -> QSize:
        return QSize(self._text_w() + 48, H_MAIN)  # 14px slant each side + breathing room: text never clips

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        path = slant_path(r, SLANT)
        c, hover, down = self.color, self.underMouse(), self.isDown()
        if not self.isEnabled():
            p.fillPath(path, QColor(PANEL))
            p.setPen(QPen(QColor(LINE), 1.5))
            p.drawPath(path)
            fg = QColor(DISABLED)
        elif self.filled:
            p.fillPath(path, c.darker(112) if down else c.lighter(112) if hover else c)
            fg = QColor(BG)
        else:
            if hover or down:
                tint = QColor(c)
                tint.setAlpha(60 if down else 36)
                p.fillPath(path, tint)
            p.setPen(QPen(c, 1.5))
            p.drawPath(path)
            fg = c
        if shows_focus(self):
            if self.filled:  # cyan on orange is hard to see: a dark gap goes between them
                p.setPen(QPen(QColor(BG), 6))
                p.drawPath(path)
            focus_ring(p, path)
        p.setPen(fg)
        p.setFont(Fonts.role("button"))
        h = p.fontMetrics().height()
        small = QFontMetrics(Fonts.role("caption")).height() if self.hint else 0
        top = (self.height() - h - small) // 2
        p.drawText(QRect(0, top, self.width(), h), Qt.AlignCenter, self.text().upper())
        if self.hint:
            p.setFont(Fonts.role("caption"))
            p.drawText(QRect(0, top + h, self.width(), small), Qt.AlignCenter, self.hint)


class StatusDot(QWidget):
    """Status light. Still: it is on screen (or in the tray) for hours beside a game."""

    COLORS = {"watching": GOOD, "waiting": ACCENT_2, "paused": MUTED, "error": DANGER, "combo": ACCENT}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self.state = "waiting"

    def set_state(self, s: str) -> None:
        if s != self.state:
            self.state = s
            self.update()

    def set_animating(self, on: bool) -> None:
        """Nothing moves any more; kept for the main window, which still calls it."""

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QColor(self.COLORS.get(self.state, MUTED))
        if self.state in ("watching", "combo"):
            p.setPen(QPen(c, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QRectF(1.5, 1.5, 15, 15))
        p.setBrush(c)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(5, 5, 8, 8))


def chip_size(hero: str) -> QSize:
    return QSize(QFontMetrics(Fonts.role("chip")).horizontalAdvance(hero.upper()) + 32, 24)


def paint_chip(p: QPainter, r: QRectF, hero: str, color: str | QColor) -> None:
    """A hero's name on a slanted tag with a bar in the role's colour. Make r chip_size(hero), or narrower: a long
    name then ends in …"""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    body = slant_path(r, SLANT_CHIP)
    p.fillPath(body, QColor(RAISED))
    p.setPen(QPen(QColor(LINE), 1))
    p.drawPath(body)
    bar = QPainterPath()
    bar.moveTo(r.left() + SLANT_CHIP, r.top())
    bar.lineTo(r.left() + SLANT_CHIP + 4, r.top())
    bar.lineTo(r.left() + 4, r.bottom())
    bar.lineTo(r.left(), r.bottom())
    bar.closeSubpath()
    p.fillPath(bar, QColor(color))
    p.setFont(Fonts.role("chip"))
    p.setPen(QColor(TEXT))
    room = r.adjusted(16, 0, -10, 0)
    p.drawText(room, Qt.AlignLeft | Qt.AlignVCenter,
               p.fontMetrics().elidedText(hero.upper(), Qt.ElideRight, int(room.width()) + 2))
    p.restore()


class HeroChip(QLabel):
    """Small slanted hero tag with its role's colour."""

    def __init__(self, hero: str = "", color: str = MUTED, parent=None):
        super().__init__(parent)
        self.set(hero, color)

    def set(self, hero: str, color: str) -> None:
        self.hero, self.color = hero, QColor(color)
        self.setText(hero)
        self.setFixedSize(chip_size(hero))
        self.update()

    def paintEvent(self, _e) -> None:
        if self.hero:
            paint_chip(QPainter(self), QRectF(self.rect()).adjusted(1, 1, -1, -1), self.hero, self.color)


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
        fm = QFontMetrics(Fonts.role("body"))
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
        p.setFont(Fonts.disp(15))
        p.drawText(QRect(52, 14, 300, 32), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.title.upper(), Qt.ElideRight, 300))
        p.setFont(Fonts.role("body"))
        p.setPen(QColor(TEXT_2))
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
