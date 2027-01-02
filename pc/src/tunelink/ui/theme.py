"""Colours, type and spacing. docs/design.md has the same values for the phone: change both."""

from __future__ import annotations

import html
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Theme:
    id: str
    name: str
    dark: bool
    background: str  # behind the page
    panel: str  # sidebar and player bar
    surface: str  # cards, fields and menus
    raised: str  # hovered or selected
    line: str
    text: str
    muted: str
    accent: str
    on_accent: str

    def wash(self, picture: str | QColor) -> QColor:
        """The top of a page about something with a picture of this colour. The colour is first
        made dark enough, or on a light theme light enough, to read text on."""
        hue, colourful, light, _ = QColor(picture).getHslF()
        light = min(light, 0.36) if self.dark else max(light, 0.64)
        colour = QColor.fromHslF(max(0.0, hue), colourful, light)
        return mix(self.background, colour, 0.27 if self.dark else 0.24)


THEMES = (
    Theme("midnight", "Midnight", True, "#12141C", "#0B0D13", "#1B1E29", "#262A38", "#2F3446",
          "#F3F4F8", "#A3A9BC", "#8EA2FF", "#0B0D13"),
    Theme("daylight", "Daylight", False, "#FFFFFF", "#F4F5F9", "#F1F2F7", "#E3E6F0", "#D5D9E5",
          "#15171F", "#565C6E", "#3D52D5", "#FFFFFF"),
    Theme("black", "Black", True, "#000000", "#000000", "#131313", "#222222", "#2E2E2E",
          "#FFFFFF", "#A8A8A8", "#EDEDED", "#000000"),
    Theme("ocean", "Ocean", True, "#0B1B26", "#07131C", "#122838", "#1A374B", "#24475F",
          "#EAF5FA", "#9BB6C5", "#4FD1D9", "#06202A"),
    Theme("plum", "Plum", True, "#1D1226", "#150C1D", "#2A1B37", "#382549", "#48325C",
          "#F7F0FB", "#BBA6C9", "#F58BC8", "#2A0E20"),
    Theme("ember", "Ember", True, "#1E1512", "#150E0C", "#2C1F1A", "#3B2A23", "#4C3830",
          "#FBF2EC", "#C6AEA2", "#FF9A62", "#2B1206"),
    Theme("meadow", "Meadow", False, "#FBFAF4", "#F0EFE4", "#F0EFE4", "#E2E1D0", "#D2D0BC",
          "#1E2119", "#565B4C", "#2F6B4F", "#FFFFFF"),
)  # fmt: skip
SYSTEM = "system"  # Midnight or Daylight, whichever Windows is set to
BY_ID = {t.id: t for t in THEMES}

FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "Inter", "Noto Sans"]
PAGE_MARGIN = 32
RADIUS = 8


def mix(a: str | QColor, b: str | QColor, part: float) -> QColor:
    """a with this part of b in it."""
    a, b = QColor(a), QColor(b)
    pairs = zip(a.getRgb()[:3], b.getRgb()[:3], strict=True)
    return QColor(*(round(x + (y - x) * part) for x, y in pairs))


def plain(text: str) -> str:
    """For tooltips. Without this Qt would follow HTML in a title from the web or a phone."""
    return html.escape(text) if "<" in text else text


class Look(QObject):
    """The theme in use. Widgets that paint themselves read it and repaint on changed."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.choice = SYSTEM
        self.theme = THEMES[0]
        self._app: QApplication | None = None

    def start(self, app: QApplication, choice: str | None) -> None:
        if self._app is None:
            self._app = app
            app.setStyle("Fusion")  # the system styles ignore parts of a style sheet
            font = QFont(FAMILIES)
            font.setPixelSize(14)
            app.setFont(font)
            app.styleHints().colorSchemeChanged.connect(self._system_changed)
        self.choose(choice or SYSTEM)

    def choose(self, choice: str) -> None:
        self.choice = choice if choice in BY_ID else SYSTEM
        hints = self._app.styleHints()
        if self.choice == SYSTEM:
            hints.setColorScheme(Qt.ColorScheme.Unknown)
            light = hints.colorScheme() == Qt.ColorScheme.Light
            self._apply(BY_ID["daylight" if light else "midnight"])
        else:
            theme = BY_ID[self.choice]
            # Also gives the window's title bar the right colour on Windows.
            hints.setColorScheme(Qt.ColorScheme.Dark if theme.dark else Qt.ColorScheme.Light)
            self._apply(theme)

    def _system_changed(self, scheme: Qt.ColorScheme) -> None:
        if self.choice == SYSTEM:
            light = scheme == Qt.ColorScheme.Light
            self._apply(BY_ID["daylight" if light else "midnight"])

    def _apply(self, theme: Theme) -> None:
        self.theme = theme
        self._app.setPalette(_palette(theme))
        self._app.setStyleSheet(_style_sheet(theme))
        self.changed.emit()


look = Look()


def _palette(t: Theme) -> QPalette:
    p = QPalette()
    role = QPalette.ColorRole
    for r, colour in (
        (role.Window, t.background), (role.Base, t.background), (role.AlternateBase, t.surface),
        (role.Button, t.surface), (role.WindowText, t.text), (role.Text, t.text),
        (role.ButtonText, t.text), (role.ToolTipBase, t.surface), (role.ToolTipText, t.text),
        (role.PlaceholderText, t.muted), (role.Highlight, t.accent),
        (role.HighlightedText, t.on_accent), (role.Link, t.accent),
    ):  # fmt: skip
        p.setColor(r, QColor(colour))
    for r in (role.WindowText, role.Text, role.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, r, mix(t.background, t.muted, 0.6))
    return p


def _style_sheet(t: Theme) -> str:
    faded = mix(t.background, t.muted, 0.55).name()
    warm = mix(t.accent, t.text, 0.2).name()
    return f"""
QMainWindow, QDialog, QMessageBox {{ background: {t.background}; }}
QToolTip {{ background: {t.raised}; color: {t.text}; border: 1px solid {t.line};
  padding: 4px 6px; }}
QScrollArea, #page {{ background: transparent; border: 0; }}

#sidebar, #playerBar, #queue, #waiting {{ background: {t.panel}; }}
#playerBar, #waiting {{ border-top: 1px solid {t.line}; }}
#queue {{ border-left: 1px solid {t.line}; }}

QLabel {{ background: transparent; }}
QLabel[role="display"] {{ font-size: 34px; font-weight: 700; }}
QLabel[role="heading"] {{ font-size: 26px; font-weight: 700; }}
QLabel[role="section"] {{ font-size: 19px; font-weight: 650; }}
QLabel[role="strong"] {{ font-size: 15px; font-weight: 600; }}
QLabel[role="muted"] {{ color: {t.muted}; }}
QLabel[role="lyric"] {{ font-size: 17px; font-weight: 600; color: {t.muted}; }}
QLabel[role="lyricNow"] {{ font-size: 20px; font-weight: 700; }}
QLabel[role="lyricUnder"] {{ font-size: 14px; color: {t.muted}; }}
QLabel[role="lyricUnderNow"] {{ font-size: 15px; font-weight: 600; color: {t.accent}; }}
QLabel[role="signed"] {{ color: {t.accent}; font-size: 12px; font-weight: 600;
  padding: 1px 0 1px 20px; }}
QLabel[role="small"] {{ color: {t.muted}; font-size: 12px; }}

QPushButton {{ background: {t.surface}; color: {t.text}; border: 1px solid {t.line};
  border-radius: 17px; padding: 7px 16px; font-weight: 600; min-height: 18px; }}
QPushButton:hover {{ background: {t.raised}; }}
QPushButton:focus {{ border: 2px solid {t.accent}; padding: 6px 15px; }}
QPushButton:disabled {{ color: {faded}; }}
QPushButton[role="primary"] {{ background: {t.accent}; color: {t.on_accent};
  border-color: {t.accent}; }}
QPushButton[role="primary"]:hover {{ background: {warm}; }}
QPushButton[role="primary"]:focus {{ border: 2px solid {t.text}; }}
QPushButton[role="primary"]:disabled {{ background: {t.surface}; color: {faded};
  border-color: {t.line}; }}
QPushButton[role="chip"]:checked {{ background: {t.text}; color: {t.background};
  border-color: {t.text}; }}
QPushButton[role="save"] {{ background: transparent; color: {t.accent};
  border: 1px solid {t.accent}; border-radius: 14px; padding: 5px 12px; }}
QPushButton[role="save"]:hover {{ background: {t.surface}; }}
QPushButton[role="save"]:focus {{ border: 2px solid {t.accent}; padding: 4px 11px; }}
QPushButton[role="save"]:disabled {{ color: {t.muted}; border-color: {t.line}; }}
QPushButton[role="link"] {{ background: transparent; border: 1px solid transparent;
  color: {t.muted}; padding: 7px 8px; }}
QPushButton[role="link"]:hover {{ color: {t.text}; }}
QPushButton[role="link"]:focus {{ border: 1px solid {t.accent}; }}

QLineEdit, QPlainTextEdit {{ background: {t.surface}; color: {t.text}; border: 1px solid {t.line};
  border-radius: 8px; padding: 7px 10px; selection-background-color: {t.accent};
  selection-color: {t.on_accent}; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border: 1px solid {t.accent}; }}
QLineEdit#search {{ border-radius: 20px; padding: 0 14px 0 40px; min-height: 38px;
  font-size: 15px; }}
QComboBox {{ background: {t.surface}; color: {t.text}; border: 1px solid {t.line};
  border-radius: 8px; padding: 6px 10px; }}
QComboBox:focus {{ border: 1px solid {t.accent}; }}
QComboBox::drop-down {{ border: 0; width: 30px; }}
QComboBox::down-arrow {{ image: none; }}
QComboBox QAbstractItemView {{ background: {t.surface}; border: 1px solid {t.line};
  selection-background-color: {t.raised}; selection-color: {t.text}; }}

QMenu {{ background: {t.surface}; color: {t.text}; border: 1px solid {t.line}; padding: 6px; }}
QMenu::item {{ padding: 7px 26px 7px 14px; border-radius: 5px; }}
QMenu::item:selected {{ background: {t.raised}; }}
QMenu::item:disabled {{ color: {faded}; }}
QMenu::separator {{ height: 1px; background: {t.line}; margin: 5px 8px; }}

QFrame#card {{ background: {t.surface}; border: 1px solid {t.line}; border-radius: 12px; }}
QFrame#rule {{ background: {t.line}; }}
QFrame#toast {{ background: {t.text}; border-radius: 10px; }}
QFrame#toast QLabel {{ color: {t.background}; }}
QFrame#toast QPushButton {{ background: transparent; border: 1px solid transparent;
  color: {t.background}; text-decoration: underline; padding: 4px 8px; }}
QFrame#toast QPushButton:focus {{ border-color: {t.background}; }}

QListWidget, QTableView, QHeaderView {{ background: transparent; border: 0; outline: 0;
  selection-background-color: transparent; }}
QProgressBar {{ background: {t.raised}; border: 0; border-radius: 3px; max-height: 6px;
  min-height: 6px; }}
QProgressBar::chunk {{ background: {t.accent}; border-radius: 3px; }}

QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; }}
QScrollBar::handle {{ background: {mix(t.background, t.muted, 0.4).name()}; border-radius: 4px;
  margin: 2px; min-height: 36px; min-width: 36px; }}
QScrollBar::handle:hover {{ background: {t.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
  background: transparent; width: 0; height: 0; }}
"""
