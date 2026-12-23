# -*- coding: utf-8 -*-
"""
CNT Pick v6.2 — Lightroom-Style Quick Develop Engine, Crop & Straighten & Windows Default Viewer
  - Tone: Exposure, Contrast, Highlights, Shadows, Whites, Blacks
  - Presence: Texture, Clarity, Dehaze, Vibrance, Saturation
  - Crop & Straighten: Aspect Ratio + Lock, Angle + Auto Straighten, Constrain to Image, Tool Overlay
  - Non-Destructive Adobe Camera Raw XMP (crs:*) persistence
  - HKCU Windows Default Image Viewer Registration (No Admin needed!)
"""

from __future__ import annotations

import copy
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

try:
    from PySide6.QtCore import QEvent, QSize, Qt, Signal
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import (
        QButtonGroup,
        QCheckBox,
        QComboBox,
        QDoubleSpinBox,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QSlider,
        QSpinBox,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )
    from ui_icons import make_icon
    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False


# ---------------------------------------------------------------------------
# 1. Data Model: Lightroom-Compatible Non-Destructive Develop Parameters
# ---------------------------------------------------------------------------

ASPECT_PRESETS: List[Tuple[str, str, Optional[float]]] = [
    ("original", "Original", None),
    ("free",     "Tự do (Free)", None),
    ("1:1",      "1 × 1 (Vuông)", 1.0),
    ("4:5",      "4 × 5 / 8 × 10", 4.0 / 5.0),
    ("2:3",      "2 × 3 (Đứng)", 2.0 / 3.0),
    ("3:2",      "3 × 2 (Ngang)", 3.0 / 2.0),
    ("4:3",      "4 × 3", 4.0 / 3.0),
    ("5:7",      "5 × 7", 5.0 / 7.0),
    ("16:9",     "16 × 9 (Widescreen)", 16.0 / 9.0),
    ("9:16",     "9 × 16 (Story/Reels)", 9.0 / 16.0),
]


@dataclass
class DevelopParams:
    # Tone (Lightroom Basic panel)
    exposure: float = 0.0       # -4.00 .. +4.00 EV
    contrast: float = 0.0       # -100 .. +100
    highlights: float = 0.0     # -100 .. +100
    shadows: float = 0.0        # -100 .. +100
    whites: float = 0.0         # -100 .. +100
    blacks: float = 0.0         # -100 .. +100
    # Presence
    texture: float = 0.0        # -100 .. +100
    clarity: float = 0.0        # -100 .. +100
    dehaze: float = 0.0         # -100 .. +100
    vibrance: float = 0.0       # -100 .. +100
    saturation: float = 0.0     # -100 .. +100
    # Crop & Straighten (normalized 0.0 .. 1.0 in image space)
    crop_left: float = 0.0
    crop_top: float = 0.0
    crop_right: float = 1.0
    crop_bottom: float = 1.0
    crop_angle: float = 0.0     # -45.00 .. +45.00 degrees
    crop_aspect: str = "original"
    crop_locked: bool = True
    crop_constrain: bool = True
    crop_overlay: str = "always"  # always, auto, never

    def clone(self) -> "DevelopParams":
        return copy.deepcopy(self)

    def has_tone_edits(self) -> bool:
        return any(
            abs(v) > 1e-4
            for v in (
                self.exposure,
                self.contrast,
                self.highlights,
                self.shadows,
                self.whites,
                self.blacks,
                self.texture,
                self.clarity,
                self.dehaze,
                self.vibrance,
                self.saturation,
            )
        )

    def has_crop_edits(self) -> bool:
        return (
            abs(self.crop_angle) > 0.01
            or self.crop_left > 0.001
            or self.crop_top > 0.001
            or self.crop_right < 0.999
            or self.crop_bottom < 0.999
        )

    def is_identity(self) -> bool:
        return (not self.has_tone_edits()) and (not self.has_crop_edits())

    def reset_tone(self) -> None:
        self.exposure = 0.0
        self.contrast = 0.0
        self.highlights = 0.0
        self.shadows = 0.0
        self.whites = 0.0
        self.blacks = 0.0
        self.texture = 0.0
        self.clarity = 0.0
        self.dehaze = 0.0
        self.vibrance = 0.0
        self.saturation = 0.0

    def reset_crop(self) -> None:
        self.crop_left = 0.0
        self.crop_top = 0.0
        self.crop_right = 1.0
        self.crop_bottom = 1.0
        self.crop_angle = 0.0
        self.crop_aspect = "original"
        self.crop_locked = True

    def reset_all(self) -> None:
        self.reset_tone()
        self.reset_crop()

    def copy_tone_from(self, other: "DevelopParams") -> None:
        self.exposure = other.exposure
        self.contrast = other.contrast
        self.highlights = other.highlights
        self.shadows = other.shadows
        self.whites = other.whites
        self.blacks = other.blacks
        self.texture = other.texture
        self.clarity = other.clarity
        self.dehaze = other.dehaze
        self.vibrance = other.vibrance
        self.saturation = other.saturation

    def to_xmp_crs_lines(self) -> List[str]:
        """Serializes Tone, Presence & Crop into standard Adobe Camera Raw crs:* XMP attributes."""
        out: List[str] = []
        if self.is_identity():
            return out
        out.append('   crs:HasSettings="True"')
        if abs(self.exposure) > 1e-4:
            out.append(f'   crs:Exposure2012="{self.exposure:+.2f}"')
        int_fields = [
            ("Contrast2012", self.contrast),
            ("Highlights2012", self.highlights),
            ("Shadows2012", self.shadows),
            ("Whites2012", self.whites),
            ("Blacks2012", self.blacks),
            ("Texture", self.texture),
            ("Clarity2012", self.clarity),
            ("Dehaze", self.dehaze),
            ("Vibrance", self.vibrance),
            ("Saturation", self.saturation),
        ]
        for k, v in int_fields:
            iv = int(round(v))
            if iv != 0:
                out.append(f'   crs:{k}="{iv:+d}"')
        if self.has_crop_edits():
            out.append('   crs:HasCrop="True"')
            out.append(f'   crs:CropLeft="{self.crop_left:.6f}"')
            out.append(f'   crs:CropTop="{self.crop_top:.6f}"')
            out.append(f'   crs:CropRight="{self.crop_right:.6f}"')
            out.append(f'   crs:CropBottom="{self.crop_bottom:.6f}"')
            out.append(f'   crs:CropAngle="{self.crop_angle:.4f}"')
            out.append(f'   crs:CropConstrainToWarp="{1 if self.crop_constrain else 0}"')
        return out

    @classmethod
    def from_xmp_text(cls, txt: str) -> "DevelopParams":
        p = cls()
        if not txt or "crs:" not in txt:
            return p

        def _f(name: str, default: float = 0.0) -> float:
            m = re.search(rf'crs:{name}\s*=\s*"([+-]?\d+(?:\.\d+)?)"', txt)
            if m:
                try:
                    return float(m.group(1))
                except Exception:
                    return default
            return default

        p.exposure = float(np.clip(_f("Exposure2012", 0.0), -4.0, 4.0))
        p.contrast = float(np.clip(_f("Contrast2012", 0.0), -100.0, 100.0))
        p.highlights = float(np.clip(_f("Highlights2012", 0.0), -100.0, 100.0))
        p.shadows = float(np.clip(_f("Shadows2012", 0.0), -100.0, 100.0))
        p.whites = float(np.clip(_f("Whites2012", 0.0), -100.0, 100.0))
        p.blacks = float(np.clip(_f("Blacks2012", 0.0), -100.0, 100.0))
        p.texture = float(np.clip(_f("Texture", 0.0), -100.0, 100.0))
        p.clarity = float(np.clip(_f("Clarity2012", 0.0), -100.0, 100.0))
        p.dehaze = float(np.clip(_f("Dehaze", 0.0), -100.0, 100.0))
        p.vibrance = float(np.clip(_f("Vibrance", 0.0), -100.0, 100.0))
        p.saturation = float(np.clip(_f("Saturation", 0.0), -100.0, 100.0))

        if 'crs:HasCrop="True"' in txt or 'crs:HasCrop="true"' in txt:
            l_v = float(np.clip(_f("CropLeft", 0.0), 0.0, 0.95))
            t_v = float(np.clip(_f("CropTop", 0.0), 0.0, 0.95))
            r_v = float(np.clip(_f("CropRight", 1.0), 0.05, 1.0))
            b_v = float(np.clip(_f("CropBottom", 1.0), 0.05, 1.0))
            if r_v - l_v >= 0.04 and b_v - t_v >= 0.04:
                p.crop_left, p.crop_top, p.crop_right, p.crop_bottom = l_v, t_v, r_v, b_v
            p.crop_angle = float(np.clip(_f("CropAngle", 0.0), -45.0, 45.0))
            m_c = re.search(r'crs:CropConstrainToWarp\s*=\s*"(\d+)"', txt)
            if m_c:
                p.crop_constrain = (m_c.group(1) != "0")
        return p


# ---------------------------------------------------------------------------
# 2. High-Speed Photographic Tone, Presence & Crop Processing Engine (CV_32F)
# ---------------------------------------------------------------------------

def compute_inscribed_box_norm(w: int, h: int, angle_deg: float) -> Tuple[float, float, float, float]:
    """
    Returns (left, top, right, bottom) in normalized [0..1] coordinates of the largest
    axis-aligned rectangle that fits completely inside a w×h image rotated by angle_deg
    (so Constrain to Image eliminates black corners cleanly!).
    """
    ang = abs(float(angle_deg)) % 180.0
    if ang > 90.0:
        ang = 180.0 - ang
    if ang < 1e-4 or w <= 0 or h <= 0:
        return (0.0, 0.0, 1.0, 1.0)

    rad = math.radians(ang)
    sin_a = math.sin(rad)
    cos_a = math.cos(rad)
    fw, fh = float(w), float(h)
    width_is_longer = fw >= fh
    side_long = fw if width_is_longer else fh
    side_short = fh if width_is_longer else fw

    if side_short <= 2.0 * sin_a * cos_a * side_long or abs(sin_a - cos_a) < 1e-6:
        x = 0.5 * side_short
        wr = (x / sin_a) if width_is_longer else (x / cos_a)
        hr = (x / cos_a) if width_is_longer else (x / sin_a)
    else:
        cos_2a = cos_a * cos_a - sin_a * sin_a
        wr = (fw * cos_a - fh * sin_a) / cos_2a
        hr = (fh * cos_a - fw * sin_a) / cos_2a

    wr = max(1.0, min(fw, wr))
    hr = max(1.0, min(fh, hr))
    dx = (fw - wr) / (2.0 * fw)
    dy = (fh - hr) / (2.0 * fh)
    return (dx, dy, 1.0 - dx, 1.0 - dy)


def constrain_crop_to_inscribed(
    params: DevelopParams,
    img_w: int,
    img_h: int,
) -> Tuple[float, float, float, float]:
    """Clamps/shrinks the crop box cleanly inside the inscribed rotated image rectangle."""
    bl, bt, br, bb = compute_inscribed_box_norm(img_w, img_h, params.crop_angle)
    bw = max(0.05, br - bl)
    bh = max(0.05, bb - bt)

    l_v = max(bl, min(br - 0.04, params.crop_left))
    t_v = max(bt, min(bb - 0.04, params.crop_top))
    r_v = max(l_v + 0.04, min(br, params.crop_right))
    b_v = max(t_v + 0.04, min(bb, params.crop_bottom))

    # If user kept full frame and rotated, neatly adopt the inscribed bounds
    if params.crop_left <= 0.002 and params.crop_top <= 0.002 and params.crop_right >= 0.998 and params.crop_bottom >= 0.998:
        return (bl, bt, br, bb)

    # Preserve aspect ratio if locked and clamping shrunk one axis
    cw = r_v - l_v
    ch = b_v - t_v
    if cw > bw:
        cw = bw
    if ch > bh:
        ch = bh
    cx = max(bl + cw * 0.5, min(br - cw * 0.5, 0.5 * (l_v + r_v)))
    cy = max(bt + ch * 0.5, min(bb - ch * 0.5, 0.5 * (t_v + b_v)))
    return (cx - cw * 0.5, cy - ch * 0.5, cx + cw * 0.5, cy + ch * 0.5)


def apply_tone_and_presence_rgb(
    rgb: np.ndarray,
    params: DevelopParams,
    fast_preview: bool = False,
) -> np.ndarray:
    """
    Fast, photographic float32 Lightroom Basic Tone & Presence processor.
    Works on RGB uint8 arrays; preserves natural skin tones & avoids harsh highlight clipping.
    """
    if rgb is None or rgb.size == 0 or not params.has_tone_edits():
        return rgb

    h, w = rgb.shape[:2]
    img = rgb.astype(np.float32) * np.float32(1.0 / 255.0)

    # 1. Exposure (Photographic EV gain with soft shoulder highlight protection)
    if abs(params.exposure) > 1e-4:
        ev = float(np.clip(params.exposure, -4.0, 4.0))
        gain = np.float32(2.0 ** (ev * 0.85))
        if ev > 0.0:
            # Soft shoulder above 0.78 prevents harsh blown highlights
            img_lin = img * gain
            over = np.maximum(np.float32(0.0), img_lin - np.float32(0.78))
            img = np.where(img_lin > 0.78, np.float32(0.78) + over / (np.float32(1.0) + over * np.float32(2.6)), img_lin)
            img = np.clip(img, 0.0, 1.0)
        else:
            img = np.clip(img * gain, 0.0, 1.0)

    # 2. Dehaze (Atmospheric haze removal / veil)
    if abs(params.dehaze) > 0.5:
        dh = float(np.clip(params.dehaze, -100.0, 100.0)) / 100.0
        dark_ch = np.min(img, axis=2)
        ds = max(8, int(min(h, w) * (0.018 if fast_preview else 0.025)))
        if ds % 2 == 0:
            ds += 1
        dark_smooth = cv2.GaussianBlur(np.ascontiguousarray(dark_ch, dtype=np.float32), (0, 0), sigmaX=max(2.0, ds * 0.45))
        if dh > 0.0:
            atm = np.float32(min(0.98, max(0.72, float(np.percentile(dark_smooth, 98)))))
            t_map = np.clip(np.float32(1.0) - np.float32(dh * 0.62) * (dark_smooth / atm), np.float32(0.28), np.float32(1.0))
            img = np.clip((img - atm) / t_map[:, :, None] + atm, 0.0, 1.0)
            # Subtle clarity/depth boost proportional to positive dehaze
            img = np.clip(img * (1.0 + dh * 0.06) - dh * 0.03, 0.0, 1.0)
        else:
            veil = np.float32(abs(dh) * 0.36)
            img = np.clip(img * (np.float32(1.0) - veil) + np.float32(0.86) * veil, 0.0, 1.0)

    # 3. Highlights, Shadows, Whites, Blacks (Luminance-preserving parametric tone zones!)
    if any(abs(v) > 0.5 for v in (params.highlights, params.shadows, params.whites, params.blacks)):
        y = np.ascontiguousarray(
            np.float32(0.299) * img[:, :, 0] + np.float32(0.587) * img[:, :, 1] + np.float32(0.114) * img[:, :, 2],
            dtype=np.float32,
        )
        # Smooth local luminance for halo-free Highlights & Shadows recovery
        sig_loc = max(4.0, min(h, w) * (0.015 if fast_preview else 0.022))
        y_loc = cv2.GaussianBlur(y, (0, 0), sigmaX=sig_loc)

        delta_y = np.zeros_like(y, dtype=np.float32)

        if abs(params.highlights) > 0.5:
            hl = float(np.clip(params.highlights, -100.0, 100.0)) / 100.0
            # Targets upper tones [0.45..1.0], peaking smoothly near 0.78
            w_hl = np.clip((y_loc - np.float32(0.42)) / np.float32(0.58), 0.0, 1.0)
            w_hl = w_hl * w_hl * (np.float32(1.12) - np.float32(0.32) * w_hl)
            delta_y += np.float32(hl * 0.30) * w_hl

        if abs(params.shadows) > 0.5:
            sh = float(np.clip(params.shadows, -100.0, 100.0)) / 100.0
            # Targets lower tones [0.0..0.58], peaking smoothly near 0.22
            w_sh = np.clip((np.float32(0.58) - y_loc) / np.float32(0.58), 0.0, 1.0)
            w_sh = w_sh * w_sh * (np.float32(0.25) + np.float32(0.75) * np.sqrt(np.maximum(y_loc, np.float32(0.01))))
            delta_y += np.float32(sh * 0.36) * w_sh

        if abs(params.whites) > 0.5:
            wh = float(np.clip(params.whites, -100.0, 100.0)) / 100.0
            w_wh = np.clip((y - np.float32(0.65)) / np.float32(0.35), 0.0, 1.0)
            w_wh = w_wh * w_wh
            delta_y += np.float32(wh * 0.24) * w_wh

        if abs(params.blacks) > 0.5:
            bl = float(np.clip(params.blacks, -100.0, 100.0)) / 100.0
            w_bl = np.clip((np.float32(0.35) - y) / np.float32(0.35), 0.0, 1.0)
            w_bl = w_bl * w_bl
            delta_y += np.float32(bl * 0.22) * w_bl

        y_new = np.clip(y + delta_y, 0.0, 1.0)
        # Apply tonal shift via color-preserving luminance ratio (keeps hues faithful!)
        ratio = (y_new + np.float32(0.015)) / (y + np.float32(0.015))
        ratio = np.clip(ratio, np.float32(0.25), np.float32(3.2))
        img = np.clip(img * ratio[:, :, None], 0.0, 1.0)

    # 4. Contrast (Smooth S-curve centered around midtone 0.5)
    if abs(params.contrast) > 0.5:
        c = float(np.clip(params.contrast, -100.0, 100.0)) / 100.0
        # Smooth trigonometric S-curve (positive increases contrast, negative softens/flattens like LR)
        s_term = np.sin(np.float32(2.0 * math.pi) * img) * np.float32(-c * 0.095)
        lin_gain = np.float32(1.0 + c * 0.30)
        img = np.clip((img - np.float32(0.5)) * lin_gain + np.float32(0.5) + s_term, 0.0, 1.0)

    # 5. Texture & Clarity (Multi-scale luminance-only local detail — zero color fringing!)
    if abs(params.texture) > 0.5 or abs(params.clarity) > 0.5:
        y = np.ascontiguousarray(
            np.float32(0.299) * img[:, :, 0] + np.float32(0.587) * img[:, :, 1] + np.float32(0.114) * img[:, :, 2],
            dtype=np.float32,
        )
        detail_add = np.zeros_like(y, dtype=np.float32)
        scale_ref = max(600.0, float(max(h, w))) / 1600.0

        if abs(params.texture) > 0.5:
            tx = float(np.clip(params.texture, -100.0, 100.0)) / 100.0
            sig_tx = max(0.9, 1.65 * scale_ref)
            y_tx = cv2.GaussianBlur(y, (0, 0), sigmaX=sig_tx)
            hp_tx = y - y_tx
            # Weight out extreme noise in deep blacks
            w_tx = np.clip(y * np.float32(3.0), 0.15, 1.0)
            detail_add += hp_tx * np.float32(tx * 0.85) * w_tx

        if abs(params.clarity) > 0.5:
            cl = float(np.clip(params.clarity, -100.0, 100.0)) / 100.0
            sig_cl = max(5.0, (12.0 if fast_preview else 18.0) * scale_ref)
            y_cl = cv2.GaussianBlur(y, (0, 0), sigmaX=sig_cl)
            hp_cl = y - y_cl
            # Midtone bell weight (Lightroom Clarity targets midtones, protects sky/blacks)
            w_mid = np.clip(np.float32(4.0) * y * (np.float32(1.0) - y), 0.15, 1.0)
            detail_add += hp_cl * np.float32(cl * 0.52) * w_mid

        y_out = np.clip(y + detail_add, 0.0, 1.0)
        ratio_d = (y_out + np.float32(0.02)) / (y + np.float32(0.02))
        ratio_d = np.clip(ratio_d, np.float32(0.55), np.float32(1.75))
        img = np.clip(img * ratio_d[:, :, None], 0.0, 1.0)

    # 6. Vibrance & Saturation (Skin-safe perceptual Vibrance + uniform Saturation)
    if abs(params.vibrance) > 0.5 or abs(params.saturation) > 0.5:
        y = (
            np.float32(0.299) * img[:, :, 0]
            + np.float32(0.587) * img[:, :, 1]
            + np.float32(0.114) * img[:, :, 2]
        )
        max_c = np.max(img, axis=2)
        min_c = np.min(img, axis=2)
        cur_sat = (max_c - min_c) / np.maximum(max_c, np.float32(1e-4))

        sat_mult = np.ones_like(y, dtype=np.float32)

        if abs(params.vibrance) > 0.5:
            vib = float(np.clip(params.vibrance, -100.0, 100.0)) / 100.0
            # Soft skin protection: warm red-orange pixels (R > G > B) receive gentler vibrance boost
            skin_mask = np.clip((img[:, :, 0] - img[:, :, 1]) * np.float32(4.0), 0.0, 1.0) * np.clip(
                (img[:, :, 1] - img[:, :, 2]) * np.float32(4.0), 0.0, 1.0
            )
            skin_atten = np.float32(1.0) - np.float32(0.55) * skin_mask
            low_sat_w = (np.float32(1.0) - cur_sat) ** np.float32(1.15)
            sat_mult *= np.maximum(np.float32(0.0), np.float32(1.0) + np.float32(vib * 0.95) * low_sat_w * skin_atten)

        if abs(params.saturation) > 0.5:
            sat = float(np.clip(params.saturation, -100.0, 100.0)) / 100.0
            sat_mult *= np.float32(max(0.0, 1.0 + sat))

        img = np.clip(y[:, :, None] + (img - y[:, :, None]) * sat_mult[:, :, None], 0.0, 1.0)

    return np.clip(np.rint(img * np.float32(255.0)), 0.0, 255.0).astype(np.uint8)


def rotate_rgb_center(rgb: np.ndarray, angle_deg: float, fast_preview: bool = False) -> np.ndarray:
    """Rotates RGB image cleanly around center (positive angle_deg = clockwise straighten like Lightroom)."""
    if rgb is None or rgb.size == 0 or abs(angle_deg) < 0.01:
        return rgb
    h, w = rgb.shape[:2]
    # OpenCV getRotationMatrix2D uses counter-clockwise positive; Lightroom Angle uses clockwise positive
    M = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), -float(angle_deg), 1.0)
    interp = cv2.INTER_LINEAR if fast_preview else cv2.INTER_CUBIC
    return cv2.warpAffine(
        rgb,
        M,
        (w, h),
        flags=interp,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(10, 12, 16),
    )


def apply_crop_and_straighten_rgb(
    rgb: np.ndarray,
    params: DevelopParams,
    fast_preview: bool = False,
) -> np.ndarray:
    if rgb is None or rgb.size == 0 or not params.has_crop_edits():
        return rgb
    out = rotate_rgb_center(rgb, params.crop_angle, fast_preview=fast_preview)
    h, w = out.shape[:2]
    if params.crop_constrain and abs(params.crop_angle) >= 0.01:
        l_n, t_n, r_n, b_n = constrain_crop_to_inscribed(params, w, h)
    else:
        l_n, t_n, r_n, b_n = params.crop_left, params.crop_top, params.crop_right, params.crop_bottom

    x1 = max(0, min(w - 2, int(round(l_n * w))))
    y1 = max(0, min(h - 2, int(round(t_n * h))))
    x2 = max(x1 + 2, min(w, int(round(r_n * w))))
    y2 = max(y1 + 2, min(h, int(round(b_n * h))))
    if x1 == 0 and y1 == 0 and x2 == w and y2 == h:
        return out
    return np.ascontiguousarray(out[y1:y2, x1:x2])


def apply_develop_rgb(
    rgb: np.ndarray,
    params: Optional[DevelopParams],
    apply_crop: bool = True,
    fast_preview: bool = False,
) -> np.ndarray:
    if rgb is None or rgb.size == 0 or params is None or params.is_identity():
        return rgb
    out = apply_tone_and_presence_rgb(rgb, params, fast_preview=fast_preview)
    if apply_crop and params.has_crop_edits():
        out = apply_crop_and_straighten_rgb(out, params, fast_preview=fast_preview)
    return out


def auto_detect_straighten_angle(rgb: np.ndarray) -> float:
    """
    Fast Auto-Straighten detector (inspired by Lightroom Crop Auto):
    Finds dominant near-horizontal & near-vertical structural edges using probabilistic Hough
    and returns the corrective angle in degrees within [-15.0, +15.0].
    """
    if rgb is None or rgb.size == 0:
        return 0.0
    h, w = rgb.shape[:2]
    scale = min(1.0, 960.0 / float(max(w, h)))
    sw, sh = max(64, int(w * scale)), max(64, int(h * scale))
    small = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA) if scale < 1.0 else rgb
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blur, 55, 145)
    min_len = max(32, int(min(sw, sh) * 0.08))
    lines = cv2.HoughLinesP(edges, 1, math.pi / 720.0, threshold=45, minLineLength=min_len, maxLineGap=10)
    if lines is None or len(lines) == 0:
        return 0.0

    angles: List[float] = []
    weights: List[float] = []
    for ln in lines[:, 0, :]:
        x1, y1, x2, y2 = float(ln[0]), float(ln[1]), float(ln[2]), float(ln[3])
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < min_len:
            continue
        deg = math.degrees(math.atan2(dy, dx))
        # Normalize deviation relative to nearest 0° (horizontal) or 90° (vertical)
        dev_h = deg
        if dev_h > 90.0:
            dev_h -= 180.0
        elif dev_h < -90.0:
            dev_h += 180.0

        if abs(dev_h) <= 15.0:
            angles.append(-dev_h)
            weights.append(length * 1.15)
        elif abs(abs(dev_h) - 90.0) <= 15.0:
            dev_v = (90.0 - dev_h) if dev_h > 0 else (-90.0 - dev_h)
            angles.append(dev_v)
            weights.append(length)

    if not angles:
        return 0.0

    # Weighted median + consensus cluster around dominant tilt
    arr_a = np.array(angles, dtype=np.float32)
    arr_w = np.array(weights, dtype=np.float32)
    order = np.argsort(arr_a)
    arr_a = arr_a[order]
    arr_w = arr_w[order]
    cdf = np.cumsum(arr_w)
    med_idx = int(np.searchsorted(cdf, 0.5 * cdf[-1]))
    med = float(arr_a[min(med_idx, len(arr_a) - 1)])

    inliers = np.abs(arr_a - med) <= 2.2
    if int(np.sum(inliers)) >= 2:
        est = float(np.sum(arr_a[inliers] * arr_w[inliers]) / max(1e-5, float(np.sum(arr_w[inliers]))))
    else:
        est = med
    est = float(np.clip(round(est, 2), -15.0, 15.0))
    return 0.0 if abs(est) < 0.12 else est


# ---------------------------------------------------------------------------
# 3. Windows Default Image Viewer Registration (HKCU — Zero UAC Needed!)
# ---------------------------------------------------------------------------

VIEWER_EXTENSIONS = [
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff",
    ".arw", ".cr2", ".cr3", ".nef", ".raf", ".dng", ".orf", ".rw2", ".pef", ".srw",
]
PROG_ID = "ChuToanFoto.CNTPick.Image"
APP_REG_NAME = "CNT Pick"


def _get_launch_command_and_icon() -> Tuple[str, str]:
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        return f'"{exe}" --viewer "%1"', f'"{exe}",0'
    py_dir = os.path.dirname(os.path.abspath(sys.executable))
    pyw = os.path.join(py_dir, "pythonw.exe")
    runner = pyw if os.path.isfile(pyw) else os.path.abspath(sys.executable)
    app_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
    ico = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cnt_pick.ico")
    return f'"{runner}" "{app_py}" --viewer "%1"', f'"{ico}"' if os.path.isfile(ico) else f'"{runner}",0'


def is_registered_windows_viewer() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{PROG_ID}\shell\open\command"):
            return True
    except Exception:
        return False


def register_windows_image_viewer() -> Tuple[bool, str]:
    """
    Registers CNT Pick in HKCU so Windows 10/11 lists it in Default Apps & Open With
    for JPG/PNG/RAW files AND adds right-click 'Mở bằng CNT Pick' on files & folders.
    No Administrator rights required!
    """
    if not sys.platform.startswith("win"):
        return False, "Tính năng đăng ký trình xem ảnh mặc định chỉ hỗ trợ trên Windows."
    try:
        import ctypes
        import winreg

        cmd_str, icon_str = _get_launch_command_and_icon()
        hkcu = winreg.HKEY_CURRENT_USER

        def _set(path: str, name: str, val: str):
            with winreg.CreateKeyEx(hkcu, path, 0, winreg.KEY_WRITE) as k:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)

        # 1. ProgID for CNT Pick Image Viewer
        _set(rf"Software\Classes\{PROG_ID}", "", "CNT Pick Studio Image")
        _set(rf"Software\Classes\{PROG_ID}\DefaultIcon", "", icon_str)
        _set(rf"Software\Classes\{PROG_ID}\shell\open", "", "Mở bằng CNT Pick")
        _set(rf"Software\Classes\{PROG_ID}\shell\open", "Icon", icon_str)
        _set(rf"Software\Classes\{PROG_ID}\shell\open\command", "", cmd_str)

        # 2. Capabilities + RegisteredApplications (makes CNT Pick appear in Windows 11 Default Apps!)
        cap_key = r"Software\ChuToanFoto\CNTPick\Capabilities"
        _set(cap_key, "ApplicationName", APP_REG_NAME)
        _set(cap_key, "ApplicationDescription", "CNT Pick Studio Pro — Trình xem ảnh RAW/JPG siêu nét, chỉnh sáng nhanh & lọc ảnh AI")
        for ext in VIEWER_EXTENSIONS:
            _set(rf"{cap_key}\FileAssociations", ext, PROG_ID)
            _set(rf"Software\Classes\{ext}\OpenWithProgids", PROG_ID, "")
            _set(rf"Software\Classes\SystemFileAssociations\{ext}\shell\CNTPick", "", "Mở bằng CNT Pick")
            _set(rf"Software\Classes\SystemFileAssociations\{ext}\shell\CNTPick", "Icon", icon_str)
            _set(rf"Software\Classes\SystemFileAssociations\{ext}\shell\CNTPick\command", "", cmd_str)

        _set(r"Software\RegisteredApplications", APP_REG_NAME, cap_key)

        # 2b. Also update Applications\CNT Pick.exe so Windows manual "Open with" ALWAYS uses --viewer!
        if getattr(sys, "frozen", False):
            exe_name = os.path.basename(os.path.abspath(sys.executable))
            _set(rf"Software\Classes\Applications\{exe_name}\shell\open\command", "", cmd_str)
            _set(rf"Software\Classes\Applications\{exe_name}\DefaultIcon", "", icon_str)

        # 3. Right-click Explorer context menu on folders ("Mở thư mục bằng CNT Pick")
        for dir_key in (r"Software\Classes\Directory\shell\CNTPick", r"Software\Classes\Directory\Background\shell\CNTPick"):
            _set(dir_key, "", "Mở thư mục bằng CNT Pick")
            _set(dir_key, "Icon", icon_str)
            arg = "%1" if "Background" not in dir_key else "%V"
            dir_cmd = cmd_str.replace('--viewer "%1"', f'--studio "{arg}"')
            _set(rf"{dir_key}\command", "", dir_cmd)

        # Notify Windows Shell to refresh file associations immediately
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass

        return True, (
            "Đã đăng ký CNT Pick vào hệ thống Windows (hỗ trợ JPG, PNG, RAW và menu chuột phải)!\n\n"
            "• Bạn có thể chuột phải vào bất kỳ file ảnh nào → Open with → Chọn CNT Pick → bấm 'Always' (Luôn dùng).\n"
            "• Hoặc chọn CNT Pick trực tiếp trong cửa sổ Default Apps của Windows vừa mở."
        )
    except Exception as exc:
        return False, f"Không thể đăng ký trình xem ảnh Windows: {exc}"


def unregister_windows_image_viewer() -> Tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "Chỉ hỗ trợ trên Windows."
    try:
        import ctypes
        import winreg

        hkcu = winreg.HKEY_CURRENT_USER

        def _del_tree(subkey: str):
            try:
                with winreg.OpenKey(hkcu, subkey, 0, winreg.KEY_ALL_ACCESS) as k:
                    while True:
                        try:
                            child = winreg.EnumKey(k, 0)
                            _del_tree(rf"{subkey}\{child}")
                        except OSError:
                            break
                winreg.DeleteKey(hkcu, subkey)
            except OSError:
                pass

        _del_tree(rf"Software\Classes\{PROG_ID}")
        if getattr(sys, "frozen", False):
            _del_tree(rf"Software\Classes\Applications\{os.path.basename(os.path.abspath(sys.executable))}")
        _del_tree(r"Software\ChuToanFoto\CNTPick")
        _del_tree(r"Software\Classes\Directory\shell\CNTPick")
        _del_tree(r"Software\Classes\Directory\Background\shell\CNTPick")
        for ext in VIEWER_EXTENSIONS:
            _del_tree(rf"Software\Classes\SystemFileAssociations\{ext}\shell\CNTPick")
            try:
                with winreg.OpenKey(hkcu, rf"Software\Classes\{ext}\OpenWithProgids", 0, winreg.KEY_WRITE) as k:
                    winreg.DeleteValue(k, PROG_ID)
            except OSError:
                pass
        try:
            with winreg.OpenKey(hkcu, r"Software\RegisteredApplications", 0, winreg.KEY_WRITE) as k:
                winreg.DeleteValue(k, APP_REG_NAME)
        except OSError:
            pass
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
        return True, "Đã gỡ đăng ký trình xem ảnh mặc định & menu chuột phải của CNT Pick."
    except Exception as exc:
        return False, f"Lỗi khi gỡ đăng ký: {exc}"


def open_windows_default_apps_settings() -> None:
    if sys.platform.startswith("win"):
        try:
            os.startfile("ms-settings:defaultapps")
        except Exception:
            pass


RUN_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "CNTPick"


def _get_autostart_tray_command() -> str:
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        return f'"{exe}" --tray'
    py_dir = os.path.dirname(os.path.abspath(sys.executable))
    pyw = os.path.join(py_dir, "pythonw.exe")
    runner = pyw if os.path.isfile(pyw) else os.path.abspath(sys.executable)
    app_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
    return f'"{runner}" "{app_py}" --tray'


def is_windows_autostart_enabled() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, RUN_REG_NAME)
            return bool(str(val or "").strip())
    except Exception:
        return False


def set_windows_autostart(enabled: bool) -> Tuple[bool, str]:
    if not sys.platform.startswith("win"):
        return False, "Tự khởi động cùng Windows chỉ hỗ trợ trên Windows."
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_REG_KEY, 0, winreg.KEY_WRITE) as k:
            if enabled:
                winreg.SetValueEx(k, RUN_REG_NAME, 0, winreg.REG_SZ, _get_autostart_tray_command())
            else:
                try:
                    winreg.DeleteValue(k, RUN_REG_NAME)
                except OSError:
                    pass
        return True, "Đã bật tự khởi động ngầm cùng Windows." if enabled else "Đã tắt tự khởi động cùng Windows."
    except Exception as exc:
        return False, f"Không thể cập nhật khởi động cùng Windows: {exc}"


# ---------------------------------------------------------------------------
# 4. Lightroom-Style Quick Develop & Crop Panel UI Widget
# ---------------------------------------------------------------------------

if HAS_PYSIDE6:

    class _LrSliderRow(QWidget):
        """Single Lightroom-style slider row: Label | Slider | Live Numeric Value (double-click to reset to 0)."""
        valueChangedLive = Signal(float)
        valueCommitted = Signal(float)

        def __init__(
            self,
            label: str,
            min_val: float,
            max_val: float,
            scale: int = 1,
            decimals: int = 0,
            rainbow_track: bool = False,
            parent=None,
        ):
            super().__init__(parent)
            self._scale = scale
            self._decimals = decimals
            self._val = 0.0
            self._blocking = False
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

            hl = QHBoxLayout(self)
            hl.setContentsMargins(2, 2, 2, 2)
            hl.setSpacing(8)

            self.lbl = QLabel(label)
            self.lbl.setFixedWidth(72)
            self.lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.lbl.setStyleSheet("color: #cbd5e1; font-size: 11.5px; font-weight: 500; background: transparent;")
            self.lbl.setToolTip("Nháy đúp để đặt về 0")
            self.lbl.installEventFilter(self)

            self.sld = QSlider(Qt.Orientation.Horizontal)
            self.sld.setRange(int(round(min_val * scale)), int(round(max_val * scale)))
            self.sld.setValue(0)
            self.sld.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.sld.installEventFilter(self)
            if rainbow_track:
                self.sld.setStyleSheet(
                    "QSlider::groove:horizontal { height: 4px; border-radius: 2px; "
                    "background: qlineargradient(x1:0,y1:0,x2:1,y2:0, "
                    "stop:0 #52525b, stop:0.25 #3b82f6, stop:0.45 #22c55e, stop:0.65 #eab308, stop:0.85 #f97316, stop:1 #ec4899); }"
                    "QSlider::sub-page:horizontal { background: transparent; }"
                    "QSlider::handle:horizontal { background: #e2e8f0; border: 1.5px solid #090b10; "
                    "width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }"
                )
            else:
                self.sld.setStyleSheet(
                    "QSlider::groove:horizontal { height: 4px; background: #262c3a; border-radius: 2px; }"
                    "QSlider::sub-page:horizontal { background: #3b82f6; border-radius: 2px; }"
                    "QSlider::handle:horizontal { background: #cbd5e1; border: 1.5px solid #090b10; "
                    "width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }"
                    "QSlider::handle:horizontal:hover { background: #facc15; }"
                )

            self.lbl_val = QLabel("0.00" if decimals == 2 else "0")
            self.lbl_val.setFixedWidth(48)
            self.lbl_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            f_m = QFont("Cascadia Mono", 8, QFont.Weight.DemiBold)
            f_m.setFamilies(["Cascadia Mono", "Consolas", "Courier New"])
            self.lbl_val.setFont(f_m)
            self.lbl_val.setStyleSheet("color: #94a3b8; background: transparent;")
            self.lbl_val.setToolTip("Nháy đúp để đặt về 0")
            self.lbl_val.installEventFilter(self)

            self.sld.valueChanged.connect(self._on_sld_changed)
            self.sld.sliderReleased.connect(self._on_sld_released)

            hl.addWidget(self.lbl)
            hl.addWidget(self.sld, 1)
            hl.addWidget(self.lbl_val)

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.MouseButtonDblClick and obj in (self.lbl, self.sld, self.lbl_val):
                self.set_value(0.0, emit_commit=True)
                return True
            if event.type() == QEvent.Type.Wheel and obj is self.sld:
                event.ignore()
                return True
            return super().eventFilter(obj, event)

        def _fmt(self, v: float) -> str:
            if abs(v) < 1e-4:
                return "0.00" if self._decimals == 2 else "0"
            if self._decimals == 2:
                return f"{v:+.2f}"
            return f"{int(round(v)):+d}"

        def _update_val_style(self, v: float):
            self.lbl_val.setText(self._fmt(v))
            if abs(v) < 1e-4:
                self.lbl_val.setStyleSheet("color: #64748b; background: transparent;")
            else:
                self.lbl_val.setStyleSheet("color: #f8fafc; background: transparent;")

        def value(self) -> float:
            return self._val

        def set_value(self, v: float, emit_commit: bool = False):
            self._blocking = True
            self._val = float(v)
            self.sld.setValue(int(round(v * self._scale)))
            self._update_val_style(self._val)
            self._blocking = False
            if emit_commit:
                self.valueChangedLive.emit(self._val)
                self.valueCommitted.emit(self._val)

        def _on_sld_changed(self, iv: int):
            if self._blocking:
                return
            self._val = float(iv) / float(self._scale)
            self._update_val_style(self._val)
            self.valueChangedLive.emit(self._val)

        def _on_sld_released(self):
            self.valueCommitted.emit(self._val)


    class QuickDevelopPanel(QFrame):
        """
        Right-side Lightroom-style Quick Develop & Crop drawer for CNT Pick Loupe.
        Emits live preview & commit signals so MainWindow stays responsive at 60fps.
        """
        paramsChangedLive = Signal()
        paramsCommitted = Signal()
        cropModeToggled = Signal(bool)
        autoStraightenRequested = Signal()
        aspectChanged = Signal(str, bool)
        swapOrientationRequested = Signal()
        constrainToggled = Signal(bool)
        overlayModeChanged = Signal(str)
        copyRequested = Signal()
        pasteRequested = Signal()
        beforeAfterToggled = Signal(bool)
        quickSaveJpgRequested = Signal()
        closePanelRequested = Signal()

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setObjectName("RightDrawer")
            self.setFixedWidth(308)
            self._params = DevelopParams()
            self._blocking = False

            outer = QVBoxLayout(self)
            outer.setContentsMargins(10, 10, 10, 10)
            outer.setSpacing(8)

            # Top header bar: Lightroom-like tool icons + Close
            hdr = QHBoxLayout()
            hdr.setSpacing(6)
            lbl_t = QLabel("CHỈNH NHANH (LR)")
            lbl_t.setObjectName("SectionTitle")
            self.btn_close = QPushButton("✕")
            self.btn_close.setProperty("iconOnly", True)
            self.btn_close.setFixedSize(24, 24)
            self.btn_close.setToolTip("Đóng bảng chỉnh nhanh (D)")
            self.btn_close.clicked.connect(self.closePanelRequested.emit)
            hdr.addWidget(lbl_t, 1)
            hdr.addWidget(self.btn_close)
            outer.addLayout(hdr)

            # Segmented Tool Switcher: [Ánh sáng & Màu] | [Crop & Xoay]
            tab_box = QFrame()
            tab_box.setStyleSheet("background-color: rgba(128,128,128,0.14); border-radius: 7px;")
            tl = QHBoxLayout(tab_box)
            tl.setContentsMargins(2, 2, 2, 2)
            tl.setSpacing(2)
            self.tab_grp = QButtonGroup(self)

            self.btn_tab_tone = QPushButton(" Ánh sáng (D)")
            self.btn_tab_tone.setIcon(make_icon("develop", "#e2e8f0", 14))
            self.btn_tab_tone.setProperty("segPill", True)
            self.btn_tab_tone.setCheckable(True)
            self.btn_tab_tone.setChecked(True)

            self.btn_tab_crop = QPushButton(" Crop & Xoay (R)")
            self.btn_tab_crop.setIcon(make_icon("crop", "#e2e8f0", 14))
            self.btn_tab_crop.setProperty("segPill", True)
            self.btn_tab_crop.setCheckable(True)

            self.tab_grp.addButton(self.btn_tab_tone, 0)
            self.tab_grp.addButton(self.btn_tab_crop, 1)
            self.btn_tab_tone.clicked.connect(lambda: self.set_active_tab(0))
            self.btn_tab_crop.clicked.connect(lambda: self.set_active_tab(1))
            tl.addWidget(self.btn_tab_tone, 1)
            tl.addWidget(self.btn_tab_crop, 1)
            outer.addWidget(tab_box)

            # Quick action strip: Copy | Paste | So gốc (\)
            act_row = QHBoxLayout()
            act_row.setSpacing(4)
            self.btn_copy = QPushButton(" Copy")
            self.btn_copy.setIcon(make_icon("copy", "#cbd5e1", 13))
            self.btn_copy.setToolTip("Copy thông số chỉnh sáng hiện tại (Ctrl+Shift+C)")
            self.btn_copy.clicked.connect(self.copyRequested.emit)

            self.btn_paste = QPushButton(" Paste")
            self.btn_paste.setIcon(make_icon("paste", "#cbd5e1", 13))
            self.btn_paste.setEnabled(False)
            self.btn_paste.setToolTip("Dán thông số chỉnh sáng vừa copy sang ảnh này (Ctrl+Shift+V)")
            self.btn_paste.clicked.connect(self.pasteRequested.emit)

            self.btn_ba = QPushButton(" So gốc")
            self.btn_ba.setIcon(make_icon("compare_ba", "#facc15", 13))
            self.btn_ba.setCheckable(True)
            self.btn_ba.setToolTip("Bật/tắt xem ảnh gốc trước khi chỉnh (phím \\)")
            self.btn_ba.toggled.connect(self.beforeAfterToggled.emit)

            for b in (self.btn_copy, self.btn_paste, self.btn_ba):
                b.setFixedHeight(27)
                b.setStyleSheet("padding: 2px 7px; font-size: 11px;")
                act_row.addWidget(b, 1)
            outer.addLayout(act_row)

            # Stacked content: Page 0 = Tone & Presence | Page 1 = Crop & Straighten
            self.stack = QStackedWidget()
            self.stack.addWidget(self._build_tone_page())
            self.stack.addWidget(self._build_crop_page())
            outer.addWidget(self.stack, 1)

            # Bottom persistent save & reset strip
            foot = QHBoxLayout()
            foot.setSpacing(6)
            self.btn_reset_all = QPushButton("Đặt lại hết")
            self.btn_reset_all.setFixedHeight(30)
            self.btn_reset_all.clicked.connect(self._on_reset_all)

            self.btn_save_jpg = QPushButton(" Lưu JPG nhanh")
            self.btn_save_jpg.setIcon(make_icon("save_fast", "#090c10", 14))
            self.btn_save_jpg.setObjectName("GoldBtn")
            self.btn_save_jpg.setFixedHeight(30)
            self.btn_save_jpg.setToolTip("Xuất ngay ảnh đang chỉnh (đã áp ánh sáng & Crop) thành JPG siêu nét")
            self.btn_save_jpg.clicked.connect(self.quickSaveJpgRequested.emit)

            foot.addWidget(self.btn_reset_all)
            foot.addWidget(self.btn_save_jpg, 1)
            outer.addLayout(foot)

        def _build_tone_page(self) -> QWidget:
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            sc.setFrameShape(QFrame.Shape.NoFrame)

            host = QWidget()
            vl = QVBoxLayout(host)
            vl.setContentsMargins(0, 2, 4, 4)
            vl.setSpacing(6)

            def _divider():
                d = QFrame()
                d.setFrameShape(QFrame.Shape.HLine)
                d.setStyleSheet("background-color: #202532; max-height: 1px; border: none;")
                return d

            def _sec_lbl(txt: str):
                lb = QLabel(txt)
                lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lb.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 700; padding-top: 2px; background: transparent;")
                return lb

            self._sliders: Dict[str, _LrSliderRow] = {}

            def _add(key: str, label: str, lo: float, hi: float, scale: int = 1, decimals: int = 0, rainbow: bool = False):
                row = _LrSliderRow(label, lo, hi, scale=scale, decimals=decimals, rainbow_track=rainbow)
                row.valueChangedLive.connect(lambda v, k=key: self._on_slider_live(k, v))
                row.valueCommitted.connect(lambda v, k=key: self._on_slider_commit(k, v))
                self._sliders[key] = row
                vl.addWidget(row)

            # Group 1: Tone (Exposure, Contrast)
            vl.addWidget(_sec_lbl("Tone"))
            _add("exposure", "Exposure", -4.0, 4.0, scale=20, decimals=2)
            _add("contrast", "Contrast", -100, 100)

            vl.addWidget(_divider())

            # Group 2: Highlights, Shadows, Whites, Blacks
            _add("highlights", "Highlights", -100, 100)
            _add("shadows",    "Shadows",    -100, 100)
            _add("whites",     "Whites",     -100, 100)
            _add("blacks",     "Blacks",     -100, 100)

            vl.addWidget(_divider())

            # Group 3: Presence (Texture, Clarity, Dehaze)
            vl.addWidget(_sec_lbl("Presence"))
            _add("texture", "Texture", -100, 100)
            _add("clarity", "Clarity", -100, 100)
            _add("dehaze",  "Dehaze",  -100, 100)

            vl.addWidget(_divider())

            # Group 4: Vibrance & Saturation
            _add("vibrance",   "Vibrance",   -100, 100, rainbow=True)
            _add("saturation", "Saturation", -100, 100)

            vl.addSpacing(4)
            hint = QLabel("Mẹo: Nháy đúp vào tên/thanh trượt bất kỳ để đặt về 0. Tự động lưu ra file .XMP!")
            hint.setWordWrap(True)
            hint.setStyleSheet("color: #64748b; font-size: 10px; padding: 2px 4px; background: transparent;")
            vl.addWidget(hint)
            vl.addStretch()

            sc.setWidget(host)
            return sc

        def _build_crop_page(self) -> QWidget:
            w = QWidget()
            vl = QVBoxLayout(w)
            vl.setContentsMargins(2, 4, 2, 4)
            vl.setSpacing(10)

            c_title = QFrame()
            c_title.setObjectName("PanelCard")
            ctl = QHBoxLayout(c_title)
            ctl.setContentsMargins(10, 8, 10, 8)
            lt1 = QLabel("Tool:")
            lt1.setStyleSheet("color: #94a3b8; font-size: 11px; border: none; background: transparent;")
            lt2 = QLabel("Crop & Straighten")
            lt2.setStyleSheet("color: #f8fafc; font-size: 12px; font-weight: 800; border: none; background: transparent;")
            ctl.addWidget(lt1)
            ctl.addStretch()
            ctl.addWidget(lt2)
            vl.addWidget(c_title)

            # Aspect Row + Lock Padlock + Orientation Swap (X)
            c_asp = QFrame()
            c_asp.setObjectName("PanelCard")
            cal = QVBoxLayout(c_asp)
            cal.setContentsMargins(10, 9, 10, 9)
            cal.setSpacing(8)

            arow = QHBoxLayout()
            arow.setSpacing(6)
            la = QLabel("Aspect:")
            la.setStyleSheet("color: #cbd5e1; font-size: 11.5px; font-weight: 600; border: none; background: transparent;")
            self.cmb_aspect = QComboBox()
            self.cmb_aspect.setFixedHeight(28)
            for key, label, _ in ASPECT_PRESETS:
                self.cmb_aspect.addItem(label, key)
            self.cmb_aspect.currentIndexChanged.connect(self._on_aspect_combo_changed)

            self.btn_lock_aspect = QPushButton()
            self.btn_lock_aspect.setCheckable(True)
            self.btn_lock_aspect.setChecked(True)
            self.btn_lock_aspect.setFixedSize(28, 28)
            self.btn_lock_aspect.setIcon(make_icon("lock", "#facc15", 15))
            self.btn_lock_aspect.setToolTip("Khóa / mở khóa tỷ lệ khung hình khi kéo Crop")
            self.btn_lock_aspect.toggled.connect(self._on_lock_aspect_toggled)

            self.btn_swap_orient = QPushButton("↻")
            self.btn_swap_orient.setFixedSize(28, 28)
            self.btn_swap_orient.setToolTip("Xoay khung Crop Ngang ↔ Đứng (Phím X khi đang Crop)")
            self.btn_swap_orient.clicked.connect(self.swapOrientationRequested.emit)

            arow.addWidget(la)
            arow.addWidget(self.cmb_aspect, 1)
            arow.addWidget(self.btn_lock_aspect)
            arow.addWidget(self.btn_swap_orient)
            cal.addLayout(arow)
            vl.addWidget(c_asp)

            # Angle + Auto Straighten Card (matching Lightroom screenshot!)
            c_ang = QFrame()
            c_ang.setObjectName("PanelCard")
            cgl = QVBoxLayout(c_ang)
            cgl.setContentsMargins(10, 9, 10, 9)
            cgl.setSpacing(6)

            auto_row = QHBoxLayout()
            l_ang_h = QLabel("Xoay thẳng ảnh (Angle)")
            l_ang_h.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 700; border: none; background: transparent;")
            self.btn_auto_angle = QPushButton(" Auto")
            self.btn_auto_angle.setIcon(make_icon("auto_level", "#38bdf8", 13))
            self.btn_auto_angle.setFixedHeight(25)
            self.btn_auto_angle.setStyleSheet("padding: 2px 10px; font-size: 11px; font-weight: 700;")
            self.btn_auto_angle.setToolTip("Tự động cân thẳng đường chân trời / cột đứng")
            self.btn_auto_angle.clicked.connect(self.autoStraightenRequested.emit)
            auto_row.addWidget(l_ang_h, 1)
            auto_row.addWidget(self.btn_auto_angle)
            cgl.addLayout(auto_row)

            self.row_angle = _LrSliderRow("Angle", -45.0, 45.0, scale=20, decimals=2)
            self.row_angle.valueChangedLive.connect(self._on_angle_live)
            self.row_angle.valueCommitted.connect(self._on_angle_commit)
            cgl.addWidget(self.row_angle)

            self.chk_constrain = QCheckBox("Constrain to Image (Chống góc đen khi xoay)")
            self.chk_constrain.setChecked(True)
            self.chk_constrain.toggled.connect(self._on_constrain_toggled)
            cgl.addWidget(self.chk_constrain)
            vl.addWidget(c_ang)

            # Tool Overlay Row
            c_ov = QFrame()
            c_ov.setObjectName("PanelCard")
            col = QHBoxLayout(c_ov)
            col.setContentsMargins(10, 8, 10, 8)
            lov = QLabel("Tool Overlay:")
            lov.setStyleSheet("color: #cbd5e1; font-size: 11.5px; border: none; background: transparent;")
            self.cmb_overlay = QComboBox()
            self.cmb_overlay.setFixedHeight(28)
            self.cmb_overlay.addItem("Always (Luôn hiện lưới 1/3)", "always")
            self.cmb_overlay.addItem("Auto (Hiện khi kéo)", "auto")
            self.cmb_overlay.addItem("Never (Tắt lưới)", "never")
            self.cmb_overlay.currentIndexChanged.connect(self._on_overlay_changed)
            col.addWidget(lov)
            col.addWidget(self.cmb_overlay, 1)
            vl.addWidget(c_ov)

            # Reset & Done/Close Crop Buttons (matching Lightroom bottom right)
            cr_btns = QHBoxLayout()
            cr_btns.setSpacing(6)
            b_rst_c = QPushButton("Reset Crop")
            b_rst_c.setFixedHeight(30)
            b_rst_c.clicked.connect(self._on_reset_crop)
            b_done_c = QPushButton("Áp dụng & Đóng Crop (Enter)")
            b_done_c.setObjectName("AccentBtn")
            b_done_c.setFixedHeight(30)
            b_done_c.clicked.connect(lambda: self.set_active_tab(0))
            cr_btns.addWidget(b_rst_c)
            cr_btns.addWidget(b_done_c, 1)
            vl.addLayout(cr_btns)

            hint_c = QLabel("Kéo 4 góc hoặc 4 cạnh trực tiếp trên ảnh để Crop. Bấm Enter để áp dụng, X để xoay khung ngang/đứng.")
            hint_c.setWordWrap(True)
            hint_c.setStyleSheet("color: #64748b; font-size: 10.5px; background: transparent;")
            vl.addWidget(hint_c)
            vl.addStretch()
            return w

        def set_active_tab(self, idx: int):
            idx = 1 if idx == 1 else 0
            self.stack.setCurrentIndex(idx)
            self.btn_tab_tone.setChecked(idx == 0)
            self.btn_tab_crop.setChecked(idx == 1)
            self.cropModeToggled.emit(idx == 1)

        def is_crop_tab_active(self) -> bool:
            return self.stack.currentIndex() == 1

        def set_paste_enabled(self, enabled: bool):
            self.btn_paste.setEnabled(bool(enabled))

        def set_before_after_checked(self, checked: bool):
            self.btn_ba.blockSignals(True)
            self.btn_ba.setChecked(bool(checked))
            self.btn_ba.blockSignals(False)

        def load_params(self, params: DevelopParams):
            self._blocking = True
            self._params = params
            for k, sld_row in self._sliders.items():
                sld_row.set_value(float(getattr(params, k, 0.0)), emit_commit=False)
            self.row_angle.set_value(float(params.crop_angle), emit_commit=False)

            idx_a = self.cmb_aspect.findData(params.crop_aspect)
            if idx_a >= 0:
                self.cmb_aspect.setCurrentIndex(idx_a)
            self.btn_lock_aspect.setChecked(bool(params.crop_locked))
            self._refresh_lock_icon(bool(params.crop_locked))
            self.chk_constrain.setChecked(bool(params.crop_constrain))
            idx_o = self.cmb_overlay.findData(params.crop_overlay)
            if idx_o >= 0:
                self.cmb_overlay.setCurrentIndex(idx_o)
            self._blocking = False

        def _refresh_lock_icon(self, locked: bool):
            self.btn_lock_aspect.setIcon(make_icon("lock" if locked else "unlock", "#facc15" if locked else "#94a3b8", 15))

        def _on_slider_live(self, key: str, val: float):
            if self._blocking:
                return
            setattr(self._params, key, float(val))
            self.paramsChangedLive.emit()

        def _on_slider_commit(self, key: str, val: float):
            if self._blocking:
                return
            setattr(self._params, key, float(val))
            self.paramsCommitted.emit()

        def _on_angle_live(self, val: float):
            if self._blocking:
                return
            self._params.crop_angle = float(val)
            self.paramsChangedLive.emit()

        def _on_angle_commit(self, val: float):
            if self._blocking:
                return
            self._params.crop_angle = float(val)
            self.paramsCommitted.emit()

        def _on_aspect_combo_changed(self):
            if self._blocking:
                return
            asp = str(self.cmb_aspect.currentData() or "original")
            self._params.crop_aspect = asp
            if asp == "free":
                self._params.crop_locked = False
                self.btn_lock_aspect.blockSignals(True)
                self.btn_lock_aspect.setChecked(False)
                self.btn_lock_aspect.blockSignals(False)
                self._refresh_lock_icon(False)
            else:
                self._params.crop_locked = True
                self.btn_lock_aspect.blockSignals(True)
                self.btn_lock_aspect.setChecked(True)
                self.btn_lock_aspect.blockSignals(False)
                self._refresh_lock_icon(True)
            self.aspectChanged.emit(asp, self._params.crop_locked)

        def _on_lock_aspect_toggled(self, locked: bool):
            self._refresh_lock_icon(locked)
            if self._blocking:
                return
            self._params.crop_locked = bool(locked)
            self.aspectChanged.emit(self._params.crop_aspect, self._params.crop_locked)

        def _on_constrain_toggled(self, checked: bool):
            if self._blocking:
                return
            self._params.crop_constrain = bool(checked)
            self.constrainToggled.emit(bool(checked))

        def _on_overlay_changed(self):
            if self._blocking:
                return
            ov = str(self.cmb_overlay.currentData() or "always")
            self._params.crop_overlay = ov
            self.overlayModeChanged.emit(ov)

        def _on_reset_crop(self):
            self._params.reset_crop()
            self.load_params(self._params)
            self.paramsChangedLive.emit()
            self.paramsCommitted.emit()

        def _on_reset_all(self):
            self._params.reset_all()
            self.load_params(self._params)
            self.paramsChangedLive.emit()
            self.paramsCommitted.emit()
