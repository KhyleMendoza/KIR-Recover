"""Colours, icons and the stylesheet, for both light and dark Windows themes."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer

from ..core.model import Health


@dataclass(frozen=True)
class Palette:
    window: str
    surface: str
    raised: str
    line: str
    text: str
    muted: str
    accent: str
    accent_hover: str
    on_accent: str
    wash: str        # Selected rows
    hover: str
    good: str
    partial: str
    lost: str
    warn_bg: str
    folder: str


LIGHT = Palette("#EEF2F3", "#FFFFFF", "#F7F9F9", "#D8E0E2", "#13262B", "#566A70", "#0B6E78",
                "#095A63", "#FFFFFF", "#DCEEF0", "#F0F5F6", "#1B7F4B", "#A15C00", "#B3372F",
                "#FFF4DF", "#E0A63A")
DARK = Palette("#10191C", "#172327", "#1D2B30", "#2C3E44", "#E6EFF1", "#9AB0B6", "#4DB8C4",
               "#6BC8D2", "#06262A", "#1F3E45", "#1E2D32", "#5CC98D", "#E6A84B", "#EE8279",
               "#3A2E17", "#D9A441")

HEALTH_LABEL = {Health.GOOD: "Recoverable", Health.PARTIAL: "Partly damaged", Health.LOST: "Lost"}

_forced: Palette | None = None


def force(palette: Palette | None) -> None:
    global _forced
    _forced = palette


def colors() -> Palette:
    if _forced:
        return _forced
    dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    return DARK if dark else LIGHT


def health_color(health: Health) -> str:
    c = colors()
    return {Health.GOOD: c.good, Health.PARTIAL: c.partial, Health.LOST: c.lost}[health]


_PATHS = {
    "drive": '<rect x="3" y="7" width="18" height="10" rx="2.5"/><path d="M3 13.5h18M16.5 15.4h.01M13.5 15.4h.01"/>',
    "usb": '<rect x="7" y="9" width="10" height="12" rx="2"/><path d="M9 9V3.5h6V9M11 6h.01M13 6h.01"/>',
    "disc": '<path d="M6 3h8l4 4v14H6z"/><circle cx="12" cy="14" r="3.2"/><path d="M12 14h.01"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5.5 5.5"/>',
    "back": '<path d="M19 12H5M11 6l-6 6 6 6"/>',
    "up": '<path d="M12 19V5M6 11l6-6 6 6"/>',
    "right": '<path d="M9.5 6l6 6-6 6"/>',
    "down": '<path d="M6 9.5l6 6 6-6"/>',
    "list": '<path d="M8.5 6H20M8.5 12H20M8.5 18H20M4 6h.01M4 12h.01M4 18h.01"/>',
    "grid": '<rect x="4" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.5"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5.2l3.3 2"/>',
    "Pictures": '<rect x="3.5" y="5" width="17" height="14" rx="2"/><circle cx="8.6" cy="9.8" r="1.4"/><path d="M4 17l5-4.5 3.2 2.8L16 11.5l4.4 4.3"/>',
    "Documents": '<path d="M6 3.5h8l4 4v13H6zM14 3.5v4h4M9 12h6M9 15.5h6"/>',
    "Videos": '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M10.2 9.2v5.6l4.6-2.8z"/>',
    "Music": '<circle cx="7.5" cy="17" r="2.6"/><circle cx="17" cy="15" r="2.6"/><path d="M10.1 17V6.2l9.5-2V15"/>',
    "Archives": '<path d="M4 8h16v11.5H4zM3 4.5h18V8H3zM10 11.5h4"/>',
    "Other": '<path d="M6 3.5h8l4 4v13H6zM14 3.5v4h4"/>',
    "shield": '<path d="M12 3.2l7.5 2.7v5.3c0 4.6-3 8-7.5 9.6-4.5-1.6-7.5-5-7.5-9.6V5.9z"/>',
    "filter": '<path d="M4 6h16M7 12h10M10 18h4"/>',
    "check": '<path d="M5 12.5l4.6 4.6L19.5 7"/>',
    "warn": '<path d="M12 4l9 15.5H3zM12 10v4.4M12 17h.01"/>',
}
_FOLDER = "M3 7.2c0-1 .8-1.9 1.9-1.9h4.3l2 2.2h7.9c1 0 1.9.8 1.9 1.9v8c0 1-.8 1.9-1.9 1.9H4.9C3.8 19.3 3 18.4 3 17.4z"
_cache: dict[tuple, QPixmap] = {}


def pixmap(name: str, color: str, size: int, dpr: float = 1.0) -> QPixmap:
    key = (name, color, size, dpr)
    if key not in _cache:
        if name == "folder":
            shape = f'<path d="{_FOLDER}" fill="{color}" stroke="none"/>'
        elif name == "folder-gone":  # A deleted folder is an outline, waiting to be filled in.
            shape = f'<path d="{_FOLDER}" fill="{color}" fill-opacity=".16" stroke-dasharray="2.6 2"/>'
        else:
            shape = _PATHS[name]
        weight = 1.6 if size < 32 else 1.1  # Lines would look heavy on large icons.
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
               f'stroke="{color}" stroke-width="{weight}" stroke-linecap="round" '
               f'stroke-linejoin="round">{shape}</svg>')
        px = QPixmap(round(size * dpr), round(size * dpr))
        px.fill(Qt.GlobalColor.transparent)
        painter = QPainter(px)
        QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(px.rect()))
        painter.end()
        px.setDevicePixelRatio(dpr)
        _cache[key] = px
    return _cache[key]


def icon(name: str, color: str | None = None) -> QIcon:
    out = QIcon()
    for size in (16, 20, 24, 32, 48):
        out.addPixmap(pixmap(name, color or colors().text, size))
    return out


def app_icon() -> QIcon:
    out = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        out.addPixmap(app_pixmap(size))
    return out


def app_pixmap(size: int) -> QPixmap:
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" '
           'rx="5.4" fill="#0B6E78"/><g transform="translate(2.6 2.6) scale(.783)" fill="none" '
           'stroke="#fff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">'
           f'<path d="{_FOLDER}" stroke-dasharray="3 2.3"/>'
           '<path d="M12 16.6v-5.4M9.4 13.4l2.6-2.6 2.6 2.6"/></g></svg>')
    px = QPixmap(size, size)
    px.fill(Qt.GlobalColor.transparent)
    painter = QPainter(px)
    QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(px.rect()))
    painter.end()
    return px


def alpha(color: str, amount: float) -> QColor:
    out = QColor(color)
    out.setAlphaF(amount)
    return out


def apply(app) -> None:
    """Style the whole app. The palette covers what the stylesheet can't reach."""
    c = colors()
    p = QPalette()
    role = QPalette.ColorRole
    for name, color in ((role.Window, c.window), (role.Base, c.surface), (role.AlternateBase, c.raised),
                        (role.Button, c.surface), (role.Text, c.text), (role.WindowText, c.text),
                        (role.ButtonText, c.text), (role.Highlight, c.wash), (role.Accent, c.accent),
                        (role.HighlightedText, c.text), (role.PlaceholderText, c.muted),
                        (role.ToolTipBase, c.text), (role.ToolTipText, c.surface), (role.Link, c.accent)):
        p.setColor(name, QColor(color))
    app.setPalette(p)
    app.setStyleSheet(stylesheet())


def stylesheet() -> str:
    c = colors()
    return f"""
    * {{ font-family: "Segoe UI Variable Text", "Segoe UI"; font-size: 10pt; color: {c.text}; }}
    QMainWindow, QDialog, #page {{ background: {c.window}; }}
    QLabel {{ background: transparent; }}
    #title {{ font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 21pt; font-weight: 600; }}
    #heading {{ font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 13pt; font-weight: 600; }}
    #muted, #small {{ color: {c.muted}; }}
    #small {{ font-size: 9pt; }}
    #card, #panel {{ background: {c.surface}; border: 1px solid {c.line}; border-radius: 10px; }}
    #bar {{ background: {c.surface}; border-top: 1px solid {c.line}; }}
    #notice {{ background: {c.warn_bg}; border-radius: 10px; }}

    QPushButton, QToolButton {{ background: {c.surface}; border: 1px solid {c.line}; border-radius: 7px;
        padding: 7px 14px; }}
    QPushButton:hover, QToolButton:hover {{ background: {c.hover}; border-color: {c.muted}; }}
    QPushButton:focus, QToolButton:focus {{ border: 2px solid {c.accent}; padding: 6px 13px; }}
    QPushButton:disabled {{ color: {c.muted}; background: {c.raised}; border-color: {c.line}; }}
    #primary {{ background: {c.accent}; color: {c.on_accent}; border: 2px solid {c.accent};
        font-weight: 600; padding: 8px 20px; }}
    #primary:hover {{ background: {c.accent_hover}; border-color: {c.accent_hover}; }}
    #primary:focus {{ border-color: {c.text}; padding: 8px 20px; }}
    #primary:disabled {{ background: {c.line}; border-color: {c.line}; color: {c.muted}; }}
    #link {{ background: transparent; border: none; color: {c.accent}; padding: 4px 2px; text-align: left; }}
    #link:hover {{ text-decoration: underline; }}
    #link:focus {{ border: 1px solid {c.accent}; padding: 3px 1px; }}
    #icon {{ padding: 6px; background: transparent; border-color: transparent; }}
    #icon:hover {{ background: {c.hover}; }}
    #icon:checked {{ background: {c.wash}; }}
    #icon:focus {{ border: 2px solid {c.accent}; padding: 5px; }}
    #crumb {{ background: transparent; border: none; padding: 4px 6px; border-radius: 5px; }}
    #crumb:hover {{ background: {c.hover}; }}
    #crumb:focus {{ border: 1px solid {c.accent}; padding: 3px 5px; }}
    #crumb[last="true"] {{ font-weight: 600; }}
    QToolButton::menu-indicator {{ image: none; }}

    QLineEdit {{ background: {c.surface}; border: 1px solid {c.line}; border-radius: 7px;
        padding: 7px 10px; selection-background-color: {c.accent}; selection-color: {c.on_accent}; }}
    QLineEdit:focus {{ border: 2px solid {c.accent}; padding: 6px 9px; }}
    QMenu {{ background: {c.surface}; border: 1px solid {c.line}; padding: 4px;
        selection-background-color: {c.wash}; selection-color: {c.text}; outline: none; }}
    QMenu::item {{ padding: 7px 26px 7px 10px; border-radius: 5px; }}
    QMenu::item:selected {{ background: {c.wash}; }}
    QMenu::separator {{ height: 1px; background: {c.line}; margin: 4px 6px; }}

    QTreeView, QListView, QTableView, QListWidget {{ background: {c.surface}; border: none; outline: none; }}
    #side {{ background: {c.window}; }}
    QListWidget::item, #side::item {{ padding: 6px 8px; border-radius: 6px; }}
    QListWidget::item:hover, #side::item:hover {{ background: {c.hover}; }}
    QListWidget::item:selected, #side::item:selected {{ background: {c.wash}; color: {c.text}; }}
    QHeaderView {{ background: {c.surface}; }}
    QHeaderView::section {{ background: {c.surface}; color: {c.muted}; border: none;
        border-bottom: 1px solid {c.line}; padding: 8px; font-size: 9pt; }}
    QHeaderView::section:hover {{ color: {c.text}; }}
    QPlainTextEdit {{ background: {c.raised}; border: 1px solid {c.line}; border-radius: 7px;
        font-family: "Cascadia Mono", Consolas; font-size: 8.5pt; padding: 6px; }}

    QProgressBar {{ background: {c.line}; border: none; border-radius: 4px; max-height: 8px; min-height: 8px; }}
    QProgressBar::chunk {{ background: {c.accent}; border-radius: 4px; }}
    QSplitter::handle {{ background: {c.line}; }}
    QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; }}
    QScrollBar::handle {{ background: {c.line}; border-radius: 4px; margin: 2px; min-height: 36px; min-width: 36px; }}
    QScrollBar::handle:hover {{ background: {c.muted}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    QToolTip {{ background: {c.text}; color: {c.surface}; border: none; padding: 5px 7px; }}
    """
