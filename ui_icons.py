# -*- coding: utf-8 -*-
"""
CNT Pick v6.0 — Pro Dual-Tone 3x Supersampled Vector Icon Engine (Lucide / SF-Symbols Grade)
  - Renders razor-sharp 3x supersampled anti-aliased QPainter icons with subtle translucent duotone fills
  - Auto-generates crisp HiDPI PNG assets for QSS controls (checkbox checkmark & combobox chevron)
    so Windows Qt6 NEVER renders ugly flat grey square arrows!
"""

from __future__ import annotations

import math
import os
import sys
from typing import Dict, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)

_ICON_CACHE: Dict[Tuple[str, str, int], QIcon] = {}
_QSS_ASSET_CACHE: Dict[str, str] = {}


def find_bundled_asset(filename: str) -> Optional[str]:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(getattr(sys, "_MEIPASS"), filename))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), filename))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def ensure_qss_control_icons(base_dir: str, is_light: bool = False) -> Dict[str, str]:
    """
    Generates crisp 32x32 anti-aliased PNG files for QSS QCheckBox checkmark & QComboBox chevron
    and returns forward-slash paths safe for Qt StyleSheet url(...).
    """
    key_prefix = "light" if is_light else "dark"
    if (key_prefix + "_check") in _QSS_ASSET_CACHE and (key_prefix + "_chev") in _QSS_ASSET_CACHE:
        p_ck = _QSS_ASSET_CACHE[key_prefix + "_check"]
        p_ch = _QSS_ASSET_CACHE[key_prefix + "_chev"]
        if os.path.isfile(p_ck) and os.path.isfile(p_ch):
            return {"check": p_ck.replace("\\", "/"), "chevron": p_ch.replace("\\", "/")}

    icon_dir = os.path.join(base_dir, "ui_assets")
    os.makedirs(icon_dir, exist_ok=True)

    # 1. Crisp white checkmark for QCheckBox::indicator:checked
    p_ck = os.path.join(icon_dir, f"ui_check_{key_prefix}.png")
    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor("#ffffff"), 3.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawPolyline(QPolygonF([QPointF(7.5, 16.5), QPointF(13.5, 22.5), QPointF(25.0, 10.0)]))
    p.end()
    pm.save(p_ck, "PNG")

    # 2. Crisp chevron-down for QComboBox::down-arrow
    p_ch = os.path.join(icon_dir, f"ui_chevron_{key_prefix}.png")
    pm2 = QPixmap(32, 32)
    pm2.fill(Qt.GlobalColor.transparent)
    p2 = QPainter(pm2)
    p2.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    chev_col = QColor("#475569" if is_light else "#94a3b8")
    pen2 = QPen(chev_col, 3.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p2.setPen(pen2)
    p2.drawPolyline(QPolygonF([QPointF(8.5, 12.5), QPointF(16.0, 20.5), QPointF(23.5, 12.5)]))
    p2.end()
    pm2.save(p_ch, "PNG")

    _QSS_ASSET_CACHE[key_prefix + "_check"] = p_ck
    _QSS_ASSET_CACHE[key_prefix + "_chev"] = p_ch
    return {"check": p_ck.replace("\\", "/"), "chevron": p_ch.replace("\\", "/")}


def make_icon(name: str, color: str = "#cbd5e1", size: int = 18) -> QIcon:
    key = (name, color, size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]

    if name == "logo":
        p_ico = find_bundled_asset("cnt_pick.ico") or find_bundled_asset("cnt_pick_512.png")
        if p_ico:
            ic = QIcon(p_ico)
            if not ic.isNull():
                _ICON_CACHE[key] = ic
                return ic

    s = size * 3  # 3x HiDPI supersampling for razor-sharp commercial clarity!
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    c = QColor(color)
    fill_soft = QColor(c.red(), c.green(), c.blue(), 42)
    fill_med = QColor(c.red(), c.green(), c.blue(), 80)
    sw = max(2.8, s * 0.074)
    pen = QPen(c, sw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    m = s * 0.145
    w = s - 2 * m
    cx, cy = s * 0.5, s * 0.5

    if name == "logo":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor("#08090c")))
        p.drawRoundedRect(QRectF(2, 2, s - 4, s - 4), s * 0.24, s * 0.24)
        p.setPen(QPen(QColor("#38bdf8"), sw))
        p.drawEllipse(QPointF(cx, cy), s * 0.28, s * 0.28)

    elif name in ("folder", "folder_filled"):
        path = QPainterPath()
        r_f = s * 0.075
        y_top = m + w * 0.14
        y_tab = m + w * 0.30
        path.moveTo(m, y_top + r_f)
        path.quadTo(m, y_top, m + r_f, y_top)
        path.lineTo(m + w * 0.36, y_top)
        path.lineTo(m + w * 0.47, y_tab)
        path.lineTo(s - m - r_f, y_tab)
        path.quadTo(s - m, y_tab, s - m, y_tab + r_f)
        path.lineTo(s - m, s - m - r_f)
        path.quadTo(s - m, s - m, s - m - r_f, s - m)
        path.lineTo(m + r_f, s - m)
        path.quadTo(m, s - m, m, s - m - r_f)
        path.closeSubpath()
        if name == "folder_filled":
            p.setBrush(QBrush(QColor(c.red(), c.green(), c.blue(), 225)))
            p.setPen(QPen(c.lighter(115), sw * 0.55))
            p.drawPath(path)
        else:
            p.setBrush(QBrush(fill_soft))
            p.drawPath(path)

    elif name == "up_dir":
        # Crisp TMV-style Up-Parent-Directory arrow (↰)
        p.drawLine(QPointF(m + w * 0.64, s - m - w * 0.08), QPointF(m + w * 0.64, m + w * 0.32))
        p.drawLine(QPointF(m + w * 0.64, m + w * 0.32), QPointF(m + w * 0.20, m + w * 0.32))
        p.drawPolyline(QPolygonF([
            QPointF(m + w * 0.38, m + w * 0.14),
            QPointF(m + w * 0.20, m + w * 0.32),
            QPointF(m + w * 0.38, m + w * 0.50),
        ]))

    elif name == "import":
        tray = QPainterPath()
        tray.moveTo(m, s * 0.64)
        tray.lineTo(m, s - m - s * 0.05)
        tray.quadTo(m, s - m, m + s * 0.06, s - m)
        tray.lineTo(s - m - s * 0.06, s - m)
        tray.quadTo(s - m, s - m, s - m, s - m - s * 0.05)
        tray.lineTo(s - m, s * 0.64)
        p.drawPath(tray)
        p.drawLine(QPointF(cx, m + 1), QPointF(cx, s * 0.64))
        p.drawPolyline(QPolygonF([
            QPointF(cx - w * 0.22, s * 0.44),
            QPointF(cx, s * 0.65),
            QPointF(cx + w * 0.22, s * 0.44),
        ]))

    elif name == "export":
        tray = QPainterPath()
        tray.moveTo(m, s * 0.64)
        tray.lineTo(m, s - m - s * 0.05)
        tray.quadTo(m, s - m, m + s * 0.06, s - m)
        tray.lineTo(s - m - s * 0.06, s - m)
        tray.quadTo(s - m, s - m, s - m, s - m - s * 0.05)
        tray.lineTo(s - m, s * 0.64)
        p.drawPath(tray)
        p.drawLine(QPointF(cx, s * 0.66), QPointF(cx, m + 2))
        p.drawPolyline(QPolygonF([
            QPointF(cx - w * 0.22, m + w * 0.24),
            QPointF(cx, m + 2),
            QPointF(cx + w * 0.22, m + w * 0.24),
        ]))

    elif name == "sparkle":
        # Pro dual-star AI sparkle (main 4-point star + crisp mini satellite star)
        scx, scy = cx - w * 0.06, cy + w * 0.04
        r1 = w * 0.42
        pts = QPolygonF([
            QPointF(scx, scy - r1),
            QPointF(scx + r1 * 0.26, scy - r1 * 0.26),
            QPointF(scx + r1, scy),
            QPointF(scx + r1 * 0.26, scy + r1 * 0.26),
            QPointF(scx, scy + r1),
            QPointF(scx - r1 * 0.26, scy + r1 * 0.26),
            QPointF(scx - r1, scy),
            QPointF(scx - r1 * 0.26, scy - r1 * 0.26),
        ])
        p.setBrush(QBrush(c))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(pts)
        # Mini sparkle top-right
        mx, my, r2 = s - m - w * 0.16, m + w * 0.16, w * 0.16
        pts2 = QPolygonF([
            QPointF(mx, my - r2), QPointF(mx + r2 * 0.28, my - r2 * 0.28),
            QPointF(mx + r2, my), QPointF(mx + r2 * 0.28, my + r2 * 0.28),
            QPointF(mx, my + r2), QPointF(mx - r2 * 0.28, my + r2 * 0.28),
            QPointF(mx - r2, my), QPointF(mx - r2 * 0.28, my - r2 * 0.28),
        ])
        p.drawPolygon(pts2)

    elif name == "lightroom":
        # Crisp Adobe-inspired Lr Studio badge
        r_box = QRectF(m * 0.85, m * 0.85, s - m * 1.7, s - m * 1.7)
        p.setBrush(QBrush(QColor("#001e36")))
        p.setPen(QPen(QColor("#31a8ff"), sw * 0.82))
        p.drawRoundedRect(r_box, s * 0.18, s * 0.18)
        p.setPen(QColor("#31a8ff"))
        p.setFont(QFont("Segoe UI", int(s * 0.34), QFont.Weight.Black))
        p.drawText(r_box, Qt.AlignmentFlag.AlignCenter, "Lr")

    elif name == "photoshop":
        # Crisp Ps Studio badge
        r_box = QRectF(m * 0.85, m * 0.85, s - m * 1.7, s - m * 1.7)
        p.setBrush(QBrush(QColor("#001e36")))
        p.setPen(QPen(QColor("#38bdf8"), sw * 0.82))
        p.drawRoundedRect(r_box, s * 0.18, s * 0.18)
        p.setPen(QColor("#38bdf8"))
        p.setFont(QFont("Segoe UI", int(s * 0.34), QFont.Weight.Black))
        p.drawText(r_box, Qt.AlignmentFlag.AlignCenter, "Ps")

    elif name == "select_all":
        # Crisp dashed selection frame with bold center checkmark
        dash_pen = QPen(c, sw * 0.82, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m, m, w, w), s * 0.12, s * 0.12)
        p.setPen(QPen(c, sw * 1.05, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline(QPolygonF([
            QPointF(m + w * 0.24, cy + w * 0.02),
            QPointF(cx - w * 0.04, cy + w * 0.24),
            QPointF(s - m - w * 0.22, cy - w * 0.20),
        ]))

    elif name == "backup":
        # Crisp Database / AI Memory Shield Backup icon
        eh = w * 0.22
        p.setBrush(QBrush(fill_med))
        p.drawEllipse(QRectF(m + w * 0.08, m, w * 0.84, eh))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(m + w * 0.08, m + eh * 0.5), QPointF(m + w * 0.08, s - m - eh * 0.5))
        p.drawLine(QPointF(s - m - w * 0.08, m + eh * 0.5), QPointF(s - m - w * 0.08, s - m - eh * 0.5))
        p.drawArc(QRectF(m + w * 0.08, cy - eh * 0.5, w * 0.84, eh), 180 * 16, 180 * 16)
        p.drawArc(QRectF(m + w * 0.08, s - m - eh, w * 0.84, eh), 180 * 16, 180 * 16)

    elif name == "hq_raw":
        # Sleek HD / Crystal Lens badge
        r_box = QRectF(m * 0.9, m + w * 0.10, s - m * 1.8, w * 0.80)
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(r_box, s * 0.14, s * 0.14)
        p.setFont(QFont("Segoe UI", int(s * 0.27), QFont.Weight.Black))
        p.drawText(r_box, Qt.AlignmentFlag.AlignCenter, "HQ")

    elif name == "ai_chip":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m + w * 0.12, m + w * 0.12, w * 0.76, w * 0.76), s * 0.10, s * 0.10)
        for frac in (0.36, 0.64):
            p.drawLine(QPointF(s * frac, m), QPointF(s * frac, m + w * 0.12))
            p.drawLine(QPointF(s * frac, s - m - w * 0.12), QPointF(s * frac, s - m))
            p.drawLine(QPointF(m, s * frac), QPointF(m + w * 0.12, s * frac))
            p.drawLine(QPointF(s - m - w * 0.12, s * frac), QPointF(s - m, s * frac))
        p.setFont(QFont("Segoe UI", int(s * 0.25), QFont.Weight.Black))
        p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, "AI")

    elif name == "multicam":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m, m + w * 0.18, w * 0.70, w * 0.56), s * 0.09, s * 0.09)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(m + w * 0.18, m + w * 0.18), QPointF(m + w * 0.25, m + w * 0.06))
        p.drawLine(QPointF(m + w * 0.25, m + w * 0.06), QPointF(m + w * 0.45, m + w * 0.06))
        p.drawLine(QPointF(m + w * 0.45, m + w * 0.06), QPointF(m + w * 0.52, m + w * 0.18))
        p.drawEllipse(QPointF(m + w * 0.35, m + w * 0.46), w * 0.14, w * 0.14)
        p.drawLine(QPointF(m + w * 0.78, m + w * 0.32), QPointF(s - m, m + w * 0.32))
        p.drawLine(QPointF(s - m, m + w * 0.32), QPointF(s - m, s - m - w * 0.10))
        p.drawLine(QPointF(m + w * 0.26, s - m - w * 0.10), QPointF(s - m, s - m - w * 0.10))

    elif name == "hash_num":
        p.drawLine(QPointF(m + w * 0.32, m + w * 0.06), QPointF(m + w * 0.20, s - m - w * 0.06))
        p.drawLine(QPointF(m + w * 0.74, m + w * 0.06), QPointF(m + w * 0.62, s - m - w * 0.06))
        p.drawLine(QPointF(m + w * 0.06, m + w * 0.34), QPointF(s - m - w * 0.06, m + w * 0.34))
        p.drawLine(QPointF(m + w * 0.06, m + w * 0.68), QPointF(s - m - w * 0.06, m + w * 0.68))

    elif name == "compare":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m, m + w * 0.08, w * 0.42, w * 0.84), s * 0.08, s * 0.08)
        p.drawRoundedRect(QRectF(s - m - w * 0.42, m + w * 0.08, w * 0.42, w * 0.84), s * 0.08, s * 0.08)

    elif name == "loupe":
        r = w * 0.35
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QPointF(m + r, m + r), r, r)
        p.drawLine(QPointF(m + r * 1.72, m + r * 1.72), QPointF(s - m, s - m))

    elif name == "peak":
        p.drawPolyline(QPolygonF([
            QPointF(m, s - m - w * 0.08),
            QPointF(m + w * 0.32, m + w * 0.16),
            QPointF(m + w * 0.56, m + w * 0.60),
            QPointF(m + w * 0.76, m + w * 0.26),
            QPointF(s - m, s - m - w * 0.08),
        ]))

    elif name == "palette":
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QRectF(m, m, w, w))
        p.setBrush(QBrush(c))
        p.setPen(Qt.PenStyle.NoPen)
        for dx, dy in [(-0.18, -0.14), (0.04, -0.22), (0.20, -0.06), (-0.16, 0.12)]:
            p.drawEllipse(QPointF(cx + w * dx, cy + w * dy), s * 0.055, s * 0.055)

    elif name == "back":
        p.drawLine(QPointF(s - m, cy), QPointF(m + 2, cy))
        p.drawPolyline(QPolygonF([
            QPointF(m + w * 0.34, m + w * 0.18),
            QPointF(m + 2, cy),
            QPointF(m + w * 0.34, s - m - w * 0.18),
        ]))

    elif name == "info":
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QRectF(m, m, w, w))
        p.drawLine(QPointF(cx, cy - w * 0.04), QPointF(cx, s - m - w * 0.20))
        p.setBrush(QBrush(c))
        p.drawEllipse(QPointF(cx, m + w * 0.26), s * 0.045, s * 0.045)

    elif name in ("refresh", "update"):
        rect_u = QRectF(m + w * 0.06, m + w * 0.06, w * 0.88, w * 0.88)
        p.drawArc(rect_u, 40 * 16, 285 * 16)
        ax, ay = m + w * 0.86, m + w * 0.26
        p.drawLine(QPointF(ax, ay), QPointF(ax - w * 0.22, ay - w * 0.03))
        p.drawLine(QPointF(ax, ay), QPointF(ax - w * 0.02, ay - w * 0.22))

    elif name == "settings":
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QPointF(cx, cy), w * 0.34, w * 0.34)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), w * 0.17, w * 0.17)
        for i in range(8):
            ang = math.radians(i * 45)
            p.drawLine(
                QPointF(cx + math.cos(ang) * w * 0.34, cy + math.sin(ang) * w * 0.34),
                QPointF(cx + math.cos(ang) * w * 0.48, cy + math.sin(ang) * w * 0.48),
            )

    elif name == "help":
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QRectF(m, m, w, w))
        p.setFont(QFont("Segoe UI", int(s * 0.42), QFont.Weight.Bold))
        p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, "?")

    elif name == "clock":
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QRectF(m, m, w, w))
        p.drawLine(QPointF(cx, cy), QPointF(cx, m + w * 0.24))
        p.drawLine(QPointF(cx, cy), QPointF(cx + w * 0.22, cy + w * 0.10))

    elif name == "drive":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m, m + w * 0.20, w, w * 0.60), s * 0.10, s * 0.10)
        p.drawLine(QPointF(m + w * 0.18, cy + w * 0.08), QPointF(m + w * 0.44, cy + w * 0.08))
        p.setBrush(QBrush(c))
        p.drawEllipse(QPointF(s - m - w * 0.20, cy + w * 0.08), s * 0.042, s * 0.042)

    elif name == "sdcard":
        path = QPainterPath()
        path.moveTo(m + w * 0.28, m)
        path.lineTo(s - m - w * 0.12, m)
        path.lineTo(s - m - w * 0.12, s - m)
        path.lineTo(m + w * 0.12, s - m)
        path.lineTo(m + w * 0.12, m + w * 0.22)
        path.closeSubpath()
        p.setBrush(QBrush(fill_soft))
        p.drawPath(path)
        p.drawLine(QPointF(cx, m + w * 0.14), QPointF(cx, m + w * 0.34))
        p.drawLine(QPointF(cx + w * 0.18, m + w * 0.14), QPointF(cx + w * 0.18, m + w * 0.34))

    elif name == "star":
        pts = []
        r_out, r_in = w * 0.48, w * 0.22
        for i in range(10):
            a = math.radians(-90 + i * 36)
            r = r_out if i % 2 == 0 else r_in
            pts.append(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)))
        p.setBrush(QBrush(c))
        p.drawPolygon(QPolygonF(pts))

    elif name == "sliders":
        for yf, xf in ((0.24, 0.32), (0.50, 0.68), (0.76, 0.42)):
            y = m + w * yf
            p.drawLine(QPointF(m, y), QPointF(s - m, y))
            p.setBrush(QBrush(c))
            p.drawEllipse(QPointF(m + w * xf, y), s * 0.075, s * 0.075)

    elif name == "edit_app":
        p.drawRoundedRect(QRectF(m, m + w * 0.14, w * 0.72, w * 0.76), s * 0.09, s * 0.09)
        p.drawLine(QPointF(cx, cy), QPointF(s - m, m))
        p.drawPolyline(QPolygonF([
            QPointF(s - m - w * 0.26, m),
            QPointF(s - m, m),
            QPointF(s - m, m + w * 0.26),
        ]))

    elif name == "check":
        p.drawPolyline(QPolygonF([
            QPointF(m + w * 0.10, cy + w * 0.04),
            QPointF(cx - w * 0.08, s - m - w * 0.14),
            QPointF(s - m - w * 0.06, m + w * 0.18),
        ]))

    elif name == "x_close":
        p.drawLine(QPointF(m + w * 0.18, m + w * 0.18), QPointF(s - m - w * 0.18, s - m - w * 0.18))
        p.drawLine(QPointF(s - m - w * 0.18, m + w * 0.18), QPointF(m + w * 0.18, s - m - w * 0.18))

    elif name == "home":
        roof = QPolygonF([
            QPointF(m, cy + w * 0.02),
            QPointF(cx, m + w * 0.02),
            QPointF(s - m, cy + w * 0.02),
        ])
        body = QPainterPath()
        body.moveTo(m + w * 0.14, cy - w * 0.02)
        body.lineTo(m + w * 0.14, s - m)
        body.lineTo(s - m - w * 0.14, s - m)
        body.lineTo(s - m - w * 0.14, cy - w * 0.02)
        p.setBrush(QBrush(fill_soft))
        p.drawPath(body)
        p.drawPolyline(roof)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(cx - w * 0.13, s - m - w * 0.34, w * 0.26, w * 0.34), s * 0.05, s * 0.05)

    elif name == "teach":
        p.drawLine(QPointF(m + w * 0.14, s - m - w * 0.14), QPointF(s - m - w * 0.16, m + w * 0.16))
        p.drawLine(QPointF(s - m - w * 0.34, m + w * 0.08), QPointF(s - m - w * 0.08, m + w * 0.34))
        p.drawLine(QPointF(m + w * 0.08, s - m - w * 0.08), QPointF(m + w * 0.24, s - m - w * 0.12))
        p.drawLine(QPointF(m + w * 0.08, s - m - w * 0.08), QPointF(m + w * 0.12, s - m - w * 0.24))

    elif name == "download":
        p.drawLine(QPointF(cx, m + 1), QPointF(cx, s * 0.66))
        p.drawPolyline(QPolygonF([
            QPointF(cx - w * 0.24, s * 0.44),
            QPointF(cx, s * 0.66),
            QPointF(cx + w * 0.24, s * 0.44),
        ]))
        p.drawLine(QPointF(m, s - m), QPointF(s - m, s - m))


    elif name == "crop":
        p.drawLine(QPointF(m + w * 0.22, m), QPointF(m + w * 0.22, s - m - w * 0.22))
        p.drawLine(QPointF(m + w * 0.22, s - m - w * 0.22), QPointF(s - m, s - m - w * 0.22))
        p.drawLine(QPointF(m, m + w * 0.22), QPointF(s - m - w * 0.22, m + w * 0.22))
        p.drawLine(QPointF(s - m - w * 0.22, m + w * 0.22), QPointF(s - m - w * 0.22, s - m))

    elif name == "develop":
        # Sun/Tone sliders hybrid icon
        for yf, xf in ((0.22, 0.65), (0.50, 0.34), (0.78, 0.58)):
            y = m + w * yf
            p.drawLine(QPointF(m, y), QPointF(s - m, y))
            p.setBrush(QBrush(c))
            p.drawEllipse(QPointF(m + w * xf, y), s * 0.08, s * 0.08)

    elif name == "lock":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m + w * 0.14, cy - w * 0.04, w * 0.72, w * 0.54), s * 0.09, s * 0.09)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(m + w * 0.26, m + w * 0.04, w * 0.48, w * 0.52), 0, 180 * 16)
        p.drawLine(QPointF(m + w * 0.26, m + w * 0.30), QPointF(m + w * 0.26, cy - w * 0.04))
        p.drawLine(QPointF(s - m - w * 0.26, m + w * 0.30), QPointF(s - m - w * 0.26, cy - w * 0.04))

    elif name == "unlock":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m + w * 0.14, cy - w * 0.04, w * 0.72, w * 0.54), s * 0.09, s * 0.09)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(m + w * 0.26, m + w * 0.04, w * 0.48, w * 0.52), 25 * 16, 155 * 16)
        p.drawLine(QPointF(m + w * 0.26, m + w * 0.30), QPointF(m + w * 0.26, cy - w * 0.04))

    elif name == "copy":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m + w * 0.26, m + w * 0.26, w * 0.68, w * 0.68), s * 0.09, s * 0.09)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(m + w * 0.18, m + w * 0.74), QPointF(m + w * 0.06, m + w * 0.74))
        p.drawLine(QPointF(m + w * 0.06, m + w * 0.74), QPointF(m + w * 0.06, m + w * 0.06))
        p.drawLine(QPointF(m + w * 0.06, m + w * 0.06), QPointF(m + w * 0.74, m + w * 0.06))
        p.drawLine(QPointF(m + w * 0.74, m + w * 0.06), QPointF(m + w * 0.74, m + w * 0.18))

    elif name == "paste":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m + w * 0.12, m + w * 0.16, w * 0.76, w * 0.80), s * 0.09, s * 0.09)
        p.setBrush(QBrush(c))
        p.drawRoundedRect(QRectF(cx - w * 0.18, m + w * 0.04, w * 0.36, w * 0.18), s * 0.05, s * 0.05)

    elif name == "compare_ba":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m, m + w * 0.10, w, w * 0.80), s * 0.09, s * 0.09)
        p.drawLine(QPointF(cx, m + w * 0.02), QPointF(cx, s - m - w * 0.02))

    elif name == "auto_level":
        p.drawLine(QPointF(m, cy), QPointF(s - m, cy))
        p.setBrush(QBrush(fill_med))
        p.drawEllipse(QPointF(cx, cy), w * 0.18, w * 0.18)

    elif name == "save_fast":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m + w * 0.06, m + w * 0.06, w * 0.88, w * 0.88), s * 0.10, s * 0.10)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(m + w * 0.24, m + w * 0.08, w * 0.44, w * 0.28))
        p.drawRect(QRectF(m + w * 0.22, m + w * 0.54, w * 0.56, w * 0.38))

    elif name == "prev":
        p.drawPolyline(QPolygonF([
            QPointF(cx + w * 0.16, m + w * 0.16),
            QPointF(cx - w * 0.18, cy),
            QPointF(cx + w * 0.16, s - m - w * 0.16),
        ]))

    elif name == "next":
        p.drawPolyline(QPolygonF([
            QPointF(cx - w * 0.16, m + w * 0.16),
            QPointF(cx + w * 0.18, cy),
            QPointF(cx - w * 0.16, s - m - w * 0.16),
        ]))

    elif name == "grid_studio":
        p.setBrush(QBrush(fill_soft))
        g_sz = w * 0.42
        g_r = s * 0.06
        p.drawRoundedRect(QRectF(m, m, g_sz, g_sz), g_r, g_r)
        p.drawRoundedRect(QRectF(s - m - g_sz, m, g_sz, g_sz), g_r, g_r)
        p.drawRoundedRect(QRectF(m, s - m - g_sz, g_sz, g_sz), g_r, g_r)
        p.drawRoundedRect(QRectF(s - m - g_sz, s - m - g_sz, g_sz, g_sz), g_r, g_r)

    elif name == "forward":
        p.drawLine(QPointF(m, cy), QPointF(s - m - 2, cy))
        p.drawPolyline(QPolygonF([
            QPointF(s - m - w * 0.34, m + w * 0.18),
            QPointF(s - m - 2, cy),
            QPointF(s - m - w * 0.34, s - m - w * 0.18),
        ]))

    elif name == "plus":
        p.drawLine(QPointF(cx, m + w * 0.12), QPointF(cx, s - m - w * 0.12))
        p.drawLine(QPointF(m + w * 0.12, cy), QPointF(s - m - w * 0.12, cy))

    elif name == "fullscreen":
        arm = w * 0.28
        p.drawPolyline(QPolygonF([QPointF(m, m + arm), QPointF(m, m), QPointF(m + arm, m)]))
        p.drawPolyline(QPolygonF([QPointF(s - m - arm, m), QPointF(s - m, m), QPointF(s - m, m + arm)]))
        p.drawPolyline(QPolygonF([QPointF(m, s - m - arm), QPointF(m, s - m), QPointF(m + arm, s - m)]))
        p.drawPolyline(QPolygonF([QPointF(s - m - arm, s - m), QPointF(s - m, s - m), QPointF(s - m, s - m - arm)]))

    elif name == "camera":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m, m + w * 0.20, w, w * 0.66), s * 0.10, s * 0.10)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(m + w * 0.26, m + w * 0.20), QPointF(m + w * 0.36, m + w * 0.06))
        p.drawLine(QPointF(m + w * 0.36, m + w * 0.06), QPointF(s - m - w * 0.36, m + w * 0.06))
        p.drawLine(QPointF(s - m - w * 0.36, m + w * 0.06), QPointF(s - m - w * 0.26, m + w * 0.20))
        p.drawEllipse(QPointF(cx, cy + w * 0.04), w * 0.19, w * 0.19)

    elif name == "bug":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(cx - w * 0.25, m + w * 0.26, w * 0.50, w * 0.62), w * 0.25, w * 0.25)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(cx - w * 0.16, m + w * 0.10, w * 0.32, w * 0.28), 0, 180 * 16)
        p.drawLine(QPointF(cx, m + w * 0.32), QPointF(cx, s - m - w * 0.12))
        p.drawLine(QPointF(cx - w * 0.08, m + w * 0.12), QPointF(cx - w * 0.22, m))
        p.drawLine(QPointF(cx + w * 0.08, m + w * 0.12), QPointF(cx + w * 0.22, m))
        for dy in (0.40, 0.58, 0.76):
            yy = m + w * dy
            p.drawLine(QPointF(cx - w * 0.25, yy), QPointF(m, yy + (w * 0.06 if dy > 0.5 else -w * 0.04)))
            p.drawLine(QPointF(cx + w * 0.25, yy), QPointF(s - m, yy + (w * 0.06 if dy > 0.5 else -w * 0.04)))

    elif name == "monitor":
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(m, m + w * 0.08, w, w * 0.64), s * 0.09, s * 0.09)
        p.drawLine(QPointF(cx, m + w * 0.72), QPointF(cx, s - m - w * 0.08))
        p.drawLine(QPointF(cx - w * 0.24, s - m - w * 0.08), QPointF(cx + w * 0.24, s - m - w * 0.08))

    p.end()
    ic = QIcon(pm)
    _ICON_CACHE[key] = ic
    return ic
