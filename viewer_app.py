#!/usr/bin/env python3
"""
viewer_app.py — LVS Viewer Main Window (Qt6)  ·  Locusta 2.0.0
AGPL v3 · ArcticWinter

Dark-glass viewer for LVS photo databases.
"""

from __future__ import annotations

import os
import re
import sys
import shutil
import random
import threading
from datetime import datetime
from typing import Optional, List, Dict, Set

from PyQt6.QtCore import (
    Qt, QSize, QTimer, pyqtSignal, QObject, QItemSelectionModel,
    QPropertyAnimation, pyqtProperty, QEasingCurve, QPointF, QUrl,
)
from PyQt6.QtGui import (
    QAction, QColor, QFont, QIcon, QPainter, QPixmap, QImage,
    QKeySequence, QPalette, QPen, QPolygonF, QLinearGradient,
    QFontMetrics, QBrush, QTextDocument, QDesktopServices,
)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QSplitter, QDockWidget, QLabel, QPushButton, QComboBox,
    QTreeWidget, QTreeWidgetItem, QListWidget, QListWidgetItem,
    QTextEdit, QSlider, QSpinBox, QLineEdit, QCheckBox,
    QGroupBox, QScrollArea, QToolBar, QStatusBar, QFileDialog,
    QMessageBox, QProgressBar, QTabWidget, QFrame, QSizePolicy,
    QHeaderView, QAbstractItemView, QDialog, QDialogButtonBox,
    QStyledItemDelegate, QStyle,
)

from PIL import Image, ImageQt

from viewer_db import ViewerDB, FileRow, SessionRow, SCORE_CHANNELS
from viewer_xmp import parse_xmp, parse_pp3, find_sidecars
from viewer_masks import discover_related, RelatedImage, get_display_label
from viewer_hed import decode_edge_map, save_hed_to_file
from hesitancy_parser import HesitancyParser
from burst_labels import burst_keywords

# ── App identity ────────────────────────────────────────────────────────
APP_NAME = "LVS Viewer"
APP_CODENAME = "Locusta"
APP_VERSION = "2.0.0"
APP_TITLE = f"{APP_NAME} — {APP_CODENAME} {APP_VERSION}"

try:
    from viewer_generation import (
        ImageGenerator, GenerationCache, GenerationQueue, GenJob,
        RegensCache, RunwareClient, read_runware_key,
        check_generation_available,
        DEFAULT_CCS, DEFAULT_CFG, DEFAULT_STEPS, DEFAULT_SEED,
        DEFAULT_NEGATIVE_PROMPT, CCS_PRESETS, MAX_PER_STEM,
        DEFAULT_RUNWARE_MODEL, runware_dimensions,
    )
except ImportError:
    check_generation_available = lambda: False
    MAX_PER_STEM = 10
    RegensCache = None
    RunwareClient = None
    read_runware_key = None
    DEFAULT_RUNWARE_MODEL = "runware:400@4"
    DEFAULT_CCS = 1.0
    DEFAULT_CFG = 1.5
    DEFAULT_STEPS = 4
    DEFAULT_SEED = 42
    DEFAULT_NEGATIVE_PROMPT = (
        "blurry, low quality, cartoon, painting, text, watermark, duplicate"
    )
    CCS_PRESETS = [
        {"ccs": 0.6, "cfg": 1.2},
        {"ccs": 0.8, "cfg": 1.5},
        {"ccs": 1.0, "cfg": 1.5},
        {"ccs": 1.0, "cfg": 1.8},
        {"ccs": 1.1, "cfg": 2.0},
    ]

# ═══════════════════════════════════════════════════════════════════════════
# Dark-glass palette  (matches LVS tasker reference)
# ═══════════════════════════════════════════════════════════════════════════

BG       = "#000000"
BG2      = "#121212"
BG3      = "#1a1a1a"
BG4      = "#2d2d2d"
FG       = "#cdd6f4"
FG_DIM   = "#6c7086"
GREEN    = "#a6e3a1"
RED      = "#f38ba8"
YELLOW   = "#f9e2af"
BLUE     = "#89b4fa"
ORANGE   = "#fab387"
PURPLE   = "#cba6f7"
CYAN     = "#94e2d5"

BG_OK    = "#2a3a2a"
BG_WARN  = "#3a3520"
BG_BAD   = "#3a2a2a"
CANVAS   = "#0a0a0a"
SCORE_BG = "#1e1e2e"

# ── Edit-recipe sidecar layout ───────────────────────────────────────────
# Grouped, human-readable rendering of the upstream editor's recipe, mirroring
# the photoedit proof-image visual contract (TONE / PRESENCE / WB / DETAIL /
# TONING / HSL). Driven by the ACR (.xmp) sidecar — clean signed intent — with
# a curated pass over the RawTherapee (.pp3) recipe. Raw internal coefficients
# (e.g. RT White-Balance Green multipliers) are intentionally not surfaced.

# ACR / XMP groups: (settings-key, display-label, unit)
_XMP_GROUPS = [
    ("Tone", [
        ("Exposure", "Exposure", "EV"),
        ("Contrast", "Contrast", ""),
        ("Highlights", "Highlights", ""),
        ("Shadows", "Shadows", ""),
        ("Whites", "Whites", ""),
        ("Blacks", "Blacks", ""),
    ]),
    ("Presence", [
        ("Texture", "Texture", ""),
        ("Clarity", "Clarity", ""),
        ("Dehaze", "Dehaze", ""),
        ("Vibrance", "Vibrance", ""),
        ("Saturation", "Saturation", ""),
    ]),
    ("White Balance", [
        ("White Balance Temp", "Temp", "K"),
        ("Tint", "Tint", ""),
    ]),
    ("Detail", [
        ("Sharpness", "Sharpen", ""),
        ("Luminance NR", "Luma NR", ""),
        ("Color NR", "Color NR", ""),
    ]),
]

_HSL_CHANNEL_ORDER = ["Red", "Orange", "Yellow", "Green",
                      "Aqua", "Blue", "Purple", "Magenta"]

# RawTherapee / PP3 groups: (rt-section, key, display-label, unit)
_PP3_GROUPS = [
    ("Tone", [
        ("Exposure", "Compensation", "Exposure", "EV"),
        ("Exposure", "Brightness", "Brightness", ""),
        ("Exposure", "Contrast", "Contrast", ""),
        ("Exposure", "Saturation", "Saturation", ""),
        ("Exposure", "Black", "Blacks", ""),
        ("Exposure", "HighlightCompr", "Highlight Compr", ""),
        ("Exposure", "ShadowCompr", "Shadow Compr", ""),
        ("Shadows & Highlights", "Highlights", "Highlights", ""),
        ("Shadows & Highlights", "Shadows", "Shadows", ""),
        ("Shadows & Highlights", "LocalContrast", "S/H Contrast", ""),
    ]),
    ("Presence", [
        ("Vibrance", "Pastels", "Vibrance · pastels", ""),
        ("Vibrance", "Saturated", "Vibrance · saturated", ""),
        ("Local Contrast", "Amount", "Clarity", ""),
        ("Haze Removal", "Strength", "Dehaze", ""),
        ("Sharpening", "Amount", "Sharpen", ""),
    ]),
    ("White Balance", [
        ("White Balance", "Temperature", "Temp", "K"),
    ]),
]

# Score channels shown in the right-panel bars.
# score_overall is in the tree column, not duplicated here.
BAR_CHANNELS = [ch for ch in SCORE_CHANNELS if ch != "score_overall"]

# Aesthetic scorer is 0.0–5.0 — bars normalize to this max.
SCORE_MAX = 5.0

# External file discovery for the new /select JPEG and /raws RAW buttons.
JPEG_EXTS = {".jpg", ".jpeg"}
RAW_EXTS = {
    ".nef", ".nrw", ".cr2", ".cr3", ".arw", ".dng", ".raf",
    ".rw2", ".orf", ".pef", ".srw", ".raw", ".rwl", ".x3f",
}


def _svg_icon(kind: str) -> QIcon:
    """Small embedded-SVG source icons; no external assets."""
    if kind == "raw":
        bg, fg, txt = "#2b1838", "#cba6f7", "RAW"
    elif kind == "edited":
        bg, fg, txt = "#10233d", "#38bdf8", "EDT"
    else:
        bg, fg, txt = "#3a2c12", "#f9e2af", "JPG"
    svg = f"""<svg xmlns='http://www.w3.org/2000/svg' width='64' height='32' viewBox='0 0 64 32'>
      <rect x='1.5' y='1.5' width='61' height='29' rx='7' fill='{bg}' stroke='{fg}' stroke-width='3'/>
      <text x='32' y='21' text-anchor='middle' font-family='Segoe UI,Arial' font-size='14' font-weight='700' fill='{fg}'>{txt}</text>
    </svg>"""
    pm = QPixmap()
    pm.loadFromData(svg.encode("utf-8"), "SVG")
    return QIcon(pm)


def _master_sheet() -> str:
    return f"""
    QMainWindow, QWidget {{
        background-color: {BG};
        color: {FG};
        font-family: 'Segoe UI', sans-serif;
        font-size: 10pt;
    }}
    QGroupBox {{
        font-weight: bold;
        color: {BLUE};
        border: 1px solid {BG3};
        border-radius: 6px;
        margin-top: 14px;
        padding-top: 8px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 10px;
        padding: 0 6px;
    }}
    QPushButton {{
        background-color: {BG3};
        color: {FG};
        border: none;
        padding: 6px 14px;
        border-radius: 4px;
        font-weight: bold;
    }}
    QPushButton:hover  {{ background-color: {BG4}; }}
    QPushButton:pressed {{ background-color: {BG2}; }}
    QPushButton:disabled {{
        background-color: {BG2};
        color: {FG_DIM};
    }}
    QLineEdit, QTextEdit, QPlainTextEdit {{
        background-color: {BG3};
        color: {FG};
        border: 1px solid {BG2};
        border-radius: 4px;
        padding: 4px 8px;
        font-family: 'Consolas', 'Cascadia Mono', monospace;
        font-size: 10pt;
        selection-background-color: {BLUE};
        selection-color: {BG};
    }}
    QComboBox {{
        background-color: {BG3};
        color: {FG};
        border: 1px solid {BG2};
        border-radius: 4px;
        padding: 4px 8px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {BG3};
        color: {FG};
        selection-background-color: {BG4};
    }}
    QSlider::groove:horizontal {{
        background: {BG2};
        height: 6px;
        border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        background: {BLUE};
        width: 14px;
        margin: -5px 0;
        border-radius: 7px;
    }}
    QSpinBox {{
        background-color: {BG3};
        color: {FG};
        border: 1px solid {BG2};
        border-radius: 4px;
        padding: 2px 6px;
    }}
    QCheckBox {{ color: {FG}; spacing: 6px; }}
    QCheckBox::indicator {{
        width: 14px; height: 14px;
        border: 1px solid {BG4};
        border-radius: 3px;
        background: {BG3};
    }}
    QCheckBox::indicator:checked {{
        background: {GREEN};
        border: 1px solid #2e7031;
    }}
    QScrollArea {{
        background: {BG};
        border: none;
    }}
    QScrollBar:vertical {{
        background: {BG2};
        width: 10px;
        border: none;
    }}
    QScrollBar::handle:vertical {{
        background: {BG4};
        border-radius: 5px;
        min-height: 20px;
    }}
    QToolBar {{
        background: {BG2};
        border-bottom: 1px solid {BG3};
        spacing: 6px;
        padding: 4px;
    }}
    QToolButton {{
        background: transparent;
        color: {FG};
        border: none;
        padding: 4px 10px;
        font-weight: bold;
        font-size: 11px;
        border-radius: 4px;
    }}
    QToolButton:hover  {{ background-color: {BG3}; }}
    QToolButton:disabled {{ color: {FG_DIM}; }}
    QStatusBar {{
        background: {BG2};
        color: {FG_DIM};
        border-top: 1px solid {BG3};
        font-size: 10px;
        padding: 2px;
    }}
    """


# ═══════════════════════════════════════════════════════════════════════════
# Worker Signals
# ═══════════════════════════════════════════════════════════════════════════

class _Signals(QObject):
    status = pyqtSignal(str)
    files_ready = pyqtSignal(list)
    details_ready = pyqtSignal(object)
    related_ready = pyqtSignal(list)
    gen_done = pyqtSignal(str, str)   # path, backend
    gen_flash = pyqtSignal(str, str)  # stem, backend — row flash on finish
    gen_error = pyqtSignal(str)
    keywords_ready = pyqtSignal(int, str)  # file_id, keywords
    keywords_batch = pyqtSignal(dict)      # {file_id: keywords} chunk
    safeguard_done = pyqtSignal(str)       # stem — refresh ☣ icon + flash


# ═══════════════════════════════════════════════════════════════════════════
# PIL → QPixmap
# ═══════════════════════════════════════════════════════════════════════════

def _pil_to_qpixmap(img: Image.Image) -> QPixmap:
    if img.mode == "RGBA":
        data = img.tobytes("raw", "RGBA")
        qimg = QImage(data, img.width, img.height,
                      img.width * 4, QImage.Format.Format_RGBA8888)
    else:
        img = img.convert("RGB")
        data = img.tobytes("raw", "RGB")
        qimg = QImage(data, img.width, img.height,
                      img.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg.copy())


def _fit_pixmap(pixmap: QPixmap, w: int, h: int) -> QPixmap:
    if w <= 0 or h <= 0 or pixmap.isNull():
        return pixmap
    return pixmap.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)


# ═══════════════════════════════════════════════════════════════════════════
# Score Bar — scaled 0.0 to 5.0
# ═══════════════════════════════════════════════════════════════════════════

class ScoreBar(QWidget):
    def __init__(self, channel: str, parent=None):
        super().__init__(parent)
        self.channel = channel
        self.value: Optional[float] = None
        self.arrow: Optional[str] = None
        self.setFixedHeight(18)
        self.setMinimumWidth(180)

    def set_value(self, val: Optional[float], arrow: Optional[str] = None):
        self.value = val
        self.arrow = arrow
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        painter.fillRect(0, 0, w, h, QColor(SCORE_BG))

        label_w = 72
        painter.setPen(QColor(FG))
        font = QFont("Segoe UI", 8)
        painter.setFont(font)
        short = self.channel.replace("score_", "").title()[:9]
        painter.drawText(2, 0, label_w, h,
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, short)

        bar_x = label_w + 4
        bar_w = max(w - bar_x - 50, 10)

        if self.value is not None:
            # Normalize 0–5 to 0–1
            norm = max(0.0, min(1.0, self.value / SCORE_MAX))
            fill_w = int(bar_w * norm)
            if norm < 0.5:
                r, g = 255, int(255 * norm * 2)
            else:
                r, g = int(255 * (1 - norm) * 2), 255
            r, g = max(0, min(255, r)), max(0, min(255, g))
            painter.fillRect(bar_x, 2, fill_w, h - 4, QColor(r, g, 0))
            arrow_x = bar_x + fill_w + 2
            if self.arrow == "up":
                painter.setPen(QColor(GREEN))
                painter.drawText(arrow_x, 0, 20, h, Qt.AlignmentFlag.AlignVCenter, "▲")
            elif self.arrow == "down":
                painter.setPen(QColor(RED))
                painter.drawText(arrow_x, 0, 20, h, Qt.AlignmentFlag.AlignVCenter, "▼")
            painter.setPen(QColor(FG))
            painter.drawText(w - 46, 0, 44, h,
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                             f"{self.value:.2f}")
        # If value is None: show nothing — no bar, no dash, no waste
        painter.end()


# ═══════════════════════════════════════════════════════════════════════════
# Trapezoid Generate Button — protrudes into the canvas (intrudes on HED)
# ═══════════════════════════════════════════════════════════════════════════

TRAP_W_SINGLE = 220
TRAP_W_DUAL = 300
TRAP_H = 42
TRAP_FOLD_H = 14
TRAP_SLANT = 26

T_YELLOW_1 = "#f9b44d"   # yellow-orange top
T_YELLOW_2 = "#e08f2c"   # yellow-orange bottom
T_GREEN_1 = "#9fe39a"    # green top
T_GREEN_2 = "#5fae5b"    # green bottom

# Safeguard (multi-select poisoning) — toxic-green to match the regen segment
T_TOXIC_1 = "#8fd98f"
T_TOXIC_2 = "#4a9e4a"
T_PURPLE_1 = "#cba6f7"
T_PURPLE_2 = "#8f5bd6"


class TrapezoidGenButton(QWidget):
    """Trapezoidal generate control overlaid on the canvas top edge.

    States:
      mode="single" — only HED exists: one yellow-orange "⚡ Generate"
                      trapezoid, always expanded.
      mode="dual"   — a local generation exists: two segments,
                      yellow-orange "⚡ Generate" (left) and
                      green "↻ Regen" (right). Folds to a slim glowing
                      strip when the mouse is not over it.
    """

    generate_clicked = pyqtSignal()
    regen_clicked = pyqtSignal()
    safeguard_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode = "single"
        self._gen_enabled = False
        self._regen_enabled = False
        self._safeguard = False      # multi-select poisoning mode
        self._safeguard_text = "☣ Safeguard"
        self._fold = 0.0          # 0 = expanded, 1 = folded
        self._hover_seg = None    # None | "gen" | "regen"
        self.setMouseTracking(True)
        self.setFixedSize(TRAP_W_SINGLE, TRAP_H + 8)  # +8 glow margin
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim = QPropertyAnimation(self, b"fold")
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        # Subtle breathing glow while folded (generation view)
        self._pulse_phase = 0.0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(50)
        self._pulse_timer.timeout.connect(self._pulse_tick)

    def _pulse_tick(self):
        import math as _m
        self._pulse_phase = (self._pulse_phase + 0.045) % (2 * _m.pi)
        self.update()

    # fold animated property
    def _get_fold(self) -> float:
        return self._fold

    def _set_fold(self, v: float):
        self._fold = max(0.0, min(1.0, v))
        # breathe only while folded in the generation (dual) view
        if self._mode == "dual" and self._fold > 0.55 and not self._safeguard:
            if not self._pulse_timer.isActive():
                self._pulse_timer.start()
        elif self._pulse_timer.isActive():
            self._pulse_timer.stop()
        self.update()

    fold = pyqtProperty(float, fget=_get_fold, fset=_set_fold)

    def set_state(self, mode: str, gen_enabled: bool, regen_enabled: bool,
                  safeguard: bool = False):
        self._mode = mode
        self._gen_enabled = gen_enabled
        self._regen_enabled = regen_enabled
        self._safeguard = safeguard
        # Safeguard mode: always dual layout, never folds, Generate greyed
        if safeguard:
            self.setFixedSize(TRAP_W_DUAL, TRAP_H + 8)
            self._animate_to(0.0)    # always expanded
        elif mode == "single":
            self.setFixedSize(TRAP_W_SINGLE, TRAP_H + 8)
            self._animate_to(0.0)
        else:
            self.setFixedSize(TRAP_W_DUAL, TRAP_H + 8)
            if not self.underMouse():
                self._animate_to(1.0)
        self.update()

    def set_safeguard_text(self, text: str):
        self._safeguard_text = text or "☣ Safeguard"
        self.update()

    def _animate_to(self, target: float):
        self._anim.stop()
        self._anim.setStartValue(self._fold)
        self._anim.setEndValue(target)
        self._anim.start()

    # ── interaction ──────────────────────────────────────────────────────
    def enterEvent(self, event):
        if self._mode == "dual" and not self._safeguard:
            self._animate_to(0.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._mode == "dual" and not self._safeguard:
            self._animate_to(1.0)
        self._hover_seg = None
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        self._hover_seg = self._segment_at(event.position().x())
        self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if self._safeguard:
            # In safeguard mode the whole purple bar is one action.
            if self._regen_enabled:
                self.safeguard_clicked.emit()
            return
        if self._fold > 0.6:           # folded: first click just unfolds
            self._animate_to(0.0)
            return
        seg = self._segment_at(event.position().x())
        if seg == "gen" and self._gen_enabled:
            self.generate_clicked.emit()
        elif seg == "regen" and self._regen_enabled:
            self.regen_clicked.emit()

    def _segment_at(self, x: float) -> str:
        if self._mode != "dual":
            return "gen"
        return "gen" if x < self.width() / 2 else "regen"

    # ── paint ────────────────────────────────────────────────────────────
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = TRAP_FOLD_H + (TRAP_H - TRAP_FOLD_H) * (1.0 - self._fold)
        s = TRAP_SLANT
        mid = w / 2.0
        folded = self._fold > 0.55

        # soft glow under the shape — subtle elegant breathing when folded
        import math as _m
        if folded and self._mode == "dual":
            breathe = 0.5 + 0.5 * _m.sin(self._pulse_phase)
            glow_alpha = int(34 + 30 * breathe)      # 34..64 gentle pulse
        else:
            glow_alpha = 36
        for i in range(3):
            # blend yellow-left / green-right hint into the halo
            gp = QPen(QColor(222, 196, 110, max(0, glow_alpha - i * 12)),
                      3 + i * 3)
            p.setPen(gp)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(self._trap_poly(0, w, h))

        p.setPen(Qt.PenStyle.NoPen)

        if self._safeguard:
            # Safeguard: whole-bar purple action; unmatched selected rows are
            # swallowed/skipped by the queue layer.
            pg = QLinearGradient(0, 0, 0, h)
            pg.setColorAt(0, QColor(T_PURPLE_1))
            pg.setColorAt(1, QColor(T_PURPLE_2))
            if not self._regen_enabled:
                pg.setColorAt(0, QColor("#5b5065"))
                pg.setColorAt(1, QColor("#403748"))
            p.setBrush(QBrush(pg))
            p.drawPolygon(self._trap_poly(0, w, h))
            if self._hover_seg and self._regen_enabled:
                p.setBrush(QColor(255, 255, 255, 26))
                p.drawPolygon(self._trap_poly(0, w, h))
            p.setPen(QColor("#16091f" if self._regen_enabled else "#27222d"))
            f = QFont("Segoe UI", 10)
            f.setBold(True)
            p.setFont(f)
            p.drawText(0, 0, w, int(h), Qt.AlignmentFlag.AlignCenter,
                       self._safeguard_text)
        elif self._mode == "dual":
            # left: yellow-orange — Generate
            lg = QLinearGradient(0, 0, 0, h)
            lg.setColorAt(0, QColor(T_YELLOW_1))
            lg.setColorAt(1, QColor(T_YELLOW_2))
            if not self._gen_enabled:
                lg.setColorAt(0, QColor("#7a6a4a"))
                lg.setColorAt(1, QColor("#5a4e38"))
            p.setBrush(QBrush(lg))
            p.drawPolygon(QPolygonF([
                QPointF(0, 0), QPointF(mid, 0),
                QPointF(mid, h), QPointF(s, h)]))

            # right: green — Regen (or toxic-green Safeguard)
            rg = QLinearGradient(0, 0, 0, h)
            if self._safeguard:
                rg.setColorAt(0, QColor(T_TOXIC_1))
                rg.setColorAt(1, QColor(T_TOXIC_2))
            else:
                rg.setColorAt(0, QColor(T_GREEN_1))
                rg.setColorAt(1, QColor(T_GREEN_2))
            if not self._regen_enabled:
                rg.setColorAt(0, QColor("#54705a"))
                rg.setColorAt(1, QColor("#3c513f"))
            p.setBrush(QBrush(rg))
            p.drawPolygon(QPolygonF([
                QPointF(mid, 0), QPointF(w, 0),
                QPointF(w - s, h), QPointF(mid, h)]))

            # divider seam
            p.setPen(QPen(QColor(0, 0, 0, 110), 1))
            p.drawLine(QPointF(mid, 0), QPointF(mid, h))

            # hover highlight
            if self._hover_seg and not folded:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 255, 255, 26))
                if self._hover_seg == "gen":
                    p.drawPolygon(QPolygonF([
                        QPointF(0, 0), QPointF(mid, 0),
                        QPointF(mid, h), QPointF(s, h)]))
                else:
                    p.drawPolygon(QPolygonF([
                        QPointF(mid, 0), QPointF(w, 0),
                        QPointF(w - s, h), QPointF(mid, h)]))

            if not folded:
                p.setPen(QColor("#1a1208"))
                f = QFont("Segoe UI", 10)
                f.setBold(True)
                p.setFont(f)
                if self._safeguard:
                    p.drawText(int(s), 0, int(mid - s), int(h),
                               Qt.AlignmentFlag.AlignCenter, "Generate")
                    p.setPen(QColor("#0c1a0c"))
                    p.drawText(int(mid), 0, int(mid - s), int(h),
                               Qt.AlignmentFlag.AlignCenter, "\u2623 Safeguard")
                else:
                    p.drawText(int(s), 0, int(mid - s), int(h),
                               Qt.AlignmentFlag.AlignCenter, "\u26a1 Generate")
                    p.setPen(QColor("#0c1a0c"))
                    p.drawText(int(mid), 0, int(mid - s), int(h),
                               Qt.AlignmentFlag.AlignCenter, "\u21bb Regen")
        else:
            # single: yellow-orange Generate trapezoid (NOT green)
            g = QLinearGradient(0, 0, 0, h)
            g.setColorAt(0, QColor(T_YELLOW_1))
            g.setColorAt(1, QColor(T_YELLOW_2))
            if not self._gen_enabled:
                g.setColorAt(0, QColor("#7a6a4a"))
                g.setColorAt(1, QColor("#5a4e38"))
            p.setBrush(QBrush(g))
            p.drawPolygon(self._trap_poly(0, w, h))
            if self._hover_seg and self._gen_enabled:
                p.setBrush(QColor(255, 255, 255, 26))
                p.drawPolygon(self._trap_poly(0, w, h))
            p.setPen(QColor("#1a1208"))
            f = QFont("Segoe UI", 10)
            f.setBold(True)
            p.setFont(f)
            p.drawText(0, 0, w, int(h),
                       Qt.AlignmentFlag.AlignCenter, "⚡ Generate")

        # slight protrusion lip at the bottom edge
        p.setPen(QPen(QColor(255, 255, 255, 60), 1))
        p.drawLine(QPointF(s, h), QPointF(w - s, h))
        p.end()

    @staticmethod
    def _trap_poly(x0: float, w: float, h: float) -> QPolygonF:
        s = TRAP_SLANT
        return QPolygonF([
            QPointF(x0, 0), QPointF(x0 + w, 0),
            QPointF(x0 + w - s, h), QPointF(x0 + s, h)])


# ═══════════════════════════════════════════════════════════════════════════
# Related Image Strip
# ═══════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════
# Search-hit highlight delegate — paints column-0 text with the active
# search terms tinted green (label search) in the left tree.
# ═══════════════════════════════════════════════════════════════════════════

class _FlashState:
    """Per-stem flash animation state: font scale-up + glow color pulse.

    The flash makes a newly-generated/safeguarded row pop in peripheral vision:
    the name text scales up to 1.25x then eases back over ~1s, with a colored
    glow border pulsing around it. Shared between the flash coordinator and
    the tree delegate so the delegate renders it with priority over the
    stylesheet (which previously killed setBackground flashes on selected rows).
    """
    def __init__(self):
        self.stems: Dict[str, dict] = {}

    def start(self, stem: str, color: str):
        self.stems[stem] = {"color": color, "pulse": 0, "font_scale": 1.25}

    def step(self, stem: str) -> bool:
        s = self.stems.get(stem)
        if not s:
            return False
        s["pulse"] += 1
        s["font_scale"] = max(1.0, s["font_scale"] - 0.0625)
        if s["pulse"] >= 6:
            del self.stems[stem]
            return False
        return True

    def get(self, stem: str) -> Optional[dict]:
        return self.stems.get(stem)

    def clear(self):
        self.stems.clear()


class _FlashTreeDelegate(QStyledItemDelegate):
    """Tree delegate that paints the gen/safeguard flash with priority over
    the stylesheet. Falls through to HighlightDelegate behaviour (search
    highlighting) when no flash is active for a row.

    Flash rendering:
      • A colored translucent rectangle fills the row (pulse on/off)
      • The name text is drawn at the scaled-up font size (eases back to 1.0)
    This delegate wraps an inner HighlightDelegate for the non-flash path.
    """
    def __init__(self, parent, flash: _FlashState, inner: HighlightDelegate):
        super().__init__(parent)
        self._flash = flash
        self._inner = inner

    def set_terms(self, terms, color):
        self._inner.set_terms(terms, color)

    def paint(self, painter, option, index):
        # Try to get the stem for this row
        tree = self.parent()
        stem = ""
        if tree is not None:
            item = tree.topLevelItem(index.row())
            if item is not None:
                # We stored stems as a parallel list on the window; look up
                # via data role on column 0.
                pass
        # Get stem from the index's model data if available
        stem = index.data(Qt.ItemDataRole.UserRole + 10) or ""
        flash_info = self._flash.get(stem) if stem else None

        if flash_info and index.column() == 0:
            self.initStyleOption(option, index)
            on = flash_info["pulse"] % 2 == 0
            flash_color = QColor(flash_info["color"])
            text = option.text
            option.text = ""
            style = option.widget.style() if option.widget else QApplication.style()
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem,
                              option, painter, option.widget)
            if on:
                painter.fillRect(option.rect, QColor(
                    flash_color.red(), flash_color.green(),
                    flash_color.blue(), 60))
            # scaled-up font for the name
            font = QFont(option.font)
            scale = flash_info.get("font_scale", 1.0)
            font.setPointSizeF(max(1.0, font.pointSizeF() * scale))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(FG))
            painter.drawText(option.rect.adjusted(4, 0, -4, 0),
                             Qt.AlignmentFlag.AlignVCenter
                             | Qt.AlignmentFlag.AlignLeft, text)
            return

        # No flash for this row — defer to inner delegate (search highlighting)
        if self._inner.terms and index.column() == 0:
            self._inner.paint(painter, option, index)
        else:
            super().paint(painter, option, index)


class HighlightDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.terms: List[str] = []
        self.color: str = GREEN

    def set_terms(self, terms: List[str], color: str):
        self.terms = [t for t in terms if t]
        self.color = color

    def _highlighted_html(self, text: str) -> str:
        esc = (text.replace("&", "&amp;").replace("<", "&lt;")
                   .replace(">", "&gt;"))
        for t in self.terms:
            esc = re.sub(
                f"({re.escape(t)})",
                rf'<span style="color:{self.color}; '
                rf'font-weight:bold;">\1</span>',
                esc, flags=re.IGNORECASE)
        return esc

    def paint(self, painter, option, index):
        if not self.terms or index.column() != 0:
            super().paint(painter, option, index)
            return
        self.initStyleOption(option, index)
        text = option.text
        option.text = ""
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem,
                          option, painter, option.widget)
        doc = QTextDocument()
        doc.setDefaultFont(option.font)
        doc.setHtml(
            f'<span style="color:{FG};">{self._highlighted_html(text)}</span>')
        doc.setTextWidth(option.rect.width())
        painter.save()
        painter.translate(option.rect.topLeft())
        painter.setClipRect(0, 0, option.rect.width(), option.rect.height())
        doc.drawContents(painter)
        painter.restore()


class ImageStrip(QListWidget):
    clicked_path = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFlow(QListWidget.Flow.LeftToRight)
        self.setWrapping(False)
        self.setFixedHeight(90)
        self.setIconSize(QSize(70, 70))
        self.setSpacing(4)
        self.setContentsMargins(4, 2, 4, 2)
        self.setStyleSheet(f"""
            QListWidget {{
                background: {CANVAS};
                border: 1px solid {BG3};
                border-radius: 4px;
            }}
            QListWidget::item {{
                border: 1px solid {BG3};
                border-radius: 3px;
                padding: 2px;
            }}
            QListWidget::item:selected {{
                border: 2px solid {BLUE};
                background: {BG4};
            }}
        """)
        self.currentRowChanged.connect(self._on_row)
        self.hide()

    def _on_row(self, row):
        item = self.item(row)
        if item:
            path = item.data(Qt.ItemDataRole.UserRole)
            cat = item.data(Qt.ItemDataRole.UserRole + 1)
            if path:
                self.clicked_path.emit(path, cat)

    def load_related(self, images: List[RelatedImage]):
        self.clear()
        if not images:
            self.hide()
            return
        self.show()
        for img_info in images:
            if img_info.category == "prompt":
                item = QListWidgetItem("📝 " + img_info.label)
                item.setData(Qt.ItemDataRole.UserRole, img_info.path)
                item.setData(Qt.ItemDataRole.UserRole + 1, img_info.category)
                self.addItem(item)
                continue
            if img_info.category in ("xmp", "bak", "recipe"):
                icons = {"xmp": "📄 XMP", "bak": "📄 BAK", "recipe": "📄 PP3"}
                item = QListWidgetItem(icons.get(img_info.category, "📄"))
                item.setData(Qt.ItemDataRole.UserRole, img_info.path)
                item.setData(Qt.ItemDataRole.UserRole + 1, img_info.category)
                self.addItem(item)
                continue
            try:
                pil_img = Image.open(img_info.path)
                pil_img.thumbnail((70, 70), Image.LANCZOS)
                pixmap = _pil_to_qpixmap(pil_img)
                item = QListWidgetItem(QIcon(pixmap), img_info.label)
            except Exception:
                item = QListWidgetItem("🖼 " + img_info.label)
            item.setData(Qt.ItemDataRole.UserRole, img_info.path)
            item.setData(Qt.ItemDataRole.UserRole + 1, img_info.category)
            item.setToolTip(f"{img_info.label}\n{img_info.path}")
            self.addItem(item)


# ═══════════════════════════════════════════════════════════════════════════
# Collapsible Section — hidden when no data
# ═══════════════════════════════════════════════════════════════════════════

# ═══════════════════════════════════════════════════════════════════════════
# Prompt Unit — prepend instruction + Florence caption as ONE selectable unit
#
# Post-generation, the Caption section becomes ONE read-only text block:
#   [small-font prepend instruction]
#   ───────────── subtle line ─────────────
#   [Florence prompt]
# Because it's a single QTextEdit, the mouse can select across the divider —
# the whole unit (prepend + blank line + caption) is C+V-able as one piece.
# DOUBLE-click a part switches that part to an editor; click-off (focus out)
# sets the value. Non-persistent — feeds the local generator (caption) and
# the Runware API call (prepend = instruction + caption) respectively.
# ═══════════════════════════════════════════════════════════════════════════

DEFAULT_PREPEND = (
    "Using the caption made of the original photograph and edge maps of the "
    "attached image, maintaining its aspect ratio; regenerate image to the "
    "highest quality."
)


class _CommitTextEdit(QTextEdit):
    """QTextEdit that commits on focus-out (click-off to set)."""
    committed = pyqtSignal()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.committed.emit()


class _UnitView(QTextEdit):
    """Read-only combined view. Double-click → edit request for the part
    under the cursor. Copy always yields plain text of the selection; with
    no selection, Ctrl+C copies the entire unit."""
    edit_requested = pyqtSignal(str)      # "prepend" | "caption"
    copy_unit = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Minimum)
        self.document().documentLayout().documentSizeChanged.connect(
            lambda sz: self.setFixedHeight(int(sz.height()) + 12))

    def mouseDoubleClickEvent(self, event):
        cur = self.cursorForPosition(event.position().toPoint())
        part = cur.block().userState()
        self.edit_requested.emit("prepend" if part == 1 else "caption")

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy) and \
                not self.textCursor().hasSelection():
            self.copy_unit.emit()
            return
        super().keyPressEvent(event)


class PromptUnit(QWidget):
    """Prepend + caption block: one selectable unit, double-click to edit."""

    changed = pyqtSignal()   # any part committed

    def __init__(self, parent=None):
        super().__init__(parent)
        self._prepend = DEFAULT_PREPEND
        self._caption = ""
        self._caption_html: Optional[str] = None
        self._post_gen = False     # has at least 1 generation

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        # combined read-only display — the C+V unit
        self._view = _UnitView()
        self._view.setStyleSheet(
            f"QTextEdit {{ background: {BG2}; border-radius: 3px; "
            f"padding: 2px; font-family: 'Segoe UI'; "
            f"selection-background-color: {BLUE}; selection-color: {BG}; }}")
        self._view.setToolTip(
            "Double-click the instruction or the prompt to edit "
            "(non-persistent) — click off to set. Select across both to "
            "copy as one unit; Ctrl+C with no selection copies everything.")
        self._view.edit_requested.connect(self._on_edit_requested)
        self._view.copy_unit.connect(
            lambda: QApplication.clipboard().setText(self.unit_text()))
        lay.addWidget(self._view)

        # prepend editor (hidden until double-click)
        self._prep_edit = _CommitTextEdit()
        self._prep_edit.setStyleSheet(
            f"QTextEdit {{ background: {BG3}; color: {FG}; font-size: 9px; "
            f"border: 1px solid {BLUE}; border-radius: 3px; padding: 4px; }}")
        self._prep_edit.setMaximumHeight(72)
        self._prep_edit.committed.connect(lambda: self._commit("prepend"))
        self._prep_edit.hide()
        lay.addWidget(self._prep_edit)

        # caption editor (hidden until double-click)
        self._cap_edit = _CommitTextEdit()
        self._cap_edit.setStyleSheet(
            f"QTextEdit {{ background: {BG3}; color: {ORANGE}; "
            f"font-size: 11px; border: 1px solid {BLUE}; "
            f"border-radius: 3px; padding: 4px; }}")
        self._cap_edit.setMaximumHeight(120)
        self._cap_edit.committed.connect(lambda: self._commit("caption"))
        self._cap_edit.hide()
        lay.addWidget(self._cap_edit)

        self._render()

    # ── rendering ────────────────────────────────────────────────────────
    @staticmethod
    def _esc(t: str) -> str:
        return (t.replace("&", "&amp;").replace("<", "&lt;")
                 .replace(">", "&gt;"))

    def _render(self):
        cap_html = (self._caption_html
                    if self._caption_html is not None
                    else self._esc(self._caption or "—"))
        if self._post_gen:
            html = (
                f'<p style="color:{FG_DIM}; font-size:9px; margin:2px 2px;">'
                f'{self._esc(self._prepend)}</p>'
                f'<hr style="border:none; height:1px; '
                f'background-color:{BG4}; margin:3px 14px;">'
                f'<p style="color:{ORANGE}; font-size:11px; margin:2px 2px;">'
                f'{cap_html}</p>'
            )
        else:
            html = (
                f'<p style="color:{ORANGE}; font-size:11px; margin:2px 2px;">'
                f'{cap_html}</p>'
            )
        self._view.setHtml(html)
        # Tag blocks so double-click knows which part it landed on:
        # userState 1 = prepend, 2 = caption.
        doc = self._view.document()
        seen_hr = not self._post_gen
        block = doc.begin()
        while block.isValid():
            txt = block.text()
            if self._post_gen and not seen_hr and not txt.strip():
                seen_hr = True       # the <hr> renders as an empty block
                block.setUserState(0)
            else:
                block.setUserState(2 if seen_hr else 1)
            block = block.next()

    # ── state ────────────────────────────────────────────────────────────
    def set_caption(self, plain: str, html: Optional[str] = None):
        """plain = working caption text; html = highlighted display copy."""
        self._caption = plain or ""
        self._caption_html = html
        self._render()

    def set_prepend(self, text: str):
        self._prepend = text or DEFAULT_PREPEND
        self._render()

    def set_post_gen(self, post: bool):
        """Pre-gen: caption only (always the original Florence caption).
        Post-gen (1st generation happened): prepend appears above with the
        subtle divider — the unit effect."""
        if post != self._post_gen:
            self._post_gen = post
            if not post:
                self._prep_edit.hide()
                self._cap_edit.hide()
            self._render()

    @property
    def prepend_text(self) -> str:
        return self._prepend

    @property
    def caption_text(self) -> str:
        return self._caption

    def unit_text(self) -> str:
        """The C+V unit: prepend, one empty line, florence prompt."""
        if self._post_gen:
            return f"{self._prepend}\n\n{self._caption}"
        return self._caption

    # ── editing (double-click → edit, click-off → set) ──────────────────
    def _on_edit_requested(self, which: str):
        # Caption editable only on generations 2+ (post-gen). The 1st one is
        # always exactly what the caption is. Prepend only exists post-gen.
        if not self._post_gen:
            return
        if which == "prepend":
            self._prep_edit.setPlainText(self._prepend)
            self._prep_edit.show()
            self._prep_edit.setFocus()
        else:
            self._cap_edit.setPlainText(self._caption)
            self._cap_edit.show()
            self._cap_edit.setFocus()

    def _commit(self, which: str):
        if which == "prepend":
            if self._prep_edit.isVisible():
                txt = self._prep_edit.toPlainText().strip()
                self._prepend = txt or DEFAULT_PREPEND
                self._prep_edit.hide()
        else:
            if self._cap_edit.isVisible():
                txt = self._cap_edit.toPlainText().strip()
                if txt:
                    self._caption = txt
                    self._caption_html = None   # show edited plain text
                self._cap_edit.hide()
        self._render()
        self.changed.emit()


class CollapsibleSection(QWidget):
    def __init__(self, title: str, parent=None, collapsed: bool = False):
        super().__init__(parent)
        self._title = title
        self._collapsed = collapsed

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._header = QPushButton(f"{'▶' if collapsed else '▼'} {title}")
        self._header.setFlat(True)
        self._header.setStyleSheet(f"""
            QPushButton {{
                text-align: left;
                padding: 6px 8px;
                color: {BLUE};
                background: {BG2};
                border: none;
                border-bottom: 1px solid {BG3};
                font-weight: bold;
                font-size: 11px;
            }}
            QPushButton:hover {{ background: {BG3}; }}
        """)
        self._header.clicked.connect(self._toggle)
        layout.addWidget(self._header)

        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(8, 4, 8, 4)
        self._body_layout.setSpacing(3)
        layout.addWidget(self._body)

        if collapsed:
            self._body.hide()

    def _toggle(self):
        self._collapsed = not self._collapsed
        arrow = '▶' if self._collapsed else '▼'
        self._header.setText(f"{arrow} {self._title}")
        self._body.setVisible(not self._collapsed)

    @property
    def body_layout(self) -> QVBoxLayout:
        return self._body_layout

    def set_has_data(self, has_data: bool):
        if has_data:
            self.show()
        else:
            self.hide()


# ═══════════════════════════════════════════════════════════════════════════
# Main Window
# ═══════════════════════════════════════════════════════════════════════════

class ViewerWindow(QMainWindow):
    def __init__(self, working_dir: str):
        super().__init__()
        self.working_dir = os.path.abspath(working_dir)
        self.setWindowTitle(f"{APP_TITLE} — {os.path.basename(self.working_dir)}")
        self.setGeometry(50, 50, 1500, 900)
        self.setMinimumSize(1100, 700)
        self.setStyleSheet(_master_sheet())

        # State
        self.db: Optional[ViewerDB] = None
        self._all_file_list: List[FileRow] = []
        self._base_list: List[FileRow] = []
        self._display_items: List[FileRow] = []
        self.current_index: int = -1
        self.current_details: Optional[FileRow] = None
        self.current_related: List[RelatedImage] = []
        self._view_mode: str = "preview"
        self._desc_mode: bool = True       # Description toggle default ON
        self._marquee_row: int = -1        # tree row under marquee scroll
        self._search_query: str = ""
        self._search_side: str = "label"   # 'label' (green ◀) | 'caption' (blue ▶)
        self._sort_before_search: str = "All Database"
        self._caption_map: Optional[Dict[int, str]] = None
        self._marquee_offset: int = 0
        self._load_gen: int = 0

        # Edited / masks tracking
        self._edited_stems: Set[str] = set()
        self._masked_stems: Set[str] = set()
        self._select_folder_stems: Set[str] = set()
        self._select_folder_order: Dict[str, int] = {}
        self._edited_only: bool = False

        # Burst expansion state
        self._burst_parent_stem: Optional[str] = None
        self._burst_items: List[FileRow] = []

        # Flash animation state (gen/safeguard row pulse)
        self._flash = _FlashState()

        # Signals
        self._sig = _Signals()
        self._sig.status.connect(lambda m: self.statusBar().showMessage(m, 5000))
        self._sig.files_ready.connect(self._on_files)
        self._sig.details_ready.connect(self._on_details)
        self._sig.related_ready.connect(self._on_related)
        self._sig.gen_done.connect(self._on_gen_done)
        self._sig.gen_flash.connect(self._on_gen_flash)
        self._sig.gen_error.connect(lambda m: self._log(f"Queue error: {m}"))
        self._sig.safeguard_done.connect(self._on_safeguard_done)

        # Hesitancy parser
        self.hesitancy = HesitancyParser(self.working_dir)

        # Generation — lazy. Only caches created now.
        self.gen_cache = GenerationCache(self.working_dir)
        self.regens_cache = RegensCache(self.working_dir)
        self.generator: Optional[ImageGenerator] = None
        self.gen_queue: Optional[GenerationQueue] = None
        self._gen_initialized: bool = False
        self._next_seed: int = DEFAULT_SEED

        # Build UI — top bar removed; controls nest at the bottom of the
        # left panel (where the 15/1555 counter lives).
        self._build_central()
        self._build_left_dock()
        self._build_right_dock()
        self._build_statusbar()
        self._bind_keys()

        # Keyword cache: file_id → keywords (Description tree-label mode)
        self._keyword_cache: Dict[int, str] = {}
        # Non-persistent per-stem prompt edits (generations 2+)
        self._caption_overrides: Dict[str, str] = {}
        self._prepend_overrides: Dict[str, str] = {}

        # Apply Description default (setChecked above ran before connect)
        self._on_desc_toggled(self._desc_btn.isChecked())
        # Edited-only visibility matches the default sort
        self._edited_cb.setVisible(
            self._sort_combo.currentText() == "Edited First")
        self._sig.keywords_ready.connect(self._on_keywords_ready)
        self._sig.keywords_batch.connect(self._on_keywords_batch)

        # Open databases
        self._open_db()

        # Status timer
        self._status_timer = QTimer()
        self._status_timer.timeout.connect(self._poll_log)
        self._status_timer.start(50)

    # ── Logging ──────────────────────────────────────────────────────────

    _log_queue: list = []

    def _log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self._log_queue.append(f"[{ts}] {msg}")

    def _poll_log(self):
        while self._log_queue:
            msg = self._log_queue.pop(0)
            self.statusBar().showMessage(msg, 5000)

    # ── Central Widget ───────────────────────────────────────────────────

    def _build_central(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Edge status label — shows "Edges not mapped" when no edge data
        self._edge_status = QLabel("")
        self._edge_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._edge_status.setStyleSheet(
            f"color: {FG_DIM}; font-size: 10px; padding: 2px; background: {BG2}; "
            f"border-radius: 3px;")
        self._edge_status.setFixedHeight(20)
        self._edge_status.hide()
        layout.addWidget(self._edge_status)

        self._canvas = QLabel()
        self._canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._canvas.setStyleSheet(f"""
            QLabel {{
                background: {CANVAS};
                border: 1px solid {BG3};
                border-radius: 4px;
            }}
        """)
        self._canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._canvas.setMinimumSize(400, 300)
        layout.addWidget(self._canvas, stretch=1)

        # Trapezoid Generate/Regen — overlaid on canvas top, slight protrusion
        self._trap = TrapezoidGenButton(self._canvas)
        self._trap.generate_clicked.connect(self._do_generate)
        self._trap.regen_clicked.connect(self._do_regenerate)
        self._trap.safeguard_clicked.connect(self._do_safeguard)
        self._trap.hide()
        self._canvas.installEventFilter(self)

        # Related images strip (hidden when empty)
        self._strip = ImageStrip()
        self._strip.clicked_path.connect(self._on_strip_click)
        layout.addWidget(self._strip)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_canvas", None) and \
                event.type() in (event.Type.Resize, event.Type.Show):
            self._position_trap()
        # Description-mode marquee: words static unless the row is BOTH
        # selected and under the mouse → then infinite scroll.
        if hasattr(self, "_tree") and obj is self._tree.viewport():
            if event.type() == event.Type.MouseButtonPress and \
                    event.button() == Qt.MouseButton.LeftButton:
                # Block rubber-band selection: if the press is on empty
                # viewport space (no item), consume the event so only
                # Shift/Ctrl can build a multi-selection (no drag-select).
                item = self._tree.itemAt(event.position().toPoint())
                if item is None:
                    return True
                if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    # Robust Ctrl non-contiguous toggle. Handling it here avoids
                    # QTreeWidget's current-item path clearing the selection on
                    # some PyQt6 builds/styles.
                    was_selected = item.isSelected()
                    self._tree.setCurrentItem(
                        item, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
                    item.setSelected(not was_selected)
                    idx = self._tree.indexOfTopLevelItem(item)
                    if 0 <= idx < len(self._display_items):
                        self._load_details_for_index(idx)
                    self._on_tree_selection_changed()
                    return True
            if event.type() == event.Type.MouseMove and \
                    (event.buttons() & Qt.MouseButton.LeftButton) and \
                    not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier |
                                              Qt.KeyboardModifier.ShiftModifier)):
                # ExtendedSelection is needed for Ctrl non-contiguous + Shift
                # range select, but its default left-drag behaviour rubber-band
                # selects many rows. Consume unmodified drag-move events so a
                # plain drag cannot accidentally enter Safeguard mode.
                return True
            if event.type() == event.Type.MouseMove and self._desc_mode:
                item = self._tree.itemAt(event.position().toPoint())
                row = self._tree.indexOfTopLevelItem(item) if item else -1
                # Any hovered row scrolls — including when one row is
                # selected and the mouse moves over a different one.
                if row >= 0:
                    self._start_tree_marquee(row)
                else:
                    self._stop_tree_marquee()
            elif event.type() == event.Type.Leave:
                self._stop_tree_marquee()
        return super().eventFilter(obj, event)

    def _position_trap(self):
        if not hasattr(self, "_trap"):
            return
        x = max(0, (self._canvas.width() - self._trap.width()) // 2)
        self._trap.move(x, 0)   # protrudes from the canvas top edge
        self._trap.raise_()

    def _on_desc_toggled(self, checked: bool):
        """Description toggle.

        ON  → left tree shows burst-keyword wordbags instead of NEF names
              (static; selected row + mouseover = full-width marquee).
              No tab headers: there is no effective tabbing in this mode —
              the header row plus Score/✓ columns are hidden, the wordbag
              owns the entire width of the left tab.
        OFF → file list as before, but the first column header is "Photo"
              (not "File"); Score and ✓ columns return.
        The right info panel is NEVER hidden by this toggle.
        """
        self._desc_mode = checked
        hdr = self._tree.header()
        if checked:
            # no effective tabs: header row gone, Score gone; the ⚡/☁
            # lightning column stays pinned on the right side at its slim
            # pre-existing width. stretchLastSection must be OFF here or the
            # hidden Score column's space gets dumped onto the ⚡ column.
            self._tree.setHeaderHidden(True)
            self._tree.setColumnHidden(1, True)   # Score
            self._tree.setColumnHidden(2, False)  # ⚡ stays on the right
            hdr.setStretchLastSection(False)
            hdr.setMinimumSectionSize(25)
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            hdr.resizeSection(2, 25)
            self._start_keyword_batch()
        else:
            self._tree.setHeaderHidden(False)
            self._tree.setColumnHidden(1, False)
            self._tree.setColumnHidden(2, False)
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            hdr.setStretchLastSection(True)
            self._tree.setColumnWidth(0, 150)
            self._tree.setColumnWidth(1, 55)
            self._tree.setColumnWidth(2, 25)
            self._stop_tree_marquee()
        self._refresh_tree_labels()

    # ── Left Dock (sort + filter + tree) ─────────────────────────────────

    def _build_left_dock(self):
        dock = QDockWidget("Database", self)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        dock.setFixedWidth(290)
        dock.setTitleBarWidget(QWidget())
        dock.setStyleSheet(f"QDockWidget {{ color: {FG}; }}")

        container = QWidget()
        vlay = QVBoxLayout(container)
        vlay.setContentsMargins(4, 4, 4, 4)
        vlay.setSpacing(4)

        # Sort combo — back exactly where it was
        sort_row = QHBoxLayout()
        sort_lbl = QLabel("Sort:")
        sort_lbl.setStyleSheet(f"color: {FG_DIM}; font-size: 10px;")
        sort_lbl.setFixedWidth(32)
        self._sort_combo = QComboBox()
        self._sort_combo.addItems([
            "All Database", "Selected Only", "Edited First", "Capture Time",
            "Score ↓", "File Name", "Preview Available", "Masks Available",
        ])
        # Default requested behaviour: start in select/-only mode every time,
        # while keeping All Database available as the first dropdown entry.
        self._sort_combo.setCurrentText("Selected Only")
        self._sort_combo.setFixedWidth(150)
        self._sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        sort_row.addWidget(sort_lbl)
        sort_row.addWidget(self._sort_combo)
        sort_row.addStretch()
        vlay.addLayout(sort_row)

        # Edited-only checkbox — only visible when sorting by Edited First
        self._edited_cb = QCheckBox("Edited only")
        self._edited_cb.setStyleSheet(f"color: {ORANGE}; font-size: 10px;")
        self._edited_cb.toggled.connect(self._on_edited_only_changed)
        vlay.addWidget(self._edited_cb)

        # ── Search row ───────────────────────────────────────────────────
        # green side-arrow on the LEFT → searches the wordbag (labels);
        # blue side-arrow on the RIGHT → searches the captions.
        # Toggleable between each other; live search from 2 characters.
        search_row = QHBoxLayout()
        search_row.setSpacing(2)

        self._search_left = QPushButton("◀")
        self._search_left.setCheckable(True)
        self._search_left.setChecked(True)      # wordbag is default
        self._search_left.setFixedWidth(24)
        self._search_left.setToolTip("Search Label")
        self._search_left.setStyleSheet(f"""
            QPushButton {{
                background: {BG3}; color: {FG_DIM};
                border: 1px solid {BG4}; border-radius: 4px;
                padding: 3px 0; font-weight: bold; font-size: 11px;
            }}
            QPushButton:checked {{
                background: {BG_OK}; color: {GREEN};
                border: 1px solid {GREEN};
            }}
            QPushButton:hover {{ background: {BG4}; }}
        """)
        self._search_left.clicked.connect(
            lambda: self._set_search_side("label"))
        search_row.addWidget(self._search_left)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search Label…")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setStyleSheet(f"""
            QLineEdit {{
                background: {BG3}; color: {FG};
                border: 1px solid {BG2}; border-radius: 4px;
                padding: 3px 8px; font-size: 11px;
            }}
        """)
        self._search_edit.textChanged.connect(self._on_search_changed)
        search_row.addWidget(self._search_edit, stretch=1)

        self._search_right = QPushButton("▶")
        self._search_right.setCheckable(True)
        self._search_right.setFixedWidth(24)
        self._search_right.setToolTip("Search Caption")
        self._search_right.setStyleSheet(f"""
            QPushButton {{
                background: {BG3}; color: {FG_DIM};
                border: 1px solid {BG4}; border-radius: 4px;
                padding: 3px 0; font-weight: bold; font-size: 11px;
            }}
            QPushButton:checked {{
                background: #20283a; color: {BLUE};
                border: 1px solid {BLUE};
            }}
            QPushButton:hover {{ background: {BG4}; }}
        """)
        self._search_right.clicked.connect(
            lambda: self._set_search_side("caption"))
        search_row.addWidget(self._search_right)

        vlay.addLayout(search_row)

        # Tree
        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Photo", "Score", "✓"])
        self._tree.setColumnWidth(0, 150)
        self._tree.setColumnWidth(1, 55)
        self._tree.setColumnWidth(2, 25)
        self._tree.setRootIsDecorated(False)
        self._tree.setAlternatingRowColors(True)
        self._tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tree.setStyleSheet(f"""
            QTreeWidget {{
                background: {BG2};
                alternate-background-color: {BG3};
                color: {FG};
                border: 1px solid {BG3};
                border-radius: 4px;
                font-size: 11px;
            }}
            QTreeWidget::item {{
                padding: 2px;
                border-bottom: 1px solid {BG3};
            }}
            QTreeWidget::item:selected {{
                background: {BG4};
                color: {FG};
            }}
            QHeaderView::section {{
                background: {BG3};
                color: {FG};
                border: none;
                padding: 4px;
                font-size: 10px;
            }}
        """)
        self._tree.currentItemChanged.connect(self._on_tree_select)
        self._tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        # Mouse tracking for Description-mode marquee (hover row detection)
        self._tree.setMouseTracking(True)
        self._tree.viewport().installEventFilter(self)
        # Search-hit highlighter (green for label hits) + flash delegate
        self._hl_delegate = HighlightDelegate(self._tree)
        self._flash_delegate = _FlashTreeDelegate(
            self._tree, self._flash, self._hl_delegate)
        self._tree.setItemDelegateForColumn(0, self._flash_delegate)
        vlay.addWidget(self._tree, stretch=1)

        # ── Bottom row of the left panel — where 15/1555 lives ──────────
        #    [15 / 1555] [HED.png] [Description] [🔄 View]
        btn_style = f"""
            QPushButton {{
                background: {BG3}; color: {FG};
                border: 1px solid {BG4}; border-radius: 4px;
                padding: 3px 8px; font-weight: bold; font-size: 10px;
            }}
            QPushButton:hover {{ background: {BG4}; }}
            QPushButton:checked {{
                background: {BG_WARN}; color: {YELLOW};
                border: 1px solid {T_YELLOW_2};
            }}
        """

        nav_row = QHBoxLayout()
        nav_row.setSpacing(4)

        self._nav_label = QLabel("—")
        self._nav_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._nav_label.setStyleSheet(
            f"color: {FG_DIM}; font-size: 10px; padding: 0 2px;")
        nav_row.addWidget(self._nav_label)

        # HED.png — visible only when the file has edge data; shows the
        # edge map AND saves hed/<stem>_hed.png into the working folder.
        self._hed_btn = QPushButton("HED.png")
        self._hed_btn.setToolTip("View edge map + save hed/<stem>_hed.png")
        self._hed_btn.setStyleSheet(btn_style.replace(
            f"color: {FG};", f"color: {CYAN};", 1))
        self._hed_btn.clicked.connect(self._on_hed_click)
        self._hed_btn.setVisible(False)
        nav_row.addWidget(self._hed_btn)

        self._desc_btn = QPushButton("Description")
        self._desc_btn.setCheckable(True)
        self._desc_btn.setChecked(True)
        self._desc_btn.setToolTip(
            "ON: file list shows burst keywords (hover selected row = "
            "infinite scroll). OFF: file names.")
        self._desc_btn.setStyleSheet(btn_style)
        self._desc_btn.toggled.connect(self._on_desc_toggled)
        nav_row.addWidget(self._desc_btn)

        self._view_btn = QPushButton("🔄 View")
        self._view_btn.setToolTip("Cycle preview / generated / edge (Space)")
        self._view_btn.setStyleSheet(btn_style)
        self._view_btn.clicked.connect(self._cycle_view)
        nav_row.addWidget(self._view_btn)

        vlay.addLayout(nav_row)

        dock.setWidget(container)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)

    # ── Right Dock (Info — no title bar) ─────────────────────────────────

    def _build_right_dock(self):
        dock = QDockWidget("Info", self)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        dock.setMinimumWidth(310)
        dock.setMaximumWidth(400)
        dock.setTitleBarWidget(QWidget())
        dock.setStyleSheet(f"QDockWidget {{ color: {FG}; }}")

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)

        panel = QWidget()
        self._right_layout = QVBoxLayout(panel)
        self._right_layout.setContentsMargins(4, 4, 4, 4)
        self._right_layout.setSpacing(6)
        self._right_layout.addStretch()

        lbl_style = f"color: {FG}; font-size: 11px; padding: 1px 4px;"

        # File Info (no SHA256)
        self._sec_info = CollapsibleSection("File Info", collapsed=False)
        self._info_labels: Dict[str, QLabel] = {}
        for key in ["file", "camera", "settings", "time", "burst"]:
            lbl = QLabel("—")
            lbl.setWordWrap(True)
            lbl.setStyleSheet(lbl_style)
            self._info_labels[key] = lbl
            self._sec_info.body_layout.addWidget(lbl)
        # RAW/JPEG source buttons live with File Info (near the Burst line),
        # not in the left navigation row. Icons are embedded SVG assets.
        src_row = QHBoxLayout()
        src_row.setContentsMargins(4, 0, 4, 2)
        src_row.setSpacing(6)
        self._raw_btn = QPushButton("")
        self._raw_btn.setIcon(_svg_icon("raw"))
        self._raw_btn.setIconSize(QSize(42, 22))
        self._raw_btn.setToolTip("Open matching RAW from raws/")
        self._raw_btn.clicked.connect(lambda: self._open_current_source("raw"))
        self._raw_btn.setVisible(False)
        self._jpg_btn = QPushButton("")
        self._jpg_btn.setIcon(_svg_icon("jpeg"))
        self._jpg_btn.setIconSize(QSize(42, 22))
        self._jpg_btn.setToolTip("Open matching JPEG from select/")
        self._jpg_btn.clicked.connect(lambda: self._open_current_source("jpeg"))
        self._jpg_btn.setVisible(False)
        self._edited_btn = QPushButton("Edited")
        self._edited_btn.setIcon(_svg_icon("edited"))
        self._edited_btn.setIconSize(QSize(42, 22))
        self._edited_btn.setToolTip("Open matching edited output from edits/output/")
        self._edited_btn.clicked.connect(lambda: self._open_current_source("edited"))
        self._edited_btn.setVisible(False)
        for b in (self._raw_btn, self._jpg_btn, self._edited_btn):
            b.setStyleSheet(f"""
                QPushButton {{ background: {BG3}; color: {FG};
                    border: 1px solid {BG4}; border-radius: 4px;
                    padding: 2px 6px; font-size: 10px; font-weight: bold; }}
                QPushButton:hover {{ background: {BG4}; }}
            """)
            src_row.addWidget(b)
        self._edited_btn.setStyleSheet(f"""
            QPushButton {{ background: #071626; color: #38bdf8;
                border: 1px solid #38bdf8; border-radius: 4px;
                padding: 2px 8px; font-size: 10px; font-weight: bold; }}
            QPushButton:hover {{ background: #10233d; }}
        """)
        src_row.addStretch()
        self._sec_info.body_layout.addLayout(src_row)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_info)

        # Scores
        self._sec_scores = CollapsibleSection("AI Scores", collapsed=False)
        self._score_bars: Dict[str, ScoreBar] = {}
        for ch in BAR_CHANNELS:
            bar = ScoreBar(ch)
            self._score_bars[ch] = bar
            self._sec_scores.body_layout.addWidget(bar)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_scores)

        # Caption — selectable unit (prepend + divider + prompt post-gen)
        self._sec_caption = CollapsibleSection("Caption", collapsed=False)
        self._prompt_unit = PromptUnit()
        self._prompt_unit.changed.connect(self._on_prompt_unit_changed)
        self._sec_caption.body_layout.addWidget(self._prompt_unit)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_caption)

        # Edit Info
        self._sec_edit = CollapsibleSection("Edit Info", collapsed=True)
        self._edit_labels: Dict[str, QLabel] = {}
        for key in ["status", "rating", "output", "notes", "started", "completed"]:
            lbl = QLabel("—")
            lbl.setWordWrap(True)
            lbl.setStyleSheet(lbl_style)
            self._edit_labels[key] = lbl
            self._sec_edit.body_layout.addWidget(lbl)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_edit)

        # Mask Prompts
        self._sec_masks = CollapsibleSection("Mask Prompts", collapsed=True)
        self._masks_text = QLabel("—")
        self._masks_text.setWordWrap(True)
        self._masks_text.setStyleSheet(
            f"color: {GREEN}; font-size: 10px; padding: 4px; "
            f"background: {BG2}; border-radius: 3px;")
        self._sec_masks.body_layout.addWidget(self._masks_text)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_masks)

        # XMP
        self._sec_xmp = CollapsibleSection("XMP Sidecar", collapsed=False)
        self._xmp_text = QLabel("—")
        self._xmp_text.setWordWrap(True)
        self._xmp_text.setStyleSheet(
            f"color: {PURPLE}; font-size: 10px; padding: 4px; "
            f"background: {BG2}; border-radius: 3px; font-family: 'Consolas', monospace;")
        self._sec_xmp.body_layout.addWidget(self._xmp_text)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_xmp)

        # PP3 recipe
        self._sec_recipe = CollapsibleSection("Edit Recipe (.pp3)", collapsed=False)
        self._recipe_text = QLabel("—")
        self._recipe_text.setWordWrap(True)
        self._recipe_text.setStyleSheet(
            f"color: {YELLOW}; font-size: 10px; padding: 4px; "
            f"background: {BG2}; border-radius: 3px; font-family: 'Consolas', monospace;")
        self._sec_recipe.body_layout.addWidget(self._recipe_text)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_recipe)

        # Recognition
        self._sec_recog = CollapsibleSection("Vision Recognition", collapsed=True)
        self._recog_text = QLabel("—")
        self._recog_text.setWordWrap(True)
        self._recog_text.setStyleSheet(
            f"color: {FG}; font-size: 10px; padding: 4px; "
            f"background: {BG2}; border-radius: 3px;")
        self._sec_recog.body_layout.addWidget(self._recog_text)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_recog)

        # Generation controls
        self._sec_gen = CollapsibleSection("Generation", collapsed=True)
        self._build_gen_controls(self._sec_gen.body_layout)
        self._right_layout.insertWidget(self._right_layout.count() - 1, self._sec_gen)

        scroll.setWidget(panel)
        dock.setWidget(scroll)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self._right_dock = dock

    def _build_gen_controls(self, layout):
        style = f"""
            QLabel {{ color: {FG}; font-size: 10px; }}
            QSlider {{ min-height: 16px; }}
            QSpinBox, QLineEdit, QComboBox {{
                background: {BG3}; color: {FG};
                border: 1px solid {BG2}; border-radius: 3px;
                padding: 2px 4px; font-size: 10px;
            }}
            QCheckBox {{ color: {FG}; font-size: 10px; }}
        """

        # CCS
        row = QHBoxLayout()
        lbl = QLabel("CCS"); lbl.setFixedWidth(35)
        self._ccs_slider = QSlider(Qt.Orientation.Horizontal)
        self._ccs_slider.setRange(50, 150)
        self._ccs_slider.setValue(int(DEFAULT_CCS * 100))
        self._ccs_label = QLabel(f"{DEFAULT_CCS:.2f}"); self._ccs_label.setFixedWidth(35)
        self._ccs_slider.valueChanged.connect(lambda v: self._ccs_label.setText(f"{v/100:.2f}"))
        row.addWidget(lbl); row.addWidget(self._ccs_slider); row.addWidget(self._ccs_label)
        for w in [lbl, self._ccs_slider, self._ccs_label]: w.setStyleSheet(style)
        layout.addLayout(row)

        # CFG
        row = QHBoxLayout()
        lbl = QLabel("CFG"); lbl.setFixedWidth(35)
        self._cfg_slider = QSlider(Qt.Orientation.Horizontal)
        self._cfg_slider.setRange(100, 250)
        self._cfg_slider.setValue(int(DEFAULT_CFG * 100))
        self._cfg_label = QLabel(f"{DEFAULT_CFG:.2f}"); self._cfg_label.setFixedWidth(35)
        self._cfg_slider.valueChanged.connect(lambda v: self._cfg_label.setText(f"{v/100:.2f}"))
        row.addWidget(lbl); row.addWidget(self._cfg_slider); row.addWidget(self._cfg_label)
        for w in [lbl, self._cfg_slider, self._cfg_label]: w.setStyleSheet(style)
        layout.addLayout(row)

        # Steps
        row = QHBoxLayout()
        lbl = QLabel("Steps"); lbl.setFixedWidth(35)
        self._steps_spin = QSpinBox()
        self._steps_spin.setRange(4, 20)
        self._steps_spin.setValue(DEFAULT_STEPS)
        row.addWidget(lbl); row.addWidget(self._steps_spin); row.addStretch()
        for w in [lbl, self._steps_spin]: w.setStyleSheet(style)
        layout.addLayout(row)

        # Seed — Random is the default
        row = QHBoxLayout()
        lbl = QLabel("Seed"); lbl.setFixedWidth(35)
        self._seed_edit = QLineEdit(str(DEFAULT_SEED))
        self._seed_edit.setFixedWidth(80)
        self._rand_seed = QCheckBox("Random")
        self._rand_seed.setChecked(True)
        row.addWidget(lbl); row.addWidget(self._seed_edit); row.addWidget(self._rand_seed)
        for w in [lbl, self._seed_edit, self._rand_seed]: w.setStyleSheet(style)
        layout.addLayout(row)

        # (Preset buttons removed from the panel — keys 1–5 still apply them.)

        # Negative prompt
        row = QHBoxLayout()
        lbl = QLabel("Neg"); lbl.setFixedWidth(35)
        self._neg_edit = QLineEdit(DEFAULT_NEGATIVE_PROMPT)
        row.addWidget(lbl); row.addWidget(self._neg_edit)
        for w in [lbl, self._neg_edit]: w.setStyleSheet(style)
        layout.addLayout(row)

        # Version label (local diffusion count + regen count)
        self._gen_ver_label = QLabel("")
        self._gen_ver_label.setStyleSheet(f"color: {FG_DIM}; font-size: 9px;")
        layout.addWidget(self._gen_ver_label)
        # Runware sub-section removed: the prompt lives in the Caption unit,
        # and key status is no longer surfaced in the panel.

    # ── Status Bar ───────────────────────────────────────────────────────

    def _build_statusbar(self):
        pass  # Minimal — just transient messages

    # ── Key Bindings ─────────────────────────────────────────────────────

    def _bind_keys(self):
        from PyQt6.QtGui import QShortcut
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, self._nav_prev)
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, self._nav_next)
        QShortcut(QKeySequence(Qt.Key.Key_Home), self, lambda: self._nav_goto(0))
        QShortcut(QKeySequence(Qt.Key.Key_End), self,
                  lambda: self._nav_goto(len(self._display_items) - 1))
        QShortcut(QKeySequence(Qt.Key.Key_G), self, self._do_generate)
        QShortcut(QKeySequence(Qt.Key.Key_R), self, self._do_regenerate)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._cycle_view)
        # Enter key triggers regenerate
        QShortcut(QKeySequence(Qt.Key.Key_Return), self, self._do_regenerate)
        QShortcut(QKeySequence("Ctrl+U"), self, self._unload_generator)
        QShortcut(QKeySequence("Ctrl+Q"), self, self.close)
        for i in range(5):
            QShortcut(QKeySequence(str(i + 1)), self,
                      lambda checked=False, idx=i: self._apply_preset(idx))

    # ════════════════════════════════════════════════════════════════════
    # Database Operations
    # ════════════════════════════════════════════════════════════════════

    def _open_db(self):
        self._load_gen += 1
        gen = self._load_gen

        def worker():
            db = ViewerDB(self.working_dir)
            if gen != self._load_gen:
                db.close()
                return
            self.db = db
            self._edited_stems = db.get_edited_stems()
            self._masked_stems = db.get_masked_stems()
            items = db.get_file_list()
            self._all_file_list = items
            self._refresh_select_cache()
            items = self._apply_filter()
            items = self._apply_sort(items)
            if gen == self._load_gen:
                self._sig.files_ready.emit(items)

        threading.Thread(target=worker, daemon=True).start()

    # ════════════════════════════════════════════════════════════════════
    # Sort & Filter
    # ════════════════════════════════════════════════════════════════════

    def _apply_sort(self, items: List[FileRow]) -> List[FileRow]:
        items = list(items)
        mode = self._sort_combo.currentText() if hasattr(self, '_sort_combo') else "Selected Only"
        if mode in ("Search Label", "Search Caption"):
            # while searching, keep ordering by the sort we had before
            mode = self._sort_before_search

        if mode == "Selected Only":
            items.sort(key=lambda f: (
                self._select_folder_order.get(f.stem, 10**9),
                f.capture_time or "", f.file_name or ""))
        elif mode == "All Database":
            items.sort(key=lambda f: (f.capture_time or "", f.file_name or ""))
        elif mode == "Edited First":
            items.sort(key=lambda f: (
                0 if f.stem in self._edited_stems else 1,
                f.capture_time or ""))
        elif mode == "Capture Time":
            items.sort(key=lambda f: f.capture_time or "")
        elif mode == "Score ↓":
            items.sort(key=lambda f: (
                0 if f.score_overall is not None else 1,
                -(f.score_overall or 0)))
        elif mode == "File Name":
            items.sort(key=lambda f: f.file_name or "")
        elif mode == "Preview Available":
            items.sort(key=lambda f: (
                0 if f.preview_path else 1,
                f.capture_time or ""))
        elif mode == "Masks Available":
            items.sort(key=lambda f: (
                0 if f.stem in self._masked_stems else 1,
                f.capture_time or ""))
        return items

    def _apply_filter(self) -> List[FileRow]:
        mode = self._sort_combo.currentText() if hasattr(self, '_sort_combo') else "Selected Only"
        if mode in ("Search Label", "Search Caption"):
            mode = self._sort_before_search

        # Re-scan select/ on refresh so dropping/removing JPEGs updates the
        # default Selected Only view without restarting the app.
        self._refresh_select_cache()

        if mode == "Selected Only":
            items = [f for f in self._all_file_list
                     if f.stem in self._select_folder_stems]
        elif self._edited_only:
            items = [f for f in self._all_file_list if f.stem in self._edited_stems]
        else:
            items = list(self._all_file_list)
        items = self._apply_search(items)
        return items

    def _apply_search(self, items: List[FileRow]) -> List[FileRow]:
        """Live search filter: reduces items to matches only.

        side='label'   → match against burst-keyword wordbags (green/left)
        side='caption' → match against the raw Florence captions (blue/right)
        All space-separated terms must match (AND)."""
        query = self._search_query
        if len(query) < 2:
            return items
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return items
        out = []
        if self._search_side == "label":
            for f in items:
                hay = (self._keyword_cache.get(f.file_id) or "").lower()
                if hay and all(t in hay for t in terms):
                    out.append(f)
        else:
            cap_map = self._caption_search_map()
            for f in items:
                hay = cap_map.get(f.file_id, "")
                if hay and all(t in hay for t in terms):
                    out.append(f)
        return out

    def _caption_search_map(self) -> Dict[int, str]:
        """Lowercased caption per file_id, built once from one DB query."""
        if self._caption_map is None:
            m: Dict[int, str] = {}
            if self.db:
                try:
                    for r in self.db.get_caption_rows():
                        m[r["file_id"]] = (r["caption"] or "").lower()
                except Exception:
                    pass
            self._caption_map = m
        return self._caption_map

    def _refresh_files(self):
        if not self.db:
            return
        self._load_gen += 1
        gen = self._load_gen

        def worker():
            items = self._apply_filter()
            items = self._apply_sort(items)
            if gen == self._load_gen:
                self._sig.files_ready.emit(items)

        threading.Thread(target=worker, daemon=True).start()

    def _on_edited_only_changed(self, checked: bool):
        self._edited_only = checked
        self._burst_parent_stem = None
        self._burst_items = []
        self._refresh_files()

    def _on_sort_changed(self):
        cur = self._sort_combo.currentText()
        if cur in ("Search Label", "Search Caption"):
            return   # programmatic pseudo-entry switch — not a user sort
        # Moving to a different dropdown entry clears any active search,
        # keeping the user's newly chosen sort.
        if self._search_query:
            self._search_edit.blockSignals(True)
            self._search_edit.clear()
            self._search_edit.blockSignals(False)
            self._search_query = ""
            combo = self._sort_combo
            combo.blockSignals(True)
            for pseudo in ("Search Label", "Search Caption"):
                j = combo.findText(pseudo)
                if j >= 0:
                    combo.removeItem(j)
            j = combo.findText(cur)
            if j >= 0:
                combo.setCurrentIndex(j)
            combo.blockSignals(False)
        self._sort_before_search = cur
        # "Edited only" appears ONLY when sorting by Edited First
        is_edited_sort = cur == "Edited First"
        self._edited_cb.setVisible(is_edited_sort)
        if not is_edited_sort and self._edited_cb.isChecked():
            self._edited_cb.setChecked(False)   # triggers refresh itself
            return
        self._refresh_files()

    # ── Search (wordbag ◀ green | blue ▶ caption) ───────────────────────

    def _set_search_side(self, side: str):
        """Toggle between the two search sides — exactly one active."""
        self._search_side = side
        self._search_left.setChecked(side == "label")
        self._search_right.setChecked(side == "caption")
        self._search_edit.setPlaceholderText(
            "Search Label…" if side == "label" else "Search Caption…")
        if len(self._search_query) >= 2:
            self._show_search_dropdown_label()
            self._refresh_files()
        self._update_search_highlights()

    def _on_search_changed(self, text: str):
        self._search_query = text.strip()
        if len(self._search_query) >= 2:
            # search kicks in from 2 characters: dropdown becomes the
            # search label and the list reduces to matches only
            if self._search_side == "label":
                self._start_keyword_batch()   # ensure labels exist
            self._show_search_dropdown_label()
            self._refresh_files()
        else:
            # removing the search → back to whichever sort we had
            self._restore_sort_dropdown()
            self._refresh_files()
        self._update_search_highlights()

    def _update_search_highlights(self):
        """Tint search hits: green on labels (left tree), blue in the
        caption panel."""
        active = len(self._search_query) >= 2
        terms = ([t for t in self._search_query.lower().split() if t]
                 if active else [])
        # left tree: green only for label-side search
        if self._search_side == "label" and terms:
            self._hl_delegate.set_terms(terms, GREEN)
        else:
            self._hl_delegate.set_terms([], GREEN)
        self._tree.viewport().update()
        # caption panel: blue only for caption-side search
        if self.current_details:
            self._show_caption(self.current_details)

    def _show_search_dropdown_label(self):
        label = ("Search Label" if self._search_side == "label"
                 else "Search Caption")
        combo = self._sort_combo
        combo.blockSignals(True)
        idx = combo.findText(label)
        if idx < 0:
            # remember the real sort before hijacking the dropdown
            if combo.currentText() not in ("Search Label", "Search Caption"):
                self._sort_before_search = combo.currentText()
            # drop any other search pseudo-entry first
            for other in ("Search Label", "Search Caption"):
                j = combo.findText(other)
                if j >= 0:
                    combo.removeItem(j)
            combo.addItem(label)
            idx = combo.findText(label)
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def _restore_sort_dropdown(self):
        combo = self._sort_combo
        combo.blockSignals(True)
        for pseudo in ("Search Label", "Search Caption"):
            j = combo.findText(pseudo)
            if j >= 0:
                combo.removeItem(j)
        j = combo.findText(self._sort_before_search)
        combo.setCurrentIndex(j if j >= 0 else 0)
        combo.blockSignals(False)
        self._edited_cb.setVisible(
            combo.currentText() == "Edited First")

    # ════════════════════════════════════════════════════════════════════
    # Tree / Display List
    # ════════════════════════════════════════════════════════════════════

    def _on_files(self, items):
        # If "Selected Only" yields nothing (no select/ folder), fall back to
        # All Database so the viewer isn't blank on first open.
        if not items and self._sort_combo.currentText() == "Selected Only":
            self._sort_combo.blockSignals(True)
            self._sort_combo.setCurrentText("All Database")
            self._sort_before_search = "All Database"
            self._sort_combo.blockSignals(False)
            items = self._apply_sort(self._apply_filter())
        self._base_list = items
        self._rebuild_display()
        # Description default ON → kick the background wordbag batch once
        if self._desc_mode:
            self._start_keyword_batch()

    def _rebuild_display(self):
        self._display_items = list(self._base_list)
        if self._edited_only and self._burst_parent_stem and self._burst_items:
            parent_idx = None
            for i, f in enumerate(self._display_items):
                if f.stem == self._burst_parent_stem:
                    parent_idx = i
                    break
            if parent_idx is not None:
                for j, sib in enumerate(self._burst_items):
                    self._display_items.insert(parent_idx + 1 + j, sib)
        self._populate_tree()

    def _safeguard_dir(self) -> str:
        return os.path.join(self.working_dir, "select")

    def _safeguard_backup_dir(self) -> str:
        return os.path.join(self.working_dir, "select", "backup")

    def _refresh_select_cache(self) -> None:
        """Cache stems present in select/ for the default Selected Only view.

        Only top-level files are considered; select/backup is intentionally
        ignored because it is the safeguard archive, not the active selection.
        """
        stems: Set[str] = set()
        order: Dict[str, int] = {}
        sel_dir = self._safeguard_dir()
        if os.path.isdir(sel_dir):
            files = []
            for f in os.listdir(sel_dir):
                p = os.path.join(sel_dir, f)
                if not os.path.isfile(p):
                    continue
                base, ext = os.path.splitext(f)
                if ext.lower() in JPEG_EXTS:
                    files.append((f.lower(), base))
            for i, (_, base) in enumerate(sorted(files)):
                stems.add(base)
                order.setdefault(base, i)
        self._select_folder_stems = stems
        self._select_folder_order = order

    def _find_matching_file(self, folder: str, stem: str, exts: Set[str]) -> Optional[str]:
        """Case-insensitive exact stem+extension lookup inside one folder."""
        if not stem:
            return None
        d = os.path.join(self.working_dir, folder)
        if not os.path.isdir(d):
            return None
        target = stem.lower()
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if not os.path.isfile(p):
                continue
            base, ext = os.path.splitext(f)
            if base.lower() == target and ext.lower() in exts:
                return p
        return None

    def _raw_path_for(self, stem: str) -> Optional[str]:
        return self._find_matching_file("raws", stem, RAW_EXTS)

    def _jpeg_path_for(self, stem: str) -> Optional[str]:
        return self._find_matching_file("select", stem, JPEG_EXTS)

    def _edited_path_for(self, stem: str) -> Optional[str]:
        # Common LVS edit output: edits/output/DSC03987_edited.jpg.
        if not stem:
            return None
        d = os.path.join(self.working_dir, "edits", "output")
        if not os.path.isdir(d):
            return None
        targets = {stem.lower(), f"{stem}_edited".lower()}
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if not os.path.isfile(p):
                continue
            base, ext = os.path.splitext(f)
            if base.lower() in targets and ext.lower() in {".jpg", ".jpeg", ".png", ".tif", ".tiff"}:
                return p
        return None

    def _select_filename_for(self, stem: str) -> Optional[str]:
        """Find the actual filename of this stem inside select/ (any ext)."""
        sel_dir = self._safeguard_dir()
        if not os.path.isdir(sel_dir):
            return None
        for f in os.listdir(sel_dir):
            base, _ = os.path.splitext(f)
            if base == stem:
                return f
        return None

    def _is_safeguarded(self, stem: str) -> bool:
        """A file is safeguarded when its original exists in select/backup/
        AND the (poisoned) copy exists in select/."""
        if not stem:
            return False
        fname = self._select_filename_for(stem)
        if not fname:
            return False
        in_select = os.path.isfile(os.path.join(self._safeguard_dir(), fname))
        in_backup = os.path.isfile(
            os.path.join(self._safeguard_backup_dir(), fname))
        return in_select and in_backup

    def _gen_mark_for(self, stem: str) -> str:
        """⚡ local gen / ☁ regen / ☣ safeguarded — newest artifact wins for
        gen vs regen; ☣ is shown independently when both select/ and
        select/backup/ contain the file (i.e. it has been poisoned).

        Fixes the restart bug: previously local-gen presence always beat the
        regen check, so a stem regenerated via Runware reverted from ☁ back
        to ⚡ after relaunch. Now the most recent file decides the icon.
        """
        if not stem:
            return ""
        gen_path = self.gen_cache.get_latest(stem) if self.gen_cache else None
        reg_path = (self.regens_cache.get_latest(stem)
                    if self.regens_cache else None)

        def _mt(p):
            try:
                return os.path.getmtime(p) if p else -1.0
            except OSError:
                return -1.0

        gen_t, reg_t = _mt(gen_path), _mt(reg_path)
        mark = ""
        if gen_t >= 0 or reg_t >= 0:
            mark = "\u2601" if reg_t >= gen_t else "\u26a1"
        # Safeguard takes priority when present (most relevant status)
        if self._is_safeguarded(stem):
            mark = "\u2623"
        return mark

    def _populate_tree(self):
        self._stop_tree_marquee()
        self._tree.blockSignals(True)
        self._tree.clear()

        for i, item in enumerate(self._display_items):
            # Score display: 0.0–5.0, show as X.X
            sc = f"{item.score_overall:.1f}" if item.score_overall is not None else "—"
            gen_mark = self._gen_mark_for(item.stem)

            # Description mode → wordbag instead of NEF name
            name = self._tree_label_for(item)
            is_burst_sib = (
                self._edited_only
                and self._burst_parent_stem
                and item.stem not in self._edited_stems
            )
            if is_burst_sib:
                name = f"  {name}"

            tree_item = QTreeWidgetItem([name, sc, gen_mark])
            tree_item.setToolTip(0, item.file_name or "")
            # Store stem for the flash delegate + safeguard icon lookups
            tree_item.setData(0, Qt.ItemDataRole.UserRole + 10, item.stem)
            bg = BG3 if i % 2 == 0 else BG2
            if is_burst_sib:
                bg = BG4
            tree_item.setBackground(0, QColor(bg))
            self._tree.addTopLevelItem(tree_item)

        self._tree.blockSignals(False)
        total = len(self._display_items)
        self._nav_label.setText(f"{total} items" if total else "—")
        if self._display_items:
            self._nav_goto(0)

    # ════════════════════════════════════════════════════════════════════
    # Navigation
    # ════════════════════════════════════════════════════════════════════

    def _on_tree_selection_changed(self):
        """Refresh the trapezoid when the selection count changes so it
        switches between normal Generate/Regen and multi-select Safeguard."""
        if hasattr(self, "_trap"):
            self._update_gen_button()

    def _load_details_for_index(self, idx: int):
        """Load right-panel details for idx without touching tree selection."""
        if idx < 0 or idx >= len(self._display_items):
            return
        self.current_index = idx
        self._nav_label.setText(f"{idx + 1} / {len(self._display_items)}")
        file_id = self._display_items[idx].file_id
        gen = self._load_gen

        def worker():
            details = self.db.get_file_details(file_id) if self.db else None
            if gen == self._load_gen:
                self._sig.details_ready.emit(details)

        threading.Thread(target=worker, daemon=True).start()

    def _on_tree_select(self, current, previous):
        if current is None:
            return
        idx = self._tree.indexOfTopLevelItem(current)
        if idx < 0 or idx >= len(self._display_items):
            return

        item = self._display_items[idx]

        # If multiple items are selected (Ctrl/Shift), just update the current
        # index + load details. Do NOT call setCurrentItem (breaks multi-
        # selection) or trigger burst expansion (repopulates -> destroys it).
        if len(self._tree.selectedItems()) > 1:
            self._load_details_for_index(idx)
            return

        # Burst expansion (single-select only)
        if (self._edited_only
                and item.stem in self._edited_stems
                and item.burst_id is not None
                and item.stem != self._burst_parent_stem):
            self._burst_parent_stem = item.stem
            self._burst_items = [
                f for f in self._all_file_list
                if f.burst_id == item.burst_id
                and f.stem != item.stem
                and f.stem not in self._edited_stems
            ]
            self._rebuild_display()
            new_idx = None
            for i, f in enumerate(self._display_items):
                if f.file_id == item.file_id:
                    new_idx = i
                    break
            if new_idx is not None:
                self._tree.blockSignals(True)
                self._tree.setCurrentItem(self._tree.topLevelItem(new_idx))
                self._tree.blockSignals(False)
                self._nav_goto(new_idx)
            return

        if idx != self.current_index:
            self._nav_goto(idx)

    def _nav_prev(self):
        if self._display_items and self.current_index > 0:
            self._nav_goto(self.current_index - 1)

    def _nav_next(self):
        if self._display_items and self.current_index < len(self._display_items) - 1:
            self._nav_goto(self.current_index + 1)

    def _nav_goto(self, idx):
        if not self._display_items or idx < 0 or idx >= len(self._display_items):
            return
        self.current_index = idx
        tree_item = self._tree.topLevelItem(idx)
        if tree_item:
            self._tree.blockSignals(True)
            self._tree.setCurrentItem(tree_item)
            self._tree.blockSignals(False)
            self._tree.scrollToItem(tree_item)

        self._nav_label.setText(f"{idx + 1} / {len(self._display_items)}")

        file_id = self._display_items[idx].file_id
        gen = self._load_gen

        def worker():
            details = self.db.get_file_details(file_id) if self.db else None
            if gen == self._load_gen:
                self._sig.details_ready.emit(details)

        threading.Thread(target=worker, daemon=True).start()

    # ════════════════════════════════════════════════════════════════════
    # Display
    # ════════════════════════════════════════════════════════════════════

    def _on_details(self, details):
        self.current_details = details
        if details is None:
            self._clear_display()
            return

        self._show_file_info(details)
        self._show_scores(details)
        self._show_caption(details)
        self._show_edit_info(details)
        self._show_sidecars(details)
        self._show_recognition(details)

        # HED.png button — only visible when edge map exists
        has_edge = bool(details.edge_map_data)
        self._hed_btn.setVisible(has_edge)
        self._update_source_buttons(details)

        # Edge status message
        if not has_edge:
            self._edge_status.setText("Edges not mapped — generation disabled for this file")
            self._edge_status.show()
        else:
            self._edge_status.hide()

        # Update trapezoid generate control state
        self._update_gen_button()

        stem = details.stem

        def worker():
            related = discover_related(self.working_dir, stem)
            self._sig.related_ready.emit(related)

        threading.Thread(target=worker, daemon=True).start()

        # Open each file on its best available render: generated/regen first,
        # then preview, and only edge (HED) as a last resort.
        self._view_mode = self._best_initial_mode(details)
        self._show_image(details)
        self._load_keywords(details)

    # ── Burst keywords (Description mode) ────────────────────────────────

    def _load_keywords(self, fd: FileRow):
        """Compute burst-weighted keywords for the selected file (cached)."""
        if fd.file_id in self._keyword_cache or not fd.caption:
            return
        file_id, burst_id, caption = fd.file_id, fd.burst_id, fd.caption
        hes = self.hesitancy

        def worker():
            try:
                captions = [caption]
                sel_idx = 0
                if burst_id is not None and self.db:
                    rows = self.db.get_burst_captions(burst_id)
                    if len(rows) >= 2:
                        captions = [r["caption"] for r in rows]
                        sel_idx = next(
                            (i for i, r in enumerate(rows)
                             if r["file_id"] == file_id), 0)
                # hesitancy pre-filter (v4 rules) before burst weighting
                cleaned = [hes.clean_caption(c) or c for c in captions]
                kw = burst_keywords(cleaned, sel_idx, pre_stripped=True)
            except Exception as e:
                self._log(f"Keyword build failed: {e}")
                kw = ""
            self._sig.keywords_ready.emit(file_id, kw)

        threading.Thread(target=worker, daemon=True).start()

    def _on_keywords_ready(self, file_id: int, kw: str):
        self._keyword_cache[file_id] = kw
        if self._desc_mode:
            self._refresh_tree_label_for(file_id)

    # ── Batch keywords for the whole tree (Description mode) ────────────

    _kw_batch_started: bool = False

    def _start_keyword_batch(self):
        """Compute keywords for every captioned file once, in the background,
        so the left tree can show wordbags instead of NEF names."""
        if self._kw_batch_started or not self.db:
            return
        self._kw_batch_started = True
        hes = self.hesitancy

        def worker():
            try:
                rows = self.db.get_caption_rows()
            except Exception:
                rows = []
            # group captions by burst
            bursts: Dict = {}
            singles = []
            for r in rows:
                if r["file_id"] in self._keyword_cache:
                    continue
                if r["burst_id"] is not None:
                    bursts.setdefault(r["burst_id"], []).append(r)
                else:
                    singles.append(r)

            chunk: Dict[int, str] = {}

            def flush():
                nonlocal chunk
                if chunk:
                    self._sig.keywords_batch.emit(dict(chunk))
                    chunk = {}

            for burst_rows in bursts.values():
                cleaned = [hes.clean_caption(r["caption"]) or r["caption"]
                           for r in burst_rows]
                for i, r in enumerate(burst_rows):
                    try:
                        chunk[r["file_id"]] = burst_keywords(
                            cleaned, i, pre_stripped=True)
                    except Exception:
                        chunk[r["file_id"]] = ""
                if len(chunk) >= 200:
                    flush()
            for r in singles:
                cleaned = hes.clean_caption(r["caption"]) or r["caption"]
                try:
                    chunk[r["file_id"]] = burst_keywords(
                        [cleaned], 0, pre_stripped=True)
                except Exception:
                    chunk[r["file_id"]] = ""
                if len(chunk) >= 200:
                    flush()
            flush()

        threading.Thread(target=worker, daemon=True).start()

    def _on_keywords_batch(self, chunk: dict):
        self._keyword_cache.update(chunk)
        if self._desc_mode:
            self._refresh_tree_labels()
        # live label-search: newly computed wordbags may change the matches
        if self._search_side == "label" and len(self._search_query) >= 2:
            self._refresh_files()

    # ── Tree label switching (names ↔ wordbags) ──────────────────────────

    def _tree_label_for(self, item: FileRow) -> str:
        if self._desc_mode:
            kw = self._keyword_cache.get(item.file_id)
            if kw:
                return kw
        return item.file_name or "—"

    def _refresh_tree_labels(self):
        for i, item in enumerate(self._display_items):
            ti = self._tree.topLevelItem(i)
            if ti:
                name = self._tree_label_for(item)
                is_burst_sib = (
                    self._edited_only and self._burst_parent_stem
                    and item.stem not in self._edited_stems)
                ti.setText(0, f"  {name}" if is_burst_sib else name)
                ti.setToolTip(0, item.file_name or "")

    def _refresh_tree_label_for(self, file_id: int):
        for i, item in enumerate(self._display_items):
            if item.file_id == file_id:
                ti = self._tree.topLevelItem(i)
                if ti:
                    ti.setText(0, self._tree_label_for(item))
                    ti.setToolTip(0, item.file_name or "")
                break

    # ── Marquee: selected tree row + mouseover → infinite scroll ────────

    def _start_tree_marquee(self, row: int):
        if self._marquee_row == row:
            return
        self._stop_tree_marquee()
        self._marquee_row = row
        self._marquee_offset = 0
        # Active label search → spin the merry-go-round so the searched
        # word is visible right away (start just before its position).
        if self._search_side == "label" and len(self._search_query) >= 2:
            item = (self._display_items[row]
                    if 0 <= row < len(self._display_items) else None)
            words = self._keyword_cache.get(item.file_id, "") if item else ""
            terms = [t for t in self._search_query.lower().split() if t]
            if words and terms:
                pos = words.lower().find(terms[0])
                if pos > 0:
                    self._marquee_offset = pos
        if not hasattr(self, "_marquee_timer"):
            self._marquee_timer = QTimer(self)
            self._marquee_timer.setInterval(70)   # starts fast, scrolls fast
            self._marquee_timer.timeout.connect(self._tick_tree_marquee)
        self._marquee_timer.start()
        self._tick_tree_marquee()   # immediate first step — no warm-up lag

    def _stop_tree_marquee(self):
        if getattr(self, "_marquee_timer", None):
            self._marquee_timer.stop()
        if 0 <= self._marquee_row < len(self._display_items):
            ti = self._tree.topLevelItem(self._marquee_row)
            if ti:
                ti.setText(0, self._tree_label_for(
                    self._display_items[self._marquee_row]))
        self._marquee_row = -1
        self._marquee_offset = 0

    def _tick_tree_marquee(self):
        row = self._marquee_row
        if not (0 <= row < len(self._display_items)):
            self._stop_tree_marquee()
            return
        item = self._display_items[row]
        words = self._keyword_cache.get(item.file_id, "")
        ti = self._tree.topLevelItem(row)
        if not ti or not words:
            return
        # infinite scroll across all words
        ring = words + "  ·  "
        n = len(ring)
        self._marquee_offset = (self._marquee_offset + 1) % n
        rotated = ring[self._marquee_offset:] + ring[:self._marquee_offset]
        ti.setText(0, rotated)

    def _on_related(self, related):
        self.current_related = related
        self._strip.load_related(related)
        self._show_mask_prompts(related)

    def _clear_display(self):
        for lbl in self._info_labels.values():
            lbl.setText("—")
        for bar in self._score_bars.values():
            bar.set_value(None)
        self._prompt_unit.set_caption("")
        self._prompt_unit.set_post_gen(False)
        self._canvas.clear()
        self._canvas.setText("No file selected")
        self._canvas.setStyleSheet(f"""
            QLabel {{
                background: {CANVAS}; border: 1px solid {BG3};
                border-radius: 4px; color: {FG_DIM}; font-size: 16px;
            }}
        """)
        self._strip.clear()
        self._strip.hide()
        self._hed_btn.setVisible(False)
        self._raw_btn.setVisible(False)
        self._jpg_btn.setVisible(False)
        self._edited_btn.setVisible(False)
        self._trap.hide()
        self._edge_status.hide()

    def _show_file_info(self, fd: FileRow):
        self._sec_info.set_has_data(True)
        self._info_labels["file"].setText(f"<b>{fd.file_name or '—'}</b>")
        cam = f"{fd.camera_make} {fd.camera_model}".strip()
        self._info_labels["camera"].setText(cam or "Unknown")
        parts = []
        if fd.iso: parts.append(f"ISO {fd.iso}")
        if fd.aperture: parts.append(f"f/{fd.aperture}")
        if fd.shutter_speed: parts.append(fd.shutter_speed)
        if fd.focal_length_mm: parts.append(f"{fd.focal_length_mm}mm")
        self._info_labels["settings"].setText(" │ ".join(parts) if parts else "—")
        self._info_labels["time"].setText(self._time_full(fd.capture_time))
        burst = ""
        if fd.burst_id is not None:
            idx = fd.burst_index if fd.burst_index is not None else "?"
            cnt = fd.burst_frame_count if fd.burst_frame_count is not None else "?"
            burst = f"Burst #{idx} ({cnt} frames)"
        self._info_labels["burst"].setText(burst)

    def _show_scores(self, fd: FileRow):
        raw_scores = fd.scores
        modified_scores, arrows, matched = self.hesitancy.apply_score_modifiers(
            fd.caption, raw_scores
        )
        # Channels with no score (or negative after weighting) are removed
        # from the display entirely — the section shrinks to 6, 5, ... bars.
        shown = 0
        for ch in BAR_CHANNELS:
            val = modified_scores.get(ch)
            if val is not None and val < 0:
                val = None
            bar = self._score_bars[ch]
            if val is None:
                bar.hide()
            else:
                bar.set_value(val, arrows.get(ch))
                bar.show()
                shown += 1
        self._sec_scores.set_has_data(shown > 0)

    def _caption_search_html(self, text: str) -> str:
        """Blue-tint active caption-search hits inside caption HTML/text."""
        if self._search_side != "caption" or len(self._search_query) < 2:
            return text
        for t in [t for t in self._search_query.split() if t]:
            # don't match inside existing HTML tags
            text = re.sub(
                f"(?![^<]*>)({re.escape(t)})",
                rf'<span style="color: {BLUE}; font-weight: bold;">\1</span>',
                text, flags=re.IGNORECASE)
        return text

    def _show_caption(self, fd: FileRow):
        if not fd.caption:
            self._sec_caption.set_has_data(False)
            return
        self._sec_caption.set_has_data(True)

        post_gen = self._has_local_gen()
        override = self._caption_overrides.get(fd.stem)

        if post_gen and override:
            # generations 2+ — user-edited Florence caption (non-persistent)
            hl = self._caption_search_html(override)
            self._prompt_unit.set_caption(
                override, html=hl if hl != override else None)
        else:
            # 1st one is always exactly what the caption is
            cleaned = self.hesitancy.clean_caption(fd.caption)
            display_phrases = self.hesitancy.display_phrases(fd.caption)
            display_text = cleaned
            for phrase in display_phrases:
                display_text = display_text.replace(
                    phrase,
                    f'<span style="color: {RED}; font-weight: bold;">{phrase}</span>'
                )
            display_text = self._caption_search_html(display_text)
            self._prompt_unit.set_caption(cleaned, html=display_text)

        self._prompt_unit.set_prepend(
            self._prepend_overrides.get(fd.stem, DEFAULT_PREPEND))
        # Post-gen effect: prepend description (smaller font) above a subtle
        # line, then the prompt.
        self._prompt_unit.set_post_gen(post_gen)

    def _on_prompt_unit_changed(self):
        """Click-off commit from the Caption unit. Non-persistent overrides,
        keyed per stem — they steer the local generator and the API call."""
        fd = self.current_details
        if not fd:
            return
        self._prepend_overrides[fd.stem] = self._prompt_unit.prepend_text
        self._caption_overrides[fd.stem] = self._prompt_unit.caption_text

    def _show_edit_info(self, fd: FileRow):
        if not self.db or not self.db.has_edit:
            self._sec_edit.set_has_data(False)
            return
        edit = self.db.get_edit(fd.stem)
        if edit is None:
            self._sec_edit.set_has_data(False)
            return
        self._sec_edit.set_has_data(True)
        status_colors = {"completed": GREEN, "pending": YELLOW, "failed": RED}
        sc = status_colors.get(edit.edit_status, FG)
        self._edit_labels["status"].setText(
            f'Status: <span style="color: {sc}">{edit.edit_status}</span>')
        self._edit_labels["rating"].setText(
            f"Rating: {'★' * edit.rating}{'☆' * (5 - edit.rating)}")
        self._edit_labels["output"].setText(
            f"Output: {os.path.basename(edit.output_path)}" if edit.output_path else "")
        self._edit_labels["notes"].setText(
            f"Notes: {edit.edit_notes}" if edit.edit_notes else "")
        self._edit_labels["started"].setText(
            f"Started: {self._time_full(edit.edit_started_at)}"
            if edit.edit_started_at else "")
        self._edit_labels["completed"].setText(
            f"Completed: {self._time_full(edit.edit_completed_at)}"
            if edit.edit_completed_at else "")

    def _show_mask_prompts(self, related: List[RelatedImage]):
        if not self.db or not self.db.has_edit:
            self._sec_masks.set_has_data(False)
            return
        fd = self.current_details
        if not fd:
            self._sec_masks.set_has_data(False)
            return
        prompts = self.db.get_mask_prompts(fd.stem)
        if not prompts:
            self._sec_masks.set_has_data(False)
            return
        self._sec_masks.set_has_data(True)
        lines = []
        for p in prompts:
            si = "✓" if p.status == "completed" else "…" if p.status == "pending" else "✗"
            lines.append(
                f"<b>Mask {p.mask_index}</b> [{si}]<br>"
                f"  <i>{p.prompt_text[:120]}</i><br>"
                f"  Source: {os.path.basename(p.source_path)}"
            )
        self._masks_text.setText("<br><br>".join(lines))

    @staticmethod
    def _is_zero_value(val) -> bool:
        """True when a sidecar value is numerically zero (so we hide the line)."""
        s = str(val).strip().rstrip("%").strip()
        if not s:
            return False
        try:
            return float(s) == 0.0
        except ValueError:
            return False

    @staticmethod
    def _recipe_section_html(title: str, rows, accent: str) -> str:
        """One titled block of label/value rows, themed to the app. Empty → ''."""
        if not rows:
            return ""
        out = [
            f'<div style="color:{BLUE}; font-weight:bold; font-size:9px; '
            f'letter-spacing:1px; margin-top:7px; '
            f'border-bottom:1px solid {BG4};">{title.upper()}</div>',
            '<table width="100%" cellspacing="0" cellpadding="1">',
        ]
        for label, value in rows:
            out.append(
                f'<tr><td style="color:{FG_DIM}; font-size:10px;">{label}</td>'
                f'<td align="right" style="color:{accent}; font-size:10px; '
                f'font-family:Consolas,monospace;">{value}</td></tr>')
        out.append("</table>")
        return "".join(out)

    def _recipe_html_from_xmp(self, xmp) -> str:
        """Elegant grouped ACR recipe: what the upstream editor asked for."""
        parts = []
        settings = xmp.settings or {}
        for title, members in _XMP_GROUPS:
            rows = []
            for key, label, unit in members:
                if key not in settings:
                    continue
                raw = str(settings[key]).strip()
                if self._is_zero_value(raw):
                    continue
                if unit == "K":
                    value = f"{raw} K"
                elif unit:
                    value = f"{raw} {unit}"
                else:
                    value = raw
                rows.append((label, value))
            parts.append(self._recipe_section_html(title, rows, PURPLE))

        # HSL per colour band — only non-zero sat/hue/lum.
        hsl_rows = []
        for ch in _HSL_CHANNEL_ORDER:
            bits = []
            for adj, tag in ((xmp.sat_adjustments, "sat"),
                             (xmp.hue_adjustments, "hue"),
                             (xmp.lum_adjustments, "lum")):
                v = adj.get(ch)
                if v is not None and not self._is_zero_value(v):
                    bits.append(f"{tag} {str(v).strip()}")
            if bits:
                hsl_rows.append((ch, " · ".join(bits)))
        parts.append(self._recipe_section_html("HSL", hsl_rows, PURPLE))

        # Split toning — only when a channel actually carries saturation.
        st = xmp.split_toning or {}
        tone_rows = []
        if not self._is_zero_value(st.get("HighlightSaturation", "0")):
            hue = str(st.get("HighlightHue", "0")).strip()
            tone_rows.append(("Highlights",
                              f"hue {hue}° · sat {str(st['HighlightSaturation']).strip()}"))
        if not self._is_zero_value(st.get("ShadowSaturation", "0")):
            hue = str(st.get("ShadowHue", "0")).strip()
            tone_rows.append(("Shadows",
                              f"hue {hue}° · sat {str(st['ShadowSaturation']).strip()}"))
        if not self._is_zero_value(st.get("Balance", "0")):
            tone_rows.append(("Balance", str(st["Balance"]).strip()))
        parts.append(self._recipe_section_html("Split Toning", tone_rows, PURPLE))

        return "".join(p for p in parts if p)

    @staticmethod
    def _fmt_pp3_value(raw: str, unit: str) -> str:
        if unit == "K":
            return f"{raw} K"
        if unit == "EV":
            try:
                return f"{float(raw):+.2f} EV"
            except ValueError:
                return raw
        return raw

    def _recipe_html_from_pp3(self, pp3) -> str:
        """Curated grouped RawTherapee recipe; raw coefficients left out."""
        by_name = {sec.name: sec.params for sec in pp3.sections}

        def _enabled(name: str) -> bool:
            params = by_name.get(name)
            if params is None:
                return False
            en = params.get("Enabled")
            return not (en is not None and en.strip().lower() == "false")

        parts = []
        for title, members in _PP3_GROUPS:
            rows = []
            for sec_name, key, label, unit in members:
                if not _enabled(sec_name):
                    continue
                params = by_name.get(sec_name)
                if not params or key not in params:
                    continue
                raw = str(params[key]).strip()
                if self._is_zero_value(raw):
                    continue
                rows.append((label, self._fmt_pp3_value(raw, unit)))
            parts.append(self._recipe_section_html(title, rows, YELLOW))

        return "".join(p for p in parts if p)

    def _show_sidecars(self, fd: FileRow):
        sidecars = find_sidecars(self.working_dir, fd.stem)

        # ACR / XMP — the editor's intent, rendered as a grouped recipe.
        if "xmp" in sidecars:
            html = self._recipe_html_from_xmp(parse_xmp(sidecars["xmp"]))
            if html:
                self._xmp_text.setText(html)
            self._sec_xmp.set_has_data(bool(html))
        else:
            self._sec_xmp.set_has_data(False)

        # RawTherapee / PP3 — curated, never .bak.
        recipe_path = sidecars.get("pp3")
        if recipe_path:
            html = self._recipe_html_from_pp3(parse_pp3(recipe_path))
            if html:
                self._recipe_text.setText(html)
            self._sec_recipe.set_has_data(bool(html))
        else:
            self._sec_recipe.set_has_data(False)

    def _show_recognition(self, fd: FileRow):
        if not self.db or not self.db.has_edit:
            self._sec_recog.set_has_data(False)
            return
        recog = self.db.get_recognise(fd.stem)
        if not recog:
            self._sec_recog.set_has_data(False)
            return
        self._sec_recog.set_has_data(True)
        lines = []
        for r in recog[:4]:
            primary = " ★" if r.is_primary else ""
            latency = f" ({r.latency_ms}ms)" if r.latency_ms else ""
            lines.append(
                f"<b>{r.model_id}</b>{primary}{latency}<br>"
                f"  <i>{r.response_text[:150]}</i>"
            )
        self._recog_text.setText("<br><br>".join(lines))

    # ── Image display ────────────────────────────────────────────────────

    def _show_image(self, fd: FileRow):
        stem = fd.stem
        pixmap = None
        source = ""

        if self._view_mode == "generated":
            pixmap, source = self._try_local_generated(stem)
            if not pixmap: pixmap, source = self._try_edge(fd)
            if not pixmap: pixmap, source = self._try_preview(fd)
        elif self._view_mode == "regen":
            pixmap, source = self._try_regen(stem)
            if not pixmap: pixmap, source = self._try_local_generated(stem)
            if not pixmap: pixmap, source = self._try_edge(fd)
            if not pixmap: pixmap, source = self._try_preview(fd)
        elif self._view_mode == "edge":
            pixmap, source = self._try_edge(fd)
            if not pixmap: pixmap, source = self._try_local_generated(stem)
            if not pixmap: pixmap, source = self._try_regen(stem)
            if not pixmap: pixmap, source = self._try_preview(fd)
        else:
            pixmap, source = self._try_preview(fd)
            if not pixmap: pixmap, source = self._try_edge(fd)
            if not pixmap: pixmap, source = self._try_local_generated(stem)
            if not pixmap: pixmap, source = self._try_regen(stem)

        if pixmap and not pixmap.isNull():
            self._display_pixmap(pixmap, source)
        else:
            # Last-ditch: ANY mode's image is better than "No image".
            for fn in (lambda: self._try_preview(fd),
                       lambda: self._try_edge(fd),
                       lambda: self._try_generated(stem)):
                pixmap, source = fn()
                if pixmap and not pixmap.isNull():
                    self._display_pixmap(pixmap, source)
                    break
            else:
                self._canvas.clear()
                self._canvas.setText(f"No image\n{fd.file_name}")
                self._canvas.setStyleSheet(f"""
                    QLabel {{
                        background: {CANVAS}; border: 1px solid {BG3};
                        border-radius: 4px; color: {FG_DIM}; font-size: 14px;
                    }}
                """)
        # The trapezoid generator buttons are children of the canvas:
        # setText/clear must NEVER make them vanish. Re-assert.
        self._position_trap()
        self._update_gen_button()

    def _resolve_path(self, path: str) -> Optional[str]:
        """Resolve a possibly-relative/stale DB path against the working dir.

        Fixes the 'No image DSC_xxxx' bug: ingest.db may store preview paths
        relative to the ingest machine's CWD or an old folder layout.
        """
        if not path:
            return None
        if os.path.isfile(path):
            return path
        # relative to working dir
        cand = os.path.join(self.working_dir, path)
        if os.path.isfile(cand):
            return cand
        # basename inside working dir and common preview folders
        base = os.path.basename(path)
        for sub in ("", "previews", "preview", "jpg", "thumbs"):
            cand = os.path.join(self.working_dir, sub, base)
            if os.path.isfile(cand):
                return cand
        return None

    def _try_preview(self, fd: FileRow):
        path = self._resolve_path(fd.preview_path)
        if path:
            try:
                img = Image.open(path)
                return _pil_to_qpixmap(img), os.path.basename(path)
            except Exception:
                pass
        return None, ""

    def _try_local_generated(self, stem: str):
        if self.gen_cache:
            path = self.gen_cache.get_latest(stem)
            if path and os.path.isfile(path):
                try:
                    img = Image.open(path)
                    return _pil_to_qpixmap(img), f"⚡ {os.path.basename(path)}"
                except Exception:
                    pass
        return None, ""

    def _try_regen(self, stem: str):
        if self.regens_cache:
            path = self.regens_cache.get_latest(stem)
            if path and os.path.isfile(path):
                try:
                    img = Image.open(path)
                    return _pil_to_qpixmap(img), f"☁ {os.path.basename(path)}"
                except Exception:
                    pass
        return None, ""

    def _try_generated(self, stem: str):
        pixmap, source = self._try_local_generated(stem)
        if pixmap:
            return pixmap, source
        return self._try_regen(stem)

    def _try_edge(self, fd: FileRow):
        if fd.edge_map_data:
            img = decode_edge_map(fd.edge_map_data, fd.edge_map_encoding)
            if img:
                return _pil_to_qpixmap(img), f"Edge {img.width}×{img.height}"
        return None, ""

    def _display_pixmap(self, pixmap: QPixmap, source: str):
        canvas_size = self._canvas.size()
        scaled = _fit_pixmap(pixmap, canvas_size.width() - 20, canvas_size.height() - 20)
        self._canvas.setPixmap(scaled)
        self._canvas.setStyleSheet(f"""
            QLabel {{
                background: {CANVAS}; border: 1px solid {BG3}; border-radius: 4px;
            }}
        """)
        self.statusBar().showMessage(source, 3000)

    def _on_strip_click(self, path: str, category: str):
        if category in ("xmp", "bak", "recipe", "prompt"):
            try:
                if category == "prompt":
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        text = f.read()
                    self._canvas.setText(text[:2000])
                    self._canvas.setStyleSheet(f"""
                        QLabel {{
                            background: {CANVAS}; border: 1px solid {BG3};
                            border-radius: 4px; color: {GREEN};
                            font-size: 11px; font-family: 'Consolas', monospace;
                            padding: 12px;
                        }}
                    """)
                elif category == "xmp":
                    xmp = parse_xmp(path)
                    lines = [f"{k}: {v}" for k, v in xmp.settings.items()]
                    self._canvas.setText("\n".join(lines))
                    self._canvas.setStyleSheet(f"""
                        QLabel {{
                            background: {CANVAS}; border: 1px solid {BG3};
                            border-radius: 4px; color: {PURPLE};
                            font-size: 10px; font-family: 'Consolas', monospace;
                            padding: 12px;
                        }}
                    """)
                elif category in ("bak", "recipe"):
                    pp3 = parse_pp3(path)
                    lines = []
                    for sec in pp3.sections:
                        lines.append(f"[{sec.name}]")
                        for k, v in sec.params.items():
                            lines.append(f"  {k} = {v}")
                    self._canvas.setText("\n".join(lines))
                    self._canvas.setStyleSheet(f"""
                        QLabel {{
                            background: {CANVAS}; border: 1px solid {BG3};
                            border-radius: 4px; color: {YELLOW};
                            font-size: 10px; font-family: 'Consolas', monospace;
                            padding: 12px;
                        }}
                    """)
            except Exception as e:
                self._canvas.setText(f"Error: {e}")
            return

        try:
            img = Image.open(path)
            pixmap = _pil_to_qpixmap(img)
            self._display_pixmap(pixmap, os.path.basename(path))
        except Exception:
            pass

    # ── View Cycling ─────────────────────────────────────────────────────

    def _cycle_view(self):
        modes = ["edge", "generated", "regen"]
        try:
            ci = modes.index(self._view_mode)
        except ValueError:
            ci = 0

        for offset in range(1, len(modes) + 1):
            candidate = modes[(ci + offset) % len(modes)]
            if self._mode_available(candidate):
                self._view_mode = candidate
                break

        if self.current_details:
            self._show_image(self.current_details)

    def _best_initial_mode(self, fd: FileRow) -> str:
        """Preferred view when a file is first opened: generated → regen →
        preview → edge. HED/edge is only chosen when nothing else exists."""
        if self.gen_cache and self.gen_cache.has_generation(fd.stem):
            return "generated"
        if self.regens_cache and self.regens_cache.has_regen(fd.stem):
            return "regen"
        if self._resolve_path(fd.preview_path):
            return "preview"
        if fd.edge_map_data:
            return "edge"
        return "preview"

    def _mode_available(self, mode: str) -> bool:
        fd = self.current_details
        if not fd:
            return False
        if mode == "preview":
            return bool(self._resolve_path(fd.preview_path))
        if mode == "generated":
            return bool(self.gen_cache and self.gen_cache.has_generation(fd.stem))
        if mode == "regen":
            return bool(self.regens_cache and self.regens_cache.has_regen(fd.stem))
        if mode == "edge":
            return bool(fd.edge_map_data)
        return False

    # ── HED ──────────────────────────────────────────────────────────────

    def _update_source_buttons(self, fd: Optional[FileRow]):
        stem = fd.stem if fd else ""
        raw_path = self._raw_path_for(stem)
        jpg_path = self._jpeg_path_for(stem)
        edited_path = self._edited_path_for(stem)
        self._raw_btn.setVisible(bool(raw_path))
        self._jpg_btn.setVisible(bool(jpg_path))
        self._edited_btn.setVisible(bool(edited_path))
        if raw_path:
            self._raw_btn.setToolTip(f"Open RAW: {raw_path}")
        if jpg_path:
            self._jpg_btn.setToolTip(f"Open JPEG: {jpg_path}")
        if edited_path:
            self._edited_btn.setToolTip(f"Open Edited: {edited_path}")

    def _open_current_source(self, kind: str):
        fd = self.current_details
        if not fd:
            return
        if kind == "raw":
            path = self._raw_path_for(fd.stem)
        elif kind == "edited":
            path = self._edited_path_for(fd.stem)
        else:
            path = self._jpeg_path_for(fd.stem)
        if not path:
            self._log(f"No matching {kind.upper()} file found for {fd.stem}")
            return
        ok = QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(path)))
        if ok:
            self._log(f"Opened {kind.upper()}: {os.path.basename(path)}")
        else:
            self._log(f"Could not open {path}")

    def _on_hed_click(self):
        fd = self.current_details
        if fd and fd.edge_map_data:
            self._view_mode = "edge"
            self._show_image(fd)
            # Also persist as hed/<stem>_hed.png so the button name is literal
            out = save_hed_to_file(fd.edge_map_data, fd.edge_map_encoding,
                                   self.working_dir, fd.stem)
            if out:
                self._log(f"HED saved: {os.path.basename(out)}")

    # ── Generation (lazy init) ──────────────────────────────────────────

    def _ensure_gen(self) -> bool:
        if self._gen_initialized:
            return self.generator is not None
        self._gen_initialized = True

        if not check_generation_available():
            self._log("Generation unavailable — torch/diffusers not installed")
            return False

        self.generator = ImageGenerator(log=self._log)
        self.gen_queue = GenerationQueue(
            generator=self.generator,
            cache=self.gen_cache,
            regens=self.regens_cache,
            hesitancy=self.hesitancy,
            working_dir=self.working_dir,
            log_fn=self._log,
            on_job_done=self._queue_job_done,
            on_job_failed=self._queue_job_failed,
            on_progress=self._queue_progress,
            on_safeguard_done=self._queue_safeguard_done,
        )
        self.gen_queue.try_load_runware_key()
        return True

    def _has_local_gen(self) -> bool:
        """Does the current file have a local generation?"""
        fd = self.current_details
        if not fd:
            return False
        return bool(self.gen_cache and self.gen_cache.has_generation(fd.stem))

    def _selected_stems(self) -> List[str]:
        """Stems of all currently-selected tree items (in display order)."""
        out = []
        for item in self._tree.selectedItems():
            idx = self._tree.indexOfTopLevelItem(item)
            if 0 <= idx < len(self._display_items):
                out.append(self._display_items[idx].stem)
        return out

    def _update_gen_button(self):
        """Update the trapezoid generate control.

        Multi-select (2+ rows): switches to Safeguard mode — Generate greyed,
        right segment becomes ☣ Safeguard (toxic-green), no folding.

        Single-select (normal): pre-gen single yellow-orange ⚡ Generate;
        post-local-gen dual Generate|Regen folding with glow.
        """
        fd = self.current_details
        if not fd:
            self._trap.hide()
            return

        # Multi-select → Safeguard mode only for selected rows with matching
        # top-level select/ JPEG originals. Others are swallowed/skipped: VAE
        # perturbation is impossible when the original JPEG is not present.
        sel_stems = self._selected_stems()
        if len(sel_stems) >= 2:
            matched = [st for st in sel_stems
                       if self._jpeg_path_for(st) and not self._is_safeguarded(st)]
            if matched:
                self._trap.set_state("dual", gen_enabled=False,
                                     regen_enabled=True, safeguard=True)
                self._trap.set_safeguard_text(f"☣ Safeguard matched {len(matched)}")
                self._trap.setToolTip(
                    f"Safeguard matched {len(matched)} JPEG(s) in select/.\n"
                    f"Selected rows without select/<stem>.jpg|jpeg are swallowed/skipped.\n"
                    f"Already-protected files are skipped.")
            else:
                self._trap.set_state("dual", gen_enabled=False,
                                     regen_enabled=False, safeguard=False)
                self._trap.setToolTip(
                    "No selected rows have matching JPEG originals in select/.\n"
                    "Generate/Regen are disabled during multi-select; Safeguard "
                    "requires select/<stem>.jpg|jpeg.")
            self._trap.show()
            self._position_trap()
            self._update_queue_ui()
            return

        can_gen = bool(fd.edge_map_data and fd.caption)
        has_gen = self._has_local_gen()
        has_key = bool(self.gen_queue and self.gen_queue.has_runware_key())

        if has_gen:
            self._trap.set_state("dual", gen_enabled=can_gen,
                                 regen_enabled=True, safeguard=False)
            self._trap.setToolTip(
                "⚡ Generate: another local SD 1.5 version (G)\n"
                "↻ Regen: send latest generation to Runware (R / Enter)"
                + ("" if has_key else "  — key will be requested"))
            self._trap.show()
        elif can_gen:
            self._trap.set_state("single", gen_enabled=True,
                                 regen_enabled=False, safeguard=False)
            self._trap.setToolTip("Generate (local SD 1.5) — works from "
                                  "HED edge map + caption (G)")
            self._trap.show()
        else:
            self._trap.hide()

        self._position_trap()
        self._update_queue_ui()

    def _do_generate(self):
        if not self._ensure_gen() or not self.gen_queue:
            return
        fd = self.current_details
        if not fd or not fd.edge_map_data or not fd.caption:
            self._log("Need edge map and caption to generate")
            return

        ccs = self._ccs_slider.value() / 100.0
        cfg = self._cfg_slider.value() / 100.0
        steps = self._steps_spin.value()
        neg = self._neg_edit.text().strip() or DEFAULT_NEGATIVE_PROMPT

        if self._rand_seed.isChecked():
            seed = random.randint(0, 2**32 - 1)
        else:
            try:
                self._next_seed = int(self._seed_edit.text())
            except ValueError:
                self._next_seed = DEFAULT_SEED
            seed = self._next_seed
            self._next_seed += 1
            self._seed_edit.setText(str(self._next_seed))

        # 1st generation always uses the caption exactly as it is.
        # Generations 2+ honour the (non-persistent) Caption-unit edit, which
        # steers the local generator too.
        caption = fd.caption
        if self._has_local_gen():
            caption = self._caption_overrides.get(fd.stem) or caption

        ok = self.gen_queue.enqueue(
            stem=fd.stem, file_id=fd.file_id,
            edge_map_data=fd.edge_map_data, edge_map_encoding=fd.edge_map_encoding,
            caption=caption, ccs=ccs, cfg=cfg, steps=steps,
            seed=seed, negative_prompt=neg,
        )
        if not ok:
            self._log(f"Max {MAX_PER_STEM} reached for {fd.stem}")

    def _do_regenerate(self):
        """Regenerate: take the latest local generation, send to Runware."""
        if not self._ensure_gen() or not self.gen_queue:
            return
        fd = self.current_details
        if not fd:
            return

        if not self.gen_cache or not self.gen_cache.has_generation(fd.stem):
            self._log("No local generation — generate first")
            return

        gen_path = self.gen_cache.get_latest(fd.stem)
        if not gen_path:
            return

        if not self.gen_queue.has_runware_key():
            self._prompt_runware_key()
            if not self.gen_queue.has_runware_key():
                return

        # Generations 2+: only the caption (possibly user-edited) is used as
        # the prompt; the prepend instruction rides along as the API
        # instruction. Both come from the Caption unit / overrides.
        caption = (self._caption_overrides.get(fd.stem)
                   or self._prompt_unit.caption_text
                   or (self.hesitancy.clean_caption(fd.caption)
                       if fd.caption else ""))
        if not caption:
            self._log("No prompt text")
            return
        prepend = self._prepend_overrides.get(fd.stem, DEFAULT_PREPEND)
        prompt = f"{prepend}\n\n{caption}"

        try:
            control_img = Image.open(gen_path)
        except Exception as e:
            self._log(f"Failed to load generation: {e}")
            return

        rw, rh = runware_dimensions(control_img.width, control_img.height)

        if self._rand_seed.isChecked():
            seed = random.randint(0, 2**32 - 1)
        else:
            try:
                self._next_seed = int(self._seed_edit.text())
            except ValueError:
                self._next_seed = DEFAULT_SEED
            seed = self._next_seed
            self._next_seed += 1
            self._seed_edit.setText(str(self._next_seed))
        neg = self._neg_edit.text().strip() or DEFAULT_NEGATIVE_PROMPT

        ok = self.gen_queue.enqueue(
            stem=fd.stem, file_id=fd.file_id,
            edge_map_data="", edge_map_encoding="hex",
            caption=fd.caption, ccs=1.0, cfg=3.5, steps=4,
            seed=seed, negative_prompt=neg,
            use_runware=True, runware_prompt=prompt,
            runware_width=rw, runware_height=rh,
            regen_control_image=control_img,
        )
        if ok:
            self._log(f"Regen queued for {fd.stem}")

    def _do_safeguard(self):
        """Safeguard: poison all selected images via VAE-adversarial perturbation.

        For each selected stem that is NOT already safeguarded:
          - its select/<file> original is moved to select/backup/<file>
          - a perturbed copy is written to select/<file> in its place
        Already-protected files (in both folders) are silently skipped.
        No restore - the user can manually copy back from select/backup.
        """
        if not self._ensure_gen() or not self.gen_queue:
            return
        stems = self._selected_stems()
        if len(stems) < 2:
            self._log("Select 2+ images to Safeguard")
            return

        sel_dir = self._safeguard_dir()
        backup_dir = self._safeguard_backup_dir()
        if not os.path.isdir(sel_dir):
            self._log("No select/ folder - put images to poison there first")
            return

        os.makedirs(backup_dir, exist_ok=True)
        queued = 0
        skipped = 0
        for stem in stems:
            if self._is_safeguarded(stem):
                skipped += 1
                continue
            source = self._jpeg_path_for(stem)
            if not source:
                skipped += 1
                continue
            fname = os.path.basename(source)
            backup = os.path.join(backup_dir, fname)
            self.gen_queue.enqueue_safeguard(stem, source, backup)
            queued += 1

        if skipped:
            self._log(f"Swallowed/skipped {skipped} selected row(s) with no usable select/ JPEG or already protected")
        if queued:
            self._log(f"Safeguard queued {queued} matched JPEG image(s)")
        else:
            self._log("Nothing to safeguard")

    def _on_safeguard_done(self, stem: str):
        """A safeguard job finished: refresh the icon + trigger the flash."""
        for i, item in enumerate(self._display_items):
            if item.stem == stem:
                ti = self._tree.topLevelItem(i)
                if ti:
                    ti.setText(2, self._gen_mark_for(stem))
                break
        self._flash.start(stem, T_TOXIC_2)
        self._run_flash_animation(stem)

    def _run_flash_animation(self, stem: str):
        """Drive the flash delegate animation: 6 pulses over ~1s."""
        interval = 170

        def step():
            row = next((i for i, it in enumerate(self._display_items)
                        if it.stem == stem), -1)
            ti = self._tree.topLevelItem(row) if row >= 0 else None
            if ti is not None:
                rect = self._tree.visualRect(self._tree.model().index(row, 0))
                self._tree.viewport().update(rect)
            still_going = self._flash.step(stem)
            if still_going:
                QTimer.singleShot(interval, step)
            elif ti is not None and row >= 0:
                rect = self._tree.visualRect(self._tree.model().index(row, 0))
                self._tree.viewport().update(rect)

        step()

    def _prompt_runware_key(self):
        """Minimal key dialog — Enter to submit, memory only, no checkbox."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Runware API Key")
        dlg.setMinimumWidth(380)
        dlg.setStyleSheet(_master_sheet())

        lay = QVBoxLayout(dlg)

        info = QLabel(
            "Enter your Runware API key.\n"
            "Memory only — not saved to any file.\n"
            "Create runware.key in app folder to persist."
        )
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {FG_DIM}; font-size: 11px; padding: 8px;")
        lay.addWidget(info)

        key_edit = QLineEdit()
        key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        key_edit.setPlaceholderText("Paste key…")
        key_edit.returnPressed.connect(dlg.accept)
        lay.addWidget(key_edit)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            key = key_edit.text().strip()
            if key:
                if not self._ensure_gen():
                    return
                if self.gen_queue:
                    self.gen_queue.set_runware_key(key)
                    self._log("Runware key set (memory only)")
                    self._update_gen_button()

    # ── Queue callbacks ──────────────────────────────────────────────────

    def _queue_job_done(self, stem: str, path: str, backend: str):
        self._sig.gen_done.emit(path, backend)
        self._sig.gen_flash.emit(stem, backend)
        for i, item in enumerate(self._display_items):
            if item.stem == stem:
                tree_item = self._tree.topLevelItem(i)
                if tree_item:
                    mark = "☁" if backend == "runware" else "⚡"
                    tree_item.setText(2, mark)
        label = "Runware" if backend == "runware" else "local"
        self._log(f"✓ Done ({label}): {os.path.basename(path)}")

    def _queue_safeguard_done(self, stem: str):
        """Safeguard job finished on the worker thread — emit to main thread."""
        self._sig.safeguard_done.emit(stem)

    # ── Completion flash — row pulses orange (generate) / green (regen) ──
    #    Flashes the label/name cell in the left tree even when that row is
    #    not currently selected. Colours match the trapezoid segments.

    def _on_gen_flash(self, stem: str, backend: str):
        """Completion flash: font-scale-up + colored glow on the row.

        Uses the flash delegate so the animation is visible even on the
        selected row (which previously swallowed setBackground flashes via
        the ::item:selected stylesheet). The name text scales up to 1.25x
        then eases back over ~1s, with a colored glow pulsing on/off -
        visible out of the corner of your eye.
        """
        color_hex = T_GREEN_2 if backend == "runware" else T_YELLOW_2
        self._flash.start(stem, color_hex)
        self._run_flash_animation(stem)

    def _queue_job_failed(self, stem: str, error: str):
        self._sig.gen_error.emit(f"{stem}: {error}")

    def _queue_progress(self, done: int, total: int):
        self._sig.status.emit(f"Queue: {done}/{total}")

    def _on_gen_done(self, path: str, backend: str):
        fd = self.current_details
        if fd:
            self._view_mode = "regen" if backend == "runware" else "generated"
            self._show_image(fd)
            # Thumbnail strip bug fix: re-discover related images NOW so the
            # new generation shows without clicking off/on the file.
            stem = fd.stem

            def worker():
                related = discover_related(self.working_dir, stem)
                self._sig.related_ready.emit(related)

            threading.Thread(target=worker, daemon=True).start()
            # 2nd+ generations: caption section switches to prepend+prompt
            self._show_caption(fd)
        self._update_gen_button()

    def _update_queue_ui(self):
        if not self.gen_queue:
            return
        fd = self.current_details
        stem = fd.stem if fd else ""

        # Version label — single line, no key status, no Runware section
        if fd and self.gen_cache:
            existing = self.gen_cache.count_versions(stem)
            queued = self.gen_queue.stem_queued(stem) if stem else 0
            parts = [f"Diffusion: {existing}", f"Queue: {queued}"]
            if self.regens_cache:
                regens = self.regens_cache.count_versions(stem)
                if regens:
                    parts.append(f"Regens: {regens}")
            self._gen_ver_label.setText(" | ".join(parts))

    def _apply_preset(self, idx: int):
        if 0 <= idx < len(CCS_PRESETS):
            p = CCS_PRESETS[idx]
            self._ccs_slider.setValue(int(p["ccs"] * 100))
            self._cfg_slider.setValue(int(p["cfg"] * 100))

    def _unload_generator(self):
        if self.gen_queue:
            self.gen_queue.unload()
            self._log("Models unloaded")
        elif self.generator and self.generator.is_loaded():
            self.generator.unload()
            self._log("Models unloaded")

    # ── Helpers ──────────────────────────────────────────────────────────

    @staticmethod
    def _time_full(ct: str) -> str:
        if not ct:
            return "—"
        try:
            return datetime.fromisoformat(ct.replace("Z", "+00:00")).strftime(
                "%Y-%m-%d %H:%M:%S")
        except Exception:
            return ct

    def closeEvent(self, event):
        if self.gen_queue:
            self.gen_queue.unload()
        elif self.generator and self.generator.is_loaded():
            self.generator.unload()
        if self.db:
            self.db.close()
        event.accept()
