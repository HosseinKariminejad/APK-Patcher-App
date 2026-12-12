"""Visual system for the PySide6 UI: palette, global stylesheet and custom widgets.

Edit the palette below to re-skin the whole app. Most styling lives in the
stylesheet returned by `stylesheet()`; custom painting is used only where Qt
stylesheets cannot draw (switches, pipeline stepper, progress pulse).
"""
from __future__ import annotations

import time
from functools import lru_cache
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QPainter, QPen,
                           QTextCharFormat, QTextCursor, QTextOption)
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QHBoxLayout,
                               QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

# ----------------------------------------------------------------- palette
BG = "#0a0d14"
SURFACE = "#121726"
SURFACE_2 = "#192033"
INPUT = "#0d1220"
HOVER = "#243050"
BORDER = "#2a3450"
TRACK_OFF = "#3a4566"
TEXT = "#eef1fa"
MUTED = "#8c96b3"
ACCENT = "#7c5cff"
ACCENT_HOVER = "#9a86ff"
ACCENT_2 = "#22d3ee"
SUCCESS = "#34d399"
WARNING = "#fbbf24"
DANGER = "#f87171"
INFO = "#60a5fa"
INK = "#0a0d14"
WARN_BG = "#2b2211"
WARN_BORDER = "#5a4515"

# ----------------------------------------------------------------- fonts
_UI_FONTS = ("Segoe UI Variable", "Segoe UI", "SF Pro Text", "Helvetica Neue",
             "Inter", "Ubuntu", "DejaVu Sans")
_MONO_FONTS = ("Cascadia Code", "Consolas", "JetBrains Mono", "SF Mono",
               "Menlo", "DejaVu Sans Mono")


def _pick_family(pool: tuple[str, ...], fallback: str) -> str:
    # Must be called after QApplication exists.
    available = set(QFontDatabase.families())
    return next((f for f in pool if f in available), fallback)


@lru_cache(maxsize=1)
def ui_family() -> str:
    return _pick_family(_UI_FONTS, "Sans Serif")


@lru_cache(maxsize=1)
def mono_family() -> str:
    return _pick_family(_MONO_FONTS, "Monospace")


# ----------------------------------------------------------------- stylesheet
def stylesheet() -> str:
    """Global Qt stylesheet. Object names (#card, #primary, ...) select variants."""
    return f"""
QMainWindow, QWidget#root {{ background: {BG}; }}
QWidget {{ background: transparent; color: {TEXT}; font-family: "{ui_family()}"; font-size: 10pt; }}
QWidget#page {{ background: {BG}; }}

QScrollArea {{ background: {BG}; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 0 4px 0; }}
QScrollBar::handle:vertical {{ background: {TRACK_OFF}; border-radius: 4px; min-height: 40px; }}
QScrollBar::handle:vertical:hover {{ background: {MUTED}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}

QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 16px; }}
QFrame#row {{ background: {SURFACE_2}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#warn {{ background: {WARN_BG}; border: 1px solid {WARN_BORDER}; border-radius: 12px; }}
QFrame#logcard {{ background: {INPUT}; border: 1px solid {BORDER}; border-radius: 14px; }}

QLabel#title {{ font-size: 22pt; font-weight: bold; }}
QLabel#h2 {{ font-size: 13pt; font-weight: bold; }}
QLabel#muted {{ color: {MUTED}; font-size: 9pt; }}
QLabel#caption {{ color: {MUTED}; font-size: 8pt; font-weight: bold; }}
QLabel#warnText {{ color: {WARNING}; font-size: 9pt; }}
QLabel#modTitle {{ font-weight: bold; }}
QLabel#detail {{ color: {MUTED}; font-size: 9pt; }}
QLabel#mono {{ color: {MUTED}; font-family: "{mono_family()}"; font-size: 9pt; }}
QLabel#status {{ font-weight: bold; }}

QLineEdit {{
    background: {INPUT}; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 10px; padding: 8px 12px; min-height: 18px;
    selection-background-color: {ACCENT};
}}
QLineEdit:focus {{ border: 1px solid {ACCENT}; }}
QLineEdit:read-only, QLineEdit:disabled {{ color: {MUTED}; }}

QPushButton {{
    background: {SURFACE_2}; color: {TEXT}; border: none; border-radius: 17px;
    padding: 8px 18px; font-weight: bold; min-height: 20px;
}}
QPushButton:hover {{ background: {HOVER}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ background: {SURFACE_2}; color: {MUTED}; }}
QPushButton#primary {{ background: {ACCENT}; color: #ffffff; padding: 10px 32px; }}
QPushButton#primary:hover {{ background: {ACCENT_HOVER}; }}
QPushButton#danger {{ background: {DANGER}; color: {INK}; }}
QPushButton#danger:hover {{ background: #fca5a5; }}
QPushButton#seg {{ background: {SURFACE_2}; border-radius: 15px; padding: 6px 14px; min-height: 14px; }}
QPushButton#seg:checked {{ background: {ACCENT}; color: #ffffff; }}

QPlainTextEdit#console {{
    background: transparent; border: none; padding: 6px;
    font-family: "{mono_family()}"; font-size: 9pt;
    selection-background-color: {HOVER};
}}

QToolTip {{ background: {SURFACE_2}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px; }}
"""


# ----------------------------------------------------------------- widgets
class ToggleSwitch(QAbstractButton):
    """iOS-style switch. Checkable button painted as a rounded track and knob."""

    TW, TH = 44, 24

    def __init__(self, checked: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(self.TW, self.TH)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ACCENT if self.isChecked() else TRACK_OFF))
        p.drawRoundedRect(QRectF(0, 0, self.TW, self.TH), self.TH / 2, self.TH / 2)
        d = self.TH - 6
        x = self.TW - self.TH + 3 if self.isChecked() else 3
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(x, 3, d, d))
        p.end()


class SwitchRow(QWidget):
    """Switch plus label. Clicking anywhere on the row toggles it."""

    toggled = Signal(bool)

    def __init__(self, text: str, checked: bool = False, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.switch = ToggleSwitch(checked)
        self.switch.toggled.connect(self.toggled.emit)
        label = QLabel(text)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.switch)
        lay.addWidget(label)
        lay.addStretch(1)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.switch.toggle()
        super().mousePressEvent(event)

    def isChecked(self) -> bool:
        return self.switch.isChecked()


class Segmented(QWidget):
    """Single-choice pill group. Emits `changed(value)` on user clicks."""

    changed = Signal(str)

    def __init__(self, options: tuple[tuple[str, str], ...], current: str,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for value, text in options:
            btn = QPushButton(text)
            btn.setObjectName("seg")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _=False, v=value: self.changed.emit(v))
            self._group.addButton(btn)
            self._buttons[value] = btn
            lay.addWidget(btn)
        lay.addStretch(1)
        self.set_value(current)

    def set_value(self, value: str) -> None:
        self._buttons[value].setChecked(True)

    def value(self) -> str:
        return next(k for k, b in self._buttons.items() if b.isChecked())


class Chip(QLabel):
    """Small coloured status badge."""

    def __init__(self, text: str = "", color: str = MUTED, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.set_color(color)

    def set_chip(self, text: str, color: str) -> None:
        self.setText(text)
        self.set_color(color)

    def set_color(self, color: str) -> None:
        self.setStyleSheet(
            f"background: {color}; color: {INK}; border-radius: 10px;"
            f" padding: 3px 10px; font-weight: bold;")


class Card(QFrame):
    """Rounded panel with optional title. Add content to `.vbox`.

    kind="card" for large sections, kind="row" for nested items, "warn" for banners.
    """

    def __init__(self, title: str = "", subtitle: str = "", *,
                 kind: str = "card", margin: int = 20,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName(kind)
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(margin, margin, margin, margin)
        self.vbox.setSpacing(10)
        if title:
            head = QHBoxLayout()
            head.setSpacing(10)
            t = QLabel(title)
            t.setObjectName("h2")
            head.addWidget(t)
            if subtitle:
                s = QLabel(subtitle)
                s.setObjectName("muted")
                head.addWidget(s)
            head.addStretch(1)
            self.vbox.addLayout(head)


def caption(text: str) -> QLabel:
    lbl = QLabel(text.upper())
    lbl.setObjectName("caption")
    return lbl


# ----------------------------------------------------------------- progress
class StepBar(QWidget):
    """Pipeline stepper: completed, active (or failed) and pending stages."""

    MARGIN = 90
    R = 13

    def __init__(self, labels: tuple[str, ...], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._labels = labels
        self._current = -1
        self._failed = False
        self.setMinimumHeight(78)

    def set_current(self, index: int, failed: bool = False) -> None:
        """index == len(labels) means every stage is complete."""
        self._current, self._failed = index, failed
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self._labels)
        step = (self.width() - 2 * self.MARGIN) / (n - 1)
        xs = [self.MARGIN + i * step for i in range(n)]
        y, r = 24, self.R

        p.setPen(QPen(QColor(TRACK_OFF), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(xs[0], y), QPointF(xs[-1], y))
        if self._current > 0:
            end = xs[min(self._current, n - 1)]
            p.setPen(QPen(QColor(SUCCESS), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(xs[0], y), QPointF(end, y))

        centred = QTextOption(Qt.AlignmentFlag.AlignCenter)
        for i, name in enumerate(self._labels):
            x = xs[i]
            if i < self._current:
                fill, ring, mark, fg = SUCCESS, SUCCESS, "✓", INK
            elif i == self._current:
                color = DANGER if self._failed else ACCENT
                fill, ring, mark, fg = color, color, str(i + 1), "#ffffff"
                p.setPen(QPen(QColor(color), 1))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(x, y), r + 6, r + 6)
            else:
                fill, ring, mark, fg = SURFACE_2, BORDER, str(i + 1), MUTED

            p.setPen(QPen(QColor(ring), 2))
            p.setBrush(QColor(fill))
            p.drawEllipse(QPointF(x, y), r, r)

            font = QFont(ui_family(), 9)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(fg))
            p.drawText(QRectF(x - r, y - r, 2 * r, 2 * r), mark, centred)

            active = i == self._current
            label_font = QFont(ui_family(), 9)
            label_font.setBold(active)
            p.setFont(label_font)
            p.setPen(QColor(TEXT if i <= self._current else MUTED))
            p.drawText(QRectF(x - 60, y + 20, 120, 20), name, centred)
        p.end()


class PulseBar(QWidget):
    """Indeterminate animated bar shown while a task runs."""

    SPAN = 0.32

    def __init__(self, width: int = 180, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(width, 5)
        self._pos = 0.0
        self._active = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._pos = 0.0
        self._active = True
        self._timer.start(25)
        self.update()

    def stop(self) -> None:
        self._active = False
        self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self._pos += 0.015
        if self._pos > 1.0:
            self._pos = -self.SPAN
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(SURFACE_2))
        p.drawRoundedRect(QRectF(self.rect()), 2.5, 2.5)
        if self._active:
            w = self.width()
            x1 = max(0.0, self._pos * w)
            x2 = min(float(w), (self._pos + self.SPAN) * w)
            if x2 > x1:
                p.setBrush(QColor(ACCENT_2))
                p.drawRoundedRect(QRectF(x1, 0, x2 - x1, self.height()), 2.5, 2.5)
        p.end()


# ----------------------------------------------------------------- log console
TAG_COLORS = {
    "plain": TEXT, "cmd": ACCENT_2, "header": ACCENT_HOVER, "ok": SUCCESS,
    "fail": DANGER, "error": DANGER, "warn": WARNING, "hint": MUTED,
    "info": INFO, "time": "#4a5472",
}


def classify(line: str) -> str:
    """Pick a colour tag from the line's content."""
    s = line.strip()
    if s.startswith("$ "):
        return "cmd"
    if s.startswith("=="):
        return "header"
    if s.startswith("ERROR"):
        return "error"
    if "[FAIL]" in s or "[MISS]" in s:
        return "fail"
    if "[OK]" in s or "[ OK ]" in s or s.startswith("Done") or "complete" in s.lower():
        return "ok"
    if "WARNING" in s or "[WARN" in s or s.startswith("Cancel"):
        return "warn"
    if "[HINT]" in s:
        return "hint"
    if "[INFO]" in s:
        return "info"
    return "plain"


class LogView(QFrame):
    """Colour-coded, timestamped console. Capped at `max_lines` blocks."""

    def __init__(self, max_lines: int = 5000, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("logcard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)

        self._edit = QPlainTextEdit()
        self._edit.setObjectName("console")
        self._edit.setReadOnly(True)
        self._edit.setMaximumBlockCount(max_lines)
        self._edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._edit.setMinimumHeight(170)
        lay.addWidget(self._edit)

        self._formats: dict[str, QTextCharFormat] = {}
        for tag, color in TAG_COLORS.items():
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            self._formats[tag] = fmt
        for tag in ("header", "error"):
            self._formats[tag].setFontWeight(700)

    def append(self, line: str) -> None:
        cur = self._edit.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.insertText(time.strftime("%H:%M:%S") + "  ", self._formats["time"])
        cur.insertText(line + "\n", self._formats[classify(line)])
        self._edit.setTextCursor(cur)
        self._edit.ensureCursorVisible()

    def clear(self) -> None:
        self._edit.clear()

    def content(self) -> str:
        return self._edit.toPlainText()