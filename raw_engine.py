# -*- coding: utf-8 -*-
"""
CNT Pick v2.0 — Ultra-Sharp Fast RAW Engine & Studio Culling Core
Combines TMV PhotoPick's complete wedding/event workflow with true LibRaw 3-Tier Sharpness:
  - Tier 1 (Thumb, ~3 ms): Embedded JPEG / draft() for instant 6-column contact sheet grid
  - Tier 2 (Half-RAW, ~80-150 ms, prefetched +-3 frames): True LibRaw sensor demosaic (~10.5MP on 42MP)
  - Tier 3 (Full 1:1 RAW, on Zoom >= 100%): Full 100% sensor AHD demosaic + Focus Peaking
  - Full-Res Crisp JPG Export from real RAW sensor data (never dumps blurry 1616x1080 thumbnails!)
  - Full Adobe XMP Sidecar read/write (Rating 0-5, Tag, Color Labels: Red/Yellow/Green/Blue/Purple)
  - AI Auto-Analysis: Burst/Duplicate Clustering + Best Pick, Face/Eye Sharpness, Exposure Check, Blink Detection
  - Multi-Camera Sync & Rename (by EXIF timestamp + per-camera offset minutes + separate Bride folder)
  - Client Number Filter (parses raw Zalo/Messenger messages & ranges like 200-205)
  - SD Card / Folder Importer + Persistent Settings, Recent Folders & Drive Scanner
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import string
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape

import cv2
import numpy as np
import ai_culling as aic
from PIL import Image, ImageCms, ImageFilter, ImageOps

try:
    import rawpy
    HAS_RAWPY = True
except Exception:
    rawpy = None  # type: ignore
    HAS_RAWPY = False


APP_VERSION_STR = "6.5.2"
DEFAULT_UPDATE_URL = "https://api.github.com/repos/chutoanfoto/CNT-Pick/releases/latest"

RAW_EXTENSIONS = {
    ".arw", ".srf", ".sr2",
    ".cr2", ".cr3", ".crw",
    ".nef", ".nrw",
    ".raf",
    ".dng",
    ".orf", ".ori",
    ".rw2",
    ".pef",
    ".srw",
    ".3fr", ".fff", ".iiq", ".rwl",
}
STD_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mxf", ".avi", ".mts", ".m2ts", ".mkv", ".insv"}
ALL_PHOTO_EXTENSIONS = RAW_EXTENSIONS | STD_EXTENSIONS

# Color Labels matching Adobe Lightroom / Bridge / Photo Mechanic / TMV (Keys 6, 7, 8, 9, P)
COLOR_LABELS: Dict[str, Tuple[str, str, str]] = {
    # key: (Vietnamese display, Adobe XMP Label, Hex color)
    "red":    ("Đỏ",         "Red",    "#ef4444"),
    "yellow": ("Vàng",       "Yellow", "#facc15"),
    "green":  ("Xanh lá",    "Green",  "#22c55e"),
    "blue":   ("Xanh dương", "Blue",   "#3b82f6"),
    "purple": ("Tím",        "Purple", "#a855f7"),
}
XMP_TO_COLOR_KEY = {v[1].lower(): k for k, v in COLOR_LABELS.items()}

_SRGB_PROFILE_BYTES = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


@dataclass
class PhotoItem:
    stem: str
    primary_path: str
    raw_path: str = ""
    jpg_path: str = ""
    is_raw: bool = False
    has_pair: bool = False
    tagged: bool = False             # Checkbox tag (Key T)
    rating: int = 0                  # 0..5 stars (Keys 0..5)
    color_label: str = ""            # "", "red", "yellow", "green", "blue", "purple" (Keys 6,7,8,9,P)
    capture_ts: float = 0.0
    capture_str: str = ""
    file_size_mb: float = 0.0
    # AI Auto-Analysis state
    ai_analyzed: bool = False
    sharpness_score: float = 0.0
    exposure_issue: str = ""         # "", "dark", "over"
    is_blurry: bool = False
    is_blink: bool = False
    dup_group_id: int = -1
    is_best_in_group: bool = False
    is_dup_discard: bool = False     # True if in dup cluster and NOT the best frame
    face_count: int = 0
    ai_decision_keep: Optional[bool] = None
    ai_reason_vi: str = ""
    dev_params: Optional[Any] = None  # quick_develop.DevelopParams (non-destructive Tone/Presence/Crop)
    xmp_loaded: bool = True

    @property
    def has_develop_edits(self) -> bool:
        return bool(self.dev_params is not None and not self.dev_params.is_identity())

    @property
    def display_name(self) -> str:
        return os.path.basename(self.primary_path)

    @property
    def badge_type(self) -> str:
        if self.has_pair:
            ext = os.path.splitext(self.raw_path)[1].upper().lstrip(".")
            return f"{ext}+JPG"
        return os.path.splitext(self.primary_path)[1].upper().lstrip(".")

    @property
    def is_ai_reject(self) -> bool:
        if self.ai_decision_keep is not None:
            return not bool(self.ai_decision_keep)
        return self.is_dup_discard or self.is_blurry or bool(self.exposure_issue) or self.is_blink


# ---------------------------------------------------------------------------
# App Data, Settings, Recent Folders & Drive Discovery
# ---------------------------------------------------------------------------

def get_app_install_dir() -> str:
    """Returns the folder containing CNT Pick.exe (when frozen) or raw_engine.py (when running from source)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def get_app_data_dir() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        d = os.path.join(base, "CNT_Pick")
    else:
        d = os.path.join(get_app_install_dir(), "_app_data_cnt_pick")
    os.makedirs(d, exist_ok=True)
    return d


def get_portable_ai_memory_dir() -> str:
    """
    Dedicated AI Memory & Backup folder directly inside the CNT Pick directory:
      <CNT_Pick_Dir>/CNT_Pick_AI_Memory/
    """
    d = os.path.join(get_app_install_dir(), "CNT_Pick_AI_Memory")
    try:
        os.makedirs(os.path.join(d, "backups"), exist_ok=True)
    except Exception:
        d = os.path.join(get_app_data_dir(), "AI_Memory")
        os.makedirs(os.path.join(d, "backups"), exist_ok=True)
    return d


def get_profile_ai_memory_dir() -> str:
    """Persistent user-profile AI memory mirror (%LOCALAPPDATA%\CNT_Pick\AI_Memory) that survives app updates."""
    d = os.path.join(get_app_data_dir(), "AI_Memory")
    os.makedirs(os.path.join(d, "backups"), exist_ok=True)
    return d


def _atomic_write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class ConfigManager:
    DEFAULT_SETTINGS: Dict[str, Any] = {
        "theme": "obsidian",        # dark, obsidian, gold, midnight, neutral, light
        "accent": "#3b82f6",
        "toolbar_pos": "top",       # top, bottom, left, right
        "toolbar_style": "icon_text",
        "auto_advance": False,
        "wheel_mode": "zoom",       # zoom, navigate
        "always_write_xmp": False,
        "raw_quality_mode": "smart", # smart, always_full, embedded_only
        "raw_color_mode": "camera_match", # camera_match, embedded, raw_flat
        "raw_sharpen_pct": 34,
        "raw_contrast_polish": True,
        "prefer_paired_jpg": True,
        "file_view_mode": "paired", # paired, all, raw_only, jpg_only
        "thumb_size": 195,
        "editor_path": "",
        "photoshop_path": "",
        "auto_check_update": True,
        "minimize_to_tray": False,
        "open_files_in_viewer_mode": True,
        "quicklook_space_explorer": True,
        "autostart_tray": False,
        "loupe_fullscreen": True,
        "left_sidebar_width": 242,
        "right_drawer_width": 272,
        "open_tabs": [],
        "active_tab_index": 0,
        "update_url": DEFAULT_UPDATE_URL,
        "studio_name": "CHU TOÀN",
        "recent_folders": [],
    }

    def __init__(self):
        self.path = os.path.join(get_app_data_dir(), "settings.json")

    def load(self) -> Dict[str, Any]:
        s = dict(self.DEFAULT_SETTINGS)
        if os.path.isfile(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    s.update(raw)
            except Exception:
                pass
        if not str(s.get("update_url", "")).strip():
            s["update_url"] = DEFAULT_UPDATE_URL
        if not s.get("editor_path"):
            s["editor_path"] = auto_detect_lightroom()
        if not s.get("photoshop_path"):
            s["photoshop_path"] = auto_detect_photoshop()
        return s

    def save(self, settings: Dict[str, Any]) -> None:
        try:
            _atomic_write_json(self.path, settings)
        except Exception:
            pass

    def push_recent_folder(self, folder: str) -> List[str]:
        s = self.load()
        norm = os.path.abspath(folder)
        rec = [x for x in s.get("recent_folders", []) if os.path.normcase(x) != os.path.normcase(norm)]
        rec.insert(0, norm)
        rec = rec[:10]
        s["recent_folders"] = rec
        self.save(s)
        return rec


def auto_detect_lightroom() -> str:
    if not sys.platform.startswith("win"):
        return ""
    candidates = [
        r"C:\Program Files\Adobe\Adobe Lightroom Classic\Lightroom.exe",
        r"C:\Program Files\Capture One\Capture One\CaptureOne.exe",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return ""


def auto_detect_photoshop() -> str:
    if not sys.platform.startswith("win"):
        return ""
    adobe_dir = r"C:\Program Files\Adobe"
    if os.path.isdir(adobe_dir):
        for nm in sorted(os.listdir(adobe_dir), reverse=True):
            if "photoshop" in nm.lower():
                exe = os.path.join(adobe_dir, nm, "Photoshop.exe")
                if os.path.isfile(exe):
                    return exe
    return ""


def list_system_drives() -> List[Tuple[str, str, bool]]:
    """Returns list of (drive_root, label, is_removable) for the left sidebar 'Ổ ĐĨA / THẺ NHỚ'."""
    out: List[Tuple[str, str, bool]] = []
    if sys.platform.startswith("win"):
        try:
            import ctypes
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
            for idx, letter in enumerate(string.ascii_uppercase):
                if bitmask & (1 << idx):
                    root = f"{letter}:\\"
                    dtype = ctypes.windll.kernel32.GetDriveTypeW(root)
                    is_rem = (dtype == 2)  # DRIVE_REMOVABLE (SD card / USB)
                    vol_buf = ctypes.create_unicode_buffer(256)
                    try:
                        ctypes.windll.kernel32.GetVolumeInformationW(
                            root, vol_buf, 256, None, None, None, None, 0
                        )
                    except Exception:
                        pass
                    vname = vol_buf.value.strip()
                    lbl = f"{letter}:  {vname}" if vname else f"{letter}:"
                    out.append((root, lbl, is_rem))
        except Exception:
            for letter in ("C", "D", "E", "F", "G"):
                if os.path.exists(f"{letter}:\\"):
                    out.append((f"{letter}:\\", f"{letter}:", False))
    else:
        out.append((os.path.expanduser("~"), "Home (~)", False))
        out.append(("/", "Root (/)", False))
    return out


# ---------------------------------------------------------------------------
# Fast Unicode-Safe RAW Opening & EXIF Reading
# ---------------------------------------------------------------------------

def _open_rawpy(path: str):
    if not HAS_RAWPY:
        raise RuntimeError("Chưa cài thư viện rawpy (chạy: pip install rawpy).")
    f = open(path, "rb")
    try:
        raw = rawpy.imread(f)
        return raw, f
    except Exception:
        f.close()
        raise


def read_exif_basic(path: str) -> Tuple[float, str, Dict[str, str]]:
    """Fast header-only EXIF reader for sorting by Capture Date & displaying inspector details."""
    info = {
        "filename": os.path.basename(path),
        "size_mb": "0 MB",
        "camera": "—",
        "lens": "—",
        "settings": "—",
        "date": "—",
    }
    ts = 0.0
    dt_str = ""
    try:
        st = os.stat(path)
        ts = float(st.st_mtime)
        info["size_mb"] = f"{st.st_size / (1024.0 * 1024.0):.1f} MB"
        dt_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        info["date"] = dt_str
    except Exception:
        pass

    try:
        with Image.open(path) as im:
            ex = im.getexif()
            if ex:
                make = str(ex.get(271, "")).strip()
                model = str(ex.get(272, "")).strip()
                cam = f"{make} {model}".strip()
                if cam:
                    info["camera"] = cam
                sub = {}
                try:
                    sub = ex.get_ifd(0x8769) or {}
                except Exception:
                    sub = {}
                raw_dt = str((sub.get(36867) if isinstance(sub, dict) else "") or ex.get(36867) or ex.get(306) or "").strip()
                if raw_dt:
                    try:
                        parsed = datetime.strptime(raw_dt[:19], "%Y:%m:%d %H:%M:%S")
                        ts = parsed.timestamp()
                        dt_str = parsed.strftime("%Y-%m-%d %H:%M:%S")
                        info["date"] = dt_str
                    except Exception:
                        pass
                if isinstance(sub, dict):
                    lens = str(sub.get(42036, "")).strip()
                    if lens:
                        info["lens"] = lens
                    parts = []
                    fl = sub.get(41989) or sub.get(37386)
                    if fl:
                        try:
                            flv = float(fl[0]) / float(fl[1]) if isinstance(fl, tuple) else float(fl)
                            parts.append(f"{flv:.0f}mm")
                        except Exception:
                            pass
                    fn = sub.get(33437)
                    if fn:
                        try:
                            fnv = float(fn[0]) / float(fn[1]) if isinstance(fn, tuple) else float(fn)
                            parts.append(f"f/{fnv:.1f}")
                        except Exception:
                            pass
                    et = sub.get(33434)
                    if et:
                        try:
                            etv = float(et[0]) / float(et[1]) if isinstance(et, tuple) else float(et)
                            if etv > 0:
                                parts.append(f"1/{int(round(1.0 / etv))}s" if etv < 0.5 else f"{etv:.1f}s")
                        except Exception:
                            pass
                    iso = sub.get(34855)
                    if iso:
                        parts.append(f"ISO {iso}")
                    if parts:
                        info["settings"] = " · ".join(parts)
    except Exception:
        pass
    return ts, dt_str, info


def inspect_photo_details(item: PhotoItem) -> Dict[str, str]:
    target = item.jpg_path if item.jpg_path else item.primary_path
    _, _, info = read_exif_basic(target)
    if item.raw_path and info["camera"] == "—":
        _, _, info2 = read_exif_basic(item.raw_path)
        for k, v in info2.items():
            if info.get(k, "—") == "—" and v != "—":
                info[k] = v
    if item.raw_path and os.path.isfile(item.raw_path):
        info["size_mb"] = f"{os.path.getsize(item.raw_path) / (1024.0 * 1024.0):.1f} MB ({item.badge_type})"
    return info


# ---------------------------------------------------------------------------
# Adobe XMP Sidecar Read / Write (Rating, Tag, 5 Color Labels)
# ---------------------------------------------------------------------------

def read_xmp_develop(primary_path: str) -> Optional[Any]:
    xmp_path = os.path.splitext(primary_path)[0] + ".xmp"
    if not os.path.isfile(xmp_path):
        return None
    try:
        with open(xmp_path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read(32768)
        if "crs:" not in txt:
            return None
        import quick_develop as qdev
        dp = qdev.DevelopParams.from_xmp_text(txt)
        return None if dp.is_identity() else dp
    except Exception:
        return None


def read_xmp_metadata(primary_path: str) -> Tuple[int, bool, str]:
    xmp_path = os.path.splitext(primary_path)[0] + ".xmp"
    if not os.path.isfile(xmp_path):
        return 0, False, ""
    try:
        with open(xmp_path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read(32768)
        rating = 0
        tagged = False
        color = ""
        m = re.search(r'xmp:Rating\s*=\s*"(-?\d+)"', txt)
        if not m:
            m = re.search(r"<xmp:Rating>\s*(-?\d+)\s*</xmp:Rating>", txt)
        if m:
            rating = max(0, min(5, int(m.group(1))))
        if 'cntpick:Tagged="true"' in txt or 'xmpDM:good="true"' in txt or 'pm:Tagged="true"' in txt:
            tagged = True
        ml = re.search(r'xmp:Label\s*=\s*"([^"]+)"', txt)
        if ml:
            color = XMP_TO_COLOR_KEY.get(ml.group(1).strip().lower(), "")
        return rating, tagged, color
    except Exception:
        return 0, False, ""


def write_xmp_metadata(item: PhotoItem, always_for_jpg: bool = False) -> Optional[str]:
    if not item.is_raw and not always_for_jpg:
        # Still write XMP sidecar cleanly when user has ratings/tags/labels so Lightroom/Bridge reads it
        pass
    base = os.path.splitext(item.primary_path)[0]
    xmp_path = base + ".xmp"
    rating_val = max(0, min(5, int(item.rating)))
    tagged_str = "true" if item.tagged else "false"
    label_xmp = COLOR_LABELS[item.color_label][1] if item.color_label in COLOR_LABELS else ""
    label_attr = f'\n   xmp:Label="{xml_escape(label_xmp)}"' if label_xmp else ""

    crs_lines: List[str] = []
    if item.dev_params is not None and not item.dev_params.is_identity():
        crs_lines = item.dev_params.to_xmp_crs_lines()
    crs_ns = '   xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/"' if crs_lines else ""

    lines = [
        '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>',
        f'<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="CNT Pick v{APP_VERSION_STR}">',
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">',
        '  <rdf:Description rdf:about=""',
        '   xmlns:xmp="http://ns.adobe.com/xap/1.0/"',
        '   xmlns:xmpDM="http://ns.adobe.com/xap/1.0/DynamicMedia/"',
        '   xmlns:cntpick="http://chutoanfoto.local/cntpick/2.0/"',
    ]
    if crs_ns:
        lines.append(crs_ns)
    lines.append(f'   xmp:Rating="{rating_val}"{label_attr}')
    lines.append(f'   xmpDM:good="{tagged_str}"')
    if crs_lines:
        lines.append(f'   cntpick:Tagged="{tagged_str}"')
        for idx_c, cln in enumerate(crs_lines):
            lines.append(cln + ("/>" if idx_c == len(crs_lines) - 1 else ""))
    else:
        lines.append(f'   cntpick:Tagged="{tagged_str}"/>')
    lines.extend([
        ' </rdf:RDF>',
        '</x:xmpmeta>',
        '<?xpacket end="w"?>',
        '',
    ])
    try:
        with open(xmp_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        return xmp_path
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Folder Scanner (Supports Paired RAW+JPG, All Separate, RAW Only, JPG Only)
# ---------------------------------------------------------------------------

def ensure_item_xmp_loaded(item: Optional[PhotoItem]) -> None:
    """Lazily loads XMP rating/tag/color/develop params once when fast-scanned in Light Viewer Mode."""
    if item is None or getattr(item, "xmp_loaded", True):
        return
    try:
        rating, tagged, color = read_xmp_metadata(item.primary_path)
        item.rating = rating
        item.tagged = tagged
        item.color_label = color
        item.dev_params = read_xmp_develop(item.primary_path)
    except Exception:
        pass
    item.xmp_loaded = True


def scan_folder_photos(folder: str, file_view_mode: str = "paired", fast_scan: bool = False) -> List[PhotoItem]:
    if not folder or not os.path.isdir(folder):
        return []

    raw_map: Dict[str, str] = {}
    std_map: Dict[str, str] = {}
    stat_map: Dict[str, Tuple[float, float]] = {}
    ordered_entries: List[Tuple[str, str, str]] = []

    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except Exception:
        return []

    for ent in entries:
        try:
            if not ent.is_file():
                continue
        except OSError:
            continue
        name = ent.name
        stem, ext = os.path.splitext(name)
        ext_l = ext.lower()
        if ext_l not in ALL_PHOTO_EXTENSIONS:
            continue
        full = ent.path
        try:
            st = ent.stat()
            stat_map[full] = (st.st_size / (1024.0 * 1024.0), float(st.st_mtime))
        except OSError:
            stat_map[full] = (0.0, 0.0)
        key = stem.lower()
        if ext_l in RAW_EXTENSIONS:
            if key not in raw_map:
                raw_map[key] = full
            ordered_entries.append((key, "raw", full))
        else:
            if key not in std_map:
                std_map[key] = full
            ordered_entries.append((key, "std", full))

    items: List[PhotoItem] = []

    def _make_item(primary: str, rp: str, jp: str) -> PhotoItem:
        if fast_scan:
            rating, tagged, color, dev_p = 0, False, "", None
        else:
            rating, tagged, color = read_xmp_metadata(primary)
            dev_p = read_xmp_develop(primary)
        sz_mb, ts = stat_map.get(primary, (0.0, 0.0))
        dt_str = ""
        if ts > 0.0:
            try:
                dt_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass
        return PhotoItem(
            stem=os.path.splitext(os.path.basename(primary))[0],
            primary_path=primary,
            raw_path=rp,
            jpg_path=jp,
            is_raw=bool(rp),
            has_pair=bool(rp and jp),
            tagged=tagged,
            rating=rating,
            color_label=color,
            capture_ts=ts,
            capture_str=dt_str,
            file_size_mb=round(sz_mb, 2),
            dev_params=dev_p,
            xmp_loaded=(not fast_scan),
        )

    if file_view_mode == "paired":
        seen = set()
        for key, _, _ in ordered_entries:
            if key in seen:
                continue
            seen.add(key)
            rp = raw_map.get(key, "")
            jp = std_map.get(key, "")
            items.append(_make_item(rp or jp, rp, jp))
    elif file_view_mode == "raw_only":
        for _, kind, full in ordered_entries:
            if kind == "raw":
                items.append(_make_item(full, full, ""))
    elif file_view_mode == "jpg_only":
        for _, kind, full in ordered_entries:
            if kind == "std":
                items.append(_make_item(full, "", full))
    else:  # "all" separate (JPG before RAW for same stem, matching TMV!)
        seen_keys = []
        seen_set = set()
        for key, _, _ in ordered_entries:
            if key not in seen_set:
                seen_set.add(key)
                seen_keys.append(key)
        for key in seen_keys:
            if key in std_map:
                items.append(_make_item(std_map[key], "", std_map[key]))
            if key in raw_map:
                items.append(_make_item(raw_map[key], raw_map[key], ""))

    return items


# ---------------------------------------------------------------------------
# 3-Tier Ultra-Sharp Progressive RAW / Image Decoder
# ---------------------------------------------------------------------------

def _apply_luma_micro_sharpen(rgb: np.ndarray, amount: float = 0.34, sigma: float = 0.85) -> np.ndarray:
    if amount <= 1e-3:
        return rgb
    rf = rgb.astype(np.float32)
    y = np.ascontiguousarray(0.299 * rf[:, :, 0] + 0.587 * rf[:, :, 1] + 0.114 * rf[:, :, 2], dtype=np.float32)
    y_blur = cv2.GaussianBlur(y, (0, 0), sigmaX=sigma)
    detail = y - y_blur
    mask = np.clip((np.abs(detail) - 2.2) / 4.0, 0.0, 1.0)
    ratio = 1.0 + (float(amount) * detail * mask) / np.maximum(y, 14.0)
    ratio = np.clip(ratio, 0.85, 1.18)
    out = rf * ratio[:, :, None]
    return np.clip(np.rint(out), 0.0, 255.0).astype(np.uint8)


def _apply_tone_contrast_polish(rgb: np.ndarray, contrast: float = 0.08) -> np.ndarray:
    if contrast <= 1e-4:
        return rgb
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    s = x - contrast * np.sin(2.0 * math.pi * x) / (2.0 * math.pi)
    lut = np.clip(np.rint(s * 255.0), 0, 255).astype(np.uint8)
    return cv2.LUT(rgb, lut)


def _load_std_rgb(path: str, max_dim: Optional[int] = None) -> np.ndarray:
    with Image.open(path) as im:
        if max_dim is not None and im.format == "JPEG":
            try:
                im.draft("RGB", (int(max_dim * 1.4), int(max_dim * 1.4)))
            except Exception:
                pass
        ex = im.getexif()
        orient = int(ex.get(274, 1)) if ex else 1
        if orient != 1:
            im = ImageOps.exif_transpose(im)
        if im.mode != "RGB":
            im = im.convert("RGB")
        w, h = im.size
        if max_dim is not None and max(w, h) > max_dim:
            sc = max_dim / float(max(w, h))
            im = im.resize((max(1, int(round(w * sc))), max(1, int(round(h * sc)))), Image.Resampling.LANCZOS)
        return np.array(im, dtype=np.uint8)


def extract_fast_thumbnail_rgb(item: PhotoItem, max_edge: int = 340) -> Optional[np.ndarray]:
    """Tier 1 (~3 ms): Ultra-fast grid thumbnail using paired JPG draft() or embedded RAW preview."""
    if item.jpg_path and os.path.isfile(item.jpg_path):
        try:
            return _load_std_rgb(item.jpg_path, max_dim=max_edge)
        except Exception:
            pass

    if item.is_raw and HAS_RAWPY:
        try:
            raw, f = _open_rawpy(item.raw_path)
            try:
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    with Image.open(io.BytesIO(thumb.data)) as im:
                        try:
                            im.draft("RGB", (max_edge * 2, max_edge * 2))
                        except Exception:
                            pass
                        ex = im.getexif()
                        if ex and int(ex.get(274, 1)) != 1:
                            im = ImageOps.exif_transpose(im)
                        else:
                            flip = getattr(raw.sizes, "flip", 0)
                            if flip == 6:
                                im = im.rotate(-90, expand=True)
                            elif flip == 5:
                                im = im.rotate(90, expand=True)
                            elif flip == 3:
                                im = im.rotate(180, expand=True)
                        im = im.convert("RGB") if im.mode != "RGB" else im
                        w, h = im.size
                        if max(w, h) > max_edge:
                            sc = max_edge / float(max(w, h))
                            im = im.resize((max(1, int(round(w * sc))), max(1, int(round(h * sc)))), Image.Resampling.BILINEAR)
                        return np.array(im, dtype=np.uint8)
                elif thumb.format == rawpy.ThumbFormat.BITMAP:
                    rgb = np.asarray(thumb.data, dtype=np.uint8)
                    h, w = rgb.shape[:2]
                    if max(w, h) > max_edge:
                        sc = max_edge / float(max(w, h))
                        rgb = cv2.resize(rgb, (max(1, int(w * sc)), max(1, int(h * sc))), interpolation=cv2.INTER_AREA)
                    return rgb
            finally:
                raw.close()
                f.close()
        except Exception:
            pass

    try:
        return _load_std_rgb(item.primary_path, max_dim=max_edge)
    except Exception:
        return None


def _extract_embedded_rgb_from_raw(raw_obj) -> Optional[np.ndarray]:
    """Extracts the in-camera Embedded JPEG directly from an already-opened rawpy handle (0 extra disk I/O!)."""
    try:
        thumb = raw_obj.extract_thumb()
        if thumb.format == rawpy.ThumbFormat.JPEG:
            with Image.open(io.BytesIO(thumb.data)) as im:
                ex = im.getexif()
                if ex and int(ex.get(274, 1)) != 1:
                    im = ImageOps.exif_transpose(im)
                else:
                    flip = getattr(raw_obj.sizes, "flip", 0)
                    if flip == 6:
                        im = im.rotate(-90, expand=True)
                    elif flip == 5:
                        im = im.rotate(90, expand=True)
                    elif flip == 3:
                        im = im.rotate(180, expand=True)
                return np.array(im.convert("RGB"), dtype=np.uint8)
        elif thumb.format == rawpy.ThumbFormat.BITMAP:
            return np.asarray(thumb.data, dtype=np.uint8)
    except Exception:
        return None
    return None


def match_raw_to_camera_preview(raw_img: np.ndarray, emb_rgb8: np.ndarray) -> np.ndarray:
    """
    CNT Pick v5.0 — True Camera Preview Color + Real RAW Optical Sharpness Fusion (Pan-Sharpening):
      - Takes 100.000% of COLOR (Cr, Cb) and LOW-FREQUENCY TONE (Exposure, Local DRO, Shadow Depth,
        Black Hair, Vivid Reds, Skin Tone) DIRECTLY from the Camera's Embedded JPEG Preview!
      - Takes 100% of HIGH-FREQUENCY OPTICAL SHARPNESS (eyelashes, hair strands, dress lace) from
        the real LibRaw RAW sensor!
      - 2-Stage Sub-Pixel Registration (7-term Radial Lens Distortion Polynomial + Smooth Residual Flow)
        aligns RAW luminance onto the Camera Preview's lens-corrected straight-line geometry (< 0.25 px).
      - Exact Complementary Frequency Fusion: LowPass(Y_preview) + HighPass(Y_raw) = 1.000 All-Pass Gain
        (zero double-edge halos, zero color drift, pure CV_32F OpenCV 5.x safe!).
    """
    is_16 = (raw_img.dtype == np.uint16)
    rh, rw = raw_img.shape[:2]
    ar_r = rw / max(1.0, float(rh))

    # Fast float32 luminance of full-res RAW (1 channel -> low RAM even at 42MP!)
    if is_16:
        inv_max = np.float32(1.0 / 65535.0)
        raw_y_full = (
            np.float32(0.299 * inv_max) * raw_img[:, :, 0].astype(np.float32)
            + np.float32(0.587 * inv_max) * raw_img[:, :, 1].astype(np.float32)
            + np.float32(0.114 * inv_max) * raw_img[:, :, 2].astype(np.float32)
        )
    else:
        raw_y_full = cv2.cvtColor(raw_img, cv2.COLOR_RGB2GRAY).astype(np.float32) * np.float32(1.0 / 255.0)

    # Step 0: Auto-find matching orientation (0, 90, 180, 270) on 360px grid
    sc1 = min(1.0, 360.0 / float(max(rw, rh)))
    sw1, sh1 = max(48, int(round(rw * sc1))), max(48, int(round(rh * sc1)))
    ry_s1 = cv2.resize(raw_y_full, (sw1, sh1), interpolation=cv2.INTER_AREA)
    my1, mx1 = max(4, int(sh1 * 0.06)), max(4, int(sw1 * 0.06))
    ry_c1 = ry_s1[my1:sh1 - my1, mx1:sw1 - mx1].ravel()

    best_corr = -2.0
    best_emb = None
    best_ey1 = None
    for k_rot in (0, 1, 2, 3):
        cand = emb_rgb8 if k_rot == 0 else np.rot90(emb_rgb8, k_rot)
        ch_e, cw_e = cand.shape[:2]
        if abs((cw_e / max(1.0, float(ch_e))) - ar_r) > 0.08:
            continue
        ec1 = cv2.resize(cand, (sw1, sh1), interpolation=cv2.INTER_AREA)
        ey1 = cv2.cvtColor(ec1, cv2.COLOR_RGB2GRAY).astype(np.float32) * np.float32(1.0 / 255.0)
        ey_c1 = ey1[my1:sh1 - my1, mx1:sw1 - mx1].ravel()
        c_val = float(np.corrcoef(ry_c1, ey_c1)[0, 1]) if (ry_c1.std() > 1e-4 and ey_c1.std() > 1e-4) else 0.0
        if c_val > best_corr:
            best_corr = c_val
            best_emb = cand
            best_ey1 = ey1
            if best_corr > 0.85:
                break

    if best_emb is None or best_corr < 0.45:
        return cv2.resize(emb_rgb8, (rw, rh), interpolation=cv2.INTER_LANCZOS4)

    # If the camera's embedded JPEG is ALREADY nearly full-resolution (e.g. Canon/Nikon full-size preview),
    # it already has 100% color AND full sharpness -> return directly!
    if best_emb.shape[1] >= int(rw * 0.92) and best_emb.shape[0] >= int(rh * 0.92):
        return best_emb.copy()

    # Step 1A: Coarse Optical Flow (EMB -> RAW) on 360px + Robust IRLS Radial Lens Distortion Polynomial
    ry_u8_1 = cv2.equalizeHist(np.clip(ry_s1 * 255.0, 0, 255).astype(np.uint8))
    ey_u8_1 = cv2.equalizeHist(np.clip(best_ey1 * 255.0, 0, 255).astype(np.uint8))
    flow1 = cv2.calcOpticalFlowFarneback(
        ey_u8_1, ry_u8_1, None, pyr_scale=0.5, levels=4, winsize=21, iterations=3, poly_n=5, poly_sigma=1.2, flags=0
    )

    gy1, gx1 = np.mgrid[0:sh1, 0:sw1].astype(np.float32)
    xn1 = (gx1 - sw1 * 0.5) / (sw1 * 0.5)
    yn1 = (gy1 - sh1 * 0.5) / (sh1 * 0.5)
    r2_1 = xn1 * xn1 + yn1 * yn1

    gx_e = cv2.Sobel(np.ascontiguousarray(best_ey1, dtype=np.float32), cv2.CV_32F, 1, 0, ksize=3)
    gy_e = cv2.Sobel(np.ascontiguousarray(best_ey1, dtype=np.float32), cv2.CV_32F, 0, 1, ksize=3)
    tex_e = np.hypot(gx_e, gy_e)
    fit_m = np.zeros((sh1, sw1), dtype=bool)
    fit_m[my1:sh1 - my1, mx1:sw1 - mx1] = True
    fit_m &= (tex_e >= np.percentile(tex_e[fit_m], 40))

    if np.sum(fit_m) < 80:
        return cv2.resize(best_emb, (rw, rh), interpolation=cv2.INTER_LANCZOS4)

    xd, yd, r2d = xn1[fit_m], yn1[fit_m], r2_1[fit_m]
    dxn = flow1[:, :, 0][fit_m] / (sw1 * 0.5)
    dyn = flow1[:, :, 1][fit_m] / (sh1 * 0.5)

    Fx = np.stack([np.ones_like(xd), xd, yd, xd * r2d, xd * r2d * r2d, xd * xd, xd * yd], axis=1)
    Fy = np.stack([np.ones_like(yd), xd, yd, yd * r2d, yd * r2d * r2d, yd * yd, xd * yd], axis=1)
    wx = np.ones(len(xd), dtype=np.float32)
    wy = np.ones(len(yd), dtype=np.float32)
    for _ in range(3):
        px = np.linalg.lstsq(Fx * wx[:, None], (xd + dxn) * wx, rcond=None)[0]
        py = np.linalg.lstsq(Fy * wy[:, None], (yd + dyn) * wy, rcond=None)[0]
        wx = 1.0 / np.maximum(0.003, np.abs(Fx @ px - (xd + dxn)))
        wy = 1.0 / np.maximum(0.003, np.abs(Fy @ py - (yd + dyn)))

    # Step 1B: Fine Sub-Pixel Residual Flow Refinement on 640px grid (clamped & smoothed -> zero wobble!)
    sc2 = min(1.0, 640.0 / float(max(rw, rh)))
    sw2, sh2 = max(64, int(round(rw * sc2))), max(64, int(round(rh * sc2)))
    ry_s2 = cv2.resize(raw_y_full, (sw2, sh2), interpolation=cv2.INTER_AREA)
    ec2 = cv2.resize(best_emb, (sw2, sh2), interpolation=cv2.INTER_AREA)
    ey_s2 = cv2.cvtColor(ec2, cv2.COLOR_RGB2GRAY).astype(np.float32) * np.float32(1.0 / 255.0)

    gy2, gx2 = np.mgrid[0:sh2, 0:sw2].astype(np.float32)
    xn2 = (gx2 / max(1.0, sw2 - 1.0)) * 2.0 - 1.0
    yn2 = (gy2 / max(1.0, sh2 - 1.0)) * 2.0 - 1.0
    r2_2 = xn2 * xn2 + yn2 * yn2
    mx2_poly = (
        (px[0] + px[1] * xn2 + px[2] * yn2 + px[3] * xn2 * r2_2 + px[4] * xn2 * r2_2 * r2_2 + px[5] * xn2 * xn2 + px[6] * xn2 * yn2) * 0.5 + 0.5
    ) * (sw2 - 1.0)
    my2_poly = (
        (py[0] + py[1] * xn2 + py[2] * yn2 + py[3] * yn2 * r2_2 + py[4] * yn2 * r2_2 * r2_2 + py[5] * yn2 * yn2 + py[6] * xn2 * yn2) * 0.5 + 0.5
    ) * (sh2 - 1.0)
    ry_poly2 = cv2.remap(ry_s2, mx2_poly.astype(np.float32), my2_poly.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    flow_res = cv2.calcOpticalFlowFarneback(
        cv2.equalizeHist(np.clip(ey_s2 * 255.0, 0, 255).astype(np.uint8)),
        cv2.equalizeHist(np.clip(ry_poly2 * 255.0, 0, 255).astype(np.uint8)),
        None, pyr_scale=0.5, levels=3, winsize=21, iterations=3, poly_n=5, poly_sigma=1.2, flags=0,
    )
    res_x = cv2.GaussianBlur(np.ascontiguousarray(np.clip(flow_res[:, :, 0], -5.0, 5.0), dtype=np.float32), (0, 0), sigmaX=10.0)
    res_y = cv2.GaussianBlur(np.ascontiguousarray(np.clip(flow_res[:, :, 1], -5.0, 5.0), dtype=np.float32), (0, 0), sigmaX=10.0)
    mx2_fin = (mx2_poly + res_x).astype(np.float32)
    my2_fin = (my2_poly + res_y).astype(np.float32)

    ry_fin2 = cv2.remap(ry_s2, mx2_fin, my2_fin, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    my2, mx2_b = max(6, int(sh2 * 0.05)), max(6, int(sw2 * 0.05))
    fin_corr = float(np.corrcoef(ey_s2[my2:sh2 - my2, mx2_b:sw2 - mx2_b].ravel(), ry_fin2[my2:sh2 - my2, mx2_b:sw2 - mx2_b].ravel())[0, 1])

    # Safety fallback if framing genuinely does not match
    if fin_corr < 0.88:
        return cv2.resize(best_emb, (rw, rh), interpolation=cv2.INTER_LANCZOS4)

    # Step 2: Warp full-res RAW luminance cleanly onto Camera Preview's lens-corrected geometry
    map_x_full = cv2.resize(mx2_fin * np.float32((rw - 1.0) / max(1.0, sw2 - 1.0)), (rw, rh), interpolation=cv2.INTER_LINEAR)
    map_y_full = cv2.resize(my2_fin * np.float32((rh - 1.0) / max(1.0, sh2 - 1.0)), (rw, rh), interpolation=cv2.INTER_LINEAR)
    raw_y_aligned = cv2.remap(raw_y_full, map_x_full, map_y_full, interpolation=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    del map_x_full, map_y_full, raw_y_full

    # Step 3: Tone-match raw_y_aligned luminance to Camera Preview luminance (for exact detail amplitude!)
    qs = np.concatenate([np.linspace(0.0005, 0.02, 12), np.linspace(0.025, 0.975, 96), np.linspace(0.98, 0.9995, 12)])
    sq = np.quantile(ry_fin2[my2:sh2 - my2, mx2_b:sw2 - mx2_b], qs).astype(np.float32)
    dq = np.quantile(ey_s2[my2:sh2 - my2, mx2_b:sw2 - mx2_b], qs).astype(np.float32)
    us, ui = np.unique(np.maximum.accumulate(np.concatenate([[0.0], sq, [1.0]])), return_index=True)
    ud = np.maximum.accumulate(np.concatenate([[0.0], dq, [1.0]]))[ui]
    y_lut = np.interp(np.linspace(0.0, 1.0, 4096, dtype=np.float32), us, ud).astype(np.float32)
    raw_y_toned = y_lut[np.clip(np.rint(raw_y_aligned * np.float32(4095.0)).astype(np.int32), 0, 4095)]
    del raw_y_aligned

    # Step 4: Upscale Camera Preview with Lanczos4 & perform Exact Complementary YCrCb Frequency Fusion!
    #   - Cr, Cb = 100.000% UNTOUCHED Camera Preview Chroma!
    #   - Y_low  = 100.000% UNTOUCHED Camera Preview Exposure, Local DRO & Shadow Depth!
    #   - Y_hi   = 100.000% REAL RAW Sensor Optical Sharpness!
    emb_hi = cv2.resize(best_emb, (rw, rh), interpolation=cv2.INTER_LANCZOS4)
    emb_ycrcb = cv2.cvtColor(emb_hi, cv2.COLOR_RGB2YCrCb)
    del emb_hi
    emb_y = emb_ycrcb[:, :, 0].astype(np.float32) * np.float32(1.0 / 255.0)

    upscale_ratio = max(1.1, float(rw) / float(best_emb.shape[1]))
    sigma_cut = float(np.clip(upscale_ratio * 0.90, 1.1, 4.2))
    emb_y_low = cv2.GaussianBlur(emb_y, (0, 0), sigmaX=sigma_cut)
    raw_y_low = cv2.GaussianBlur(raw_y_toned, (0, 0), sigmaX=sigma_cut)
    raw_y_hi = raw_y_toned - raw_y_low
    del raw_y_toned

    dro_gain = np.clip((emb_y_low + np.float32(0.08)) / (raw_y_low + np.float32(0.08)), np.float32(0.75), np.float32(1.40))
    noise_gate = np.clip((np.abs(raw_y_hi) - np.float32(0.002)) / np.float32(0.0055), np.float32(0.0), np.float32(1.0))
    y_fused = np.clip(emb_y_low + raw_y_hi * dro_gain * noise_gate, np.float32(0.0), np.float32(1.0))
    del emb_y, emb_y_low, raw_y_low, raw_y_hi, dro_gain, noise_gate

    emb_ycrcb[:, :, 0] = np.clip(np.rint(y_fused * np.float32(255.0)), 0, 255).astype(np.uint8)
    del y_fused
    return cv2.cvtColor(emb_ycrcb, cv2.COLOR_YCrCb2RGB)


def decode_photo_rgb(
    item: PhotoItem,
    tier: str = "half_raw",
    sharpen_amount: float = 0.34,
    contrast_boost: float = 0.08,
    prefer_paired_jpg: bool = False,
    color_mode: str = "camera_match",  # "camera_match" (sharp RAW + exact camera color!), "embedded", "raw_flat"
) -> Tuple[np.ndarray, str, Tuple[int, int]]:
    """
    3-Tier Progressive Decoder with 16-bit Camera Color Matching:
      - color_mode='camera_match' (DEFAULT): Decodes 16-bit Real RAW (10.5MP / 42MP) AND matches
        exposure, DRO shadows & color warmth 1:1 to the camera's Embedded JPEG!
      - color_mode='embedded' (or tier='embedded'): Shows the camera's exact Embedded JPEG preview.
      - color_mode='raw_flat': Raw LibRaw linear-headroom output without lifting shadows.
    """
    if (not item.is_raw) or (prefer_paired_jpg and item.jpg_path and os.path.isfile(item.jpg_path)):
        src = item.jpg_path if (item.jpg_path and os.path.isfile(item.jpg_path)) else item.primary_path
        max_d = 1600 if tier == "embedded" else (3400 if tier == "half_raw" else None)
        rgb = _load_std_rgb(src, max_dim=max_d)
        h, w = rgb.shape[:2]
        lbl = f"JPG Gốc ({w}×{h})"
        return rgb, lbl, (w, h)

    if not HAS_RAWPY:
        rgb = extract_fast_thumbnail_rgb(item, max_edge=2048)
        if rgb is None:
            raise RuntimeError("Cần cài đặt thư viện rawpy (pip install rawpy) để đọc RAW.")
        h, w = rgb.shape[:2]
        return rgb, f"Preview Nhúng ({w}×{h})", (w, h)

    # Direct Embedded Camera Preview Mode
    if tier == "embedded" or color_mode == "embedded":
        raw, f = _open_rawpy(item.raw_path)
        try:
            emb = _extract_embedded_rgb_from_raw(raw)
            if emb is not None:
                h, w = emb.shape[:2]
                tag = "Preview máy (Màu gốc)" if color_mode == "embedded" else "Xem nhanh"
                return emb, f"{tag} ({w}×{h})", (w, h)
        finally:
            raw.close()
            f.close()

    # Real RAW Sensor Demosaic via LibRaw
    raw, f = _open_rawpy(item.raw_path)
    try:
        emb_ref = _extract_embedded_rgb_from_raw(raw) if color_mode == "camera_match" else None
        is_fusion = (emb_ref is not None)
        no_ab = True if (color_mode == "raw_flat") else False

        if tier == "full_raw":
            raw_out = raw.postprocess(
                demosaic_algorithm=rawpy.DemosaicAlgorithm.AHD,
                half_size=False,
                use_camera_wb=True,
                no_auto_bright=no_ab,
                auto_bright_thr=0.006,
                bright=1.0,
                highlight_mode=(rawpy.HighlightMode.Clip if is_fusion else rawpy.HighlightMode.Blend),
                output_color=rawpy.ColorSpace.sRGB,
                output_bps=8,
                gamma=(2.222, 4.5),
                fbdd_noise_reduction=rawpy.FBDDNoiseReductionMode.Light,
            )
            lbl_prefix = "Màu Preview + Nét RAW 1:1" if is_fusion else ("RAW Full 1:1 · Phẳng" if color_mode == "raw_flat" else "RAW Full 1:1")
            sharp_a = (sharpen_amount * 0.65) if is_fusion else sharpen_amount
        else:
            raw_out = raw.postprocess(
                demosaic_algorithm=rawpy.DemosaicAlgorithm.LINEAR,
                half_size=True,
                use_camera_wb=True,
                no_auto_bright=no_ab,
                auto_bright_thr=0.006,
                bright=1.0,
                highlight_mode=(rawpy.HighlightMode.Clip if is_fusion else rawpy.HighlightMode.Blend),
                output_color=rawpy.ColorSpace.sRGB,
                output_bps=8,
                gamma=(2.222, 4.5),
            )
            lbl_prefix = "Màu Preview + Nét RAW" if is_fusion else ("RAW Siêu Nét · Phẳng" if color_mode == "raw_flat" else "RAW Siêu Nét")
            sharp_a = min(0.30, sharpen_amount * 0.70) if is_fusion else min(0.45, sharpen_amount * 1.15)
    finally:
        raw.close()
        f.close()

    if emb_ref is not None:
        rgb = match_raw_to_camera_preview(raw_out, emb_ref)
    else:
        rgb = raw_out
        if contrast_boost > 0 and color_mode != "raw_flat":
            rgb = _apply_tone_contrast_polish(rgb, contrast=contrast_boost)

    if sharp_a > 0:
        rgb = _apply_luma_micro_sharpen(rgb, amount=sharp_a, sigma=0.80)

    h, w = rgb.shape[:2]
    return rgb, f"{lbl_prefix} ({w}×{h})", (w, h)


def render_focus_peaking(rgb: np.ndarray, sensitivity: float = 0.58) -> np.ndarray:
    out = rgb.copy()
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3))
    p99 = float(np.percentile(lap, 98.5))
    thresh = max(18.0, p99 * (1.25 - 0.65 * sensitivity))
    mask = lap >= thresh
    if np.any(mask):
        out[mask, 0] = (out[mask, 0].astype(np.uint16) * 3 // 10).astype(np.uint8)
        out[mask, 1] = np.minimum(255, out[mask, 1].astype(np.uint16) // 2 + 135).astype(np.uint8)
        out[mask, 2] = (out[mask, 2].astype(np.uint16) * 4 // 10).astype(np.uint8)
    return out


# ---------------------------------------------------------------------------
# Pro Local AI Auto-Analysis (YuNet + MediaPipe FaceMesh 478 + EyeGuard CNN + MobileNetV3)
# ---------------------------------------------------------------------------

def _hamming64(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def analyze_single_photo_metrics(item: PhotoItem) -> Dict[str, Any]:
    """
    Runs the 4-Model Pro Local AI pipeline on Camera-Color-Matched Half-Size RAW (or JPG):
      - Well-lit faces (thanks to 16-bit camera color match) -> much higher YuNet/FaceMesh/EyeCNN accuracy!
      - MobileNetV3 1024-D deep embedding for semantic duplicate/burst clustering.
      - Eye-localized sharpness (zero false blur on f/1.4-f/1.8 bokeh!).
    """
    rgb, _, _ = decode_photo_rgb(
        item,
        tier="half_raw",
        sharpen_amount=0.0,
        contrast_boost=0.0,
        prefer_paired_jpg=True,
        color_mode="camera_match",
    )
    metrics = aic.analyze_photo_pro(rgb)
    metrics["capture_ts"] = float(item.capture_ts or 0.0)
    return metrics


def apply_ai_analysis_thresholds(
    items: List[PhotoItem],
    metrics_map: Dict[int, Dict[str, Any]],
    check_dup: bool = True,
    check_blur: bool = True,
    check_exposure: bool = False,
    check_blink: bool = True,
    sensitivity: str = "medium",  # "low", "medium", "high"
) -> Dict[str, int]:
    """
    Applies sensitivity thresholds instantaneously (no re-scanning needed!):
      - Burst/Duplicate clustering: MobileNetV3 1024-D Cosine Similarity (+ dHash fallback)
      - Blink detection: MediaPipe 478-pt EAR + EyeGuard Eye-State CNN fusion probability
      - Blur detection: Eye/Face Tenengrad + Laplacian sharpness
      - Exposure check: Wedding-safe highlight/shadow clipping guard
    """
    cos_thr = {"low": 0.87, "medium": 0.81, "high": 0.74}.get(sensitivity, 0.81)
    ham_thr = {"low": 8, "medium": 11, "high": 14}.get(sensitivity, 11)
    blur_thr = {"low": 22.0, "medium": 28.0, "high": 36.0}.get(sensitivity, 28.0)
    blink_prob_thr = {"low": 0.68, "medium": 0.56, "high": 0.45}.get(sensitivity, 0.56)
    dark_luma_thr = {"low": 26.0, "medium": 36.0, "high": 46.0}.get(sensitivity, 36.0)
    bright_clip_thr = {"low": 0.34, "medium": 0.24, "high": 0.16}.get(sensitivity, 0.24)

    for idx, it in enumerate(items):
        m = metrics_map.get(idx)
        it.dup_group_id = -1
        it.is_best_in_group = False
        it.is_dup_discard = False
        it.is_blurry = False
        it.exposure_issue = ""
        it.is_blink = False
        if not m:
            continue
        it.ai_analyzed = True
        it.sharpness_score = float(m.get("sharpness", 0.0))
        it.face_count = int(m.get("face_count", 0))

        if check_blur and it.sharpness_score < blur_thr:
            it.is_blurry = True
        if check_exposure:
            p50 = float(m.get("p50_luma", m.get("mean_luma", 128.0)))
            if float(m.get("mean_luma", 128.0)) < dark_luma_thr or (p50 < dark_luma_thr + 4.0 and float(m.get("dark_ratio", 0.0)) > 0.65):
                it.exposure_issue = "dark"
            elif float(m.get("bright_ratio", 0.0)) > bright_clip_thr:
                it.exposure_issue = "over"
        if check_blink and it.face_count > 0 and float(m.get("blink_prob", 0.0)) >= blink_prob_thr:
            it.is_blink = True

    def _is_similar(idx_a: int, idx_b: int) -> bool:
        ma, mb = metrics_map[idx_a], metrics_map[idx_b]
        ea, eb = ma.get("embed"), mb.get("embed")
        sim = aic.cosine_similarity_fp16(ea, eb)
        if sim is not None:
            ts_a = float(ma.get("capture_ts", 0.0))
            ts_b = float(mb.get("capture_ts", 0.0))
            dt = abs(ts_b - ts_a) if (ts_a > 0 and ts_b > 0) else 0.0
            # Photos shot within 25s burst window use standard threshold; distant time requires very high cosine
            req = cos_thr if dt <= 25.0 else min(0.93, cos_thr + 0.07)
            return sim >= req
        return _hamming64(int(ma["dhash"]), int(mb["dhash"])) <= ham_thr

    dup_groups = 0
    if check_dup:
        n = len(items)
        i = 0
        while i < n:
            if i not in metrics_map:
                i += 1
                continue
            cluster = [i]
            j = i + 1
            while j < n and j - i <= 18:
                if j in metrics_map:
                    if _is_similar(i, j) or _is_similar(cluster[-1], j):
                        cluster.append(j)
                    else:
                        break
                j += 1
            if len(cluster) >= 2:
                for k in cluster:
                    items[k].dup_group_id = dup_groups
                best_k = max(
                    cluster,
                    key=lambda k: (
                        0 if items[k].is_blink else 1,
                        0 if items[k].exposure_issue else 1,
                        -float(metrics_map[k].get("blink_prob", 0.0)) * 0.5,
                        items[k].sharpness_score,
                    ),
                )
                items[best_k].is_best_in_group = True
                for k in cluster:
                    if k != best_k:
                        items[k].is_dup_discard = True
                dup_groups += 1
                i = cluster[-1] + 1
            else:
                i += 1

    n_reject = sum(1 for x in items if x.is_ai_reject)
    n_dup_disc = sum(1 for x in items if x.is_dup_discard)
    n_blur = sum(1 for x in items if x.is_blurry)
    n_exp = sum(1 for x in items if bool(x.exposure_issue))
    n_blink = sum(1 for x in items if x.is_blink)
    n_pass = sum(1 for x in items if x.ai_analyzed and not x.is_ai_reject)

    return {
        "analyzed": len(metrics_map),
        "reject_total": n_reject,
        "dup_discard": n_dup_disc,
        "dup_groups": dup_groups,
        "blur": n_blur,
        "exposure": n_exp,
        "blink": n_blink,
        "pass": n_pass,
    }


# ---------------------------------------------------------------------------
# Client Number Filter ("Lọc ảnh theo số khách chọn" — Ctrl+Shift+L)
# ---------------------------------------------------------------------------

def parse_client_photo_numbers(raw_text: str) -> List[str]:
    """
    Parses messy Zalo / Messenger client messages into clean normalized photo numbers!
    Supports ranges like '200-205' or '0120 - 0123', comma/space/newline lists, and prefixed names like 'CNT0123'.
    """
    if not raw_text:
        return []
    out: List[str] = []
    seen = set()

    # 1. Expand ranges first (e.g., 200-205 or 0200-0205)
    def _repl_range(m):
        a_s, b_s = m.group(1), m.group(2)
        a, b = int(a_s), int(b_s)
        if 0 <= b - a <= 500:
            pad = max(len(a_s), len(b_s))
            for v in range(a, b + 1):
                tok = str(v).zfill(pad) if a_s.startswith("0") else str(v)
                if tok not in seen:
                    seen.add(tok)
                    out.append(tok)
        return " "

    cleaned = re.sub(r"\b(\d{1,6})\s*[-–—~]\s*(\d{1,6})\b", _repl_range, raw_text)

    # 2. Extract remaining numbers (standalone or trailing digits of filenames like CNT01087)
    for tok in re.findall(r"(?:[A-Za-z_]+)?(\d{1,6})", cleaned):
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def match_items_by_client_numbers(items: List[PhotoItem], numbers: List[str]) -> Tuple[List[int], List[str]]:
    """
    Matches parsed numbers against photo stems robustly:
      - '12' matches 'CNT0012', 'DSC00012', 'IMG_0012', '12' (comparing integer value of trailing digits)
    Returns (matched_indices, unmatched_numbers).
    """
    # Build lookup by trailing integer value + exact trailing digit string
    int_to_indices: Dict[int, List[int]] = {}
    for idx, it in enumerate(items):
        m = re.search(r"(\d+)$", it.stem)
        if m:
            num_val = int(m.group(1))
            int_to_indices.setdefault(num_val, []).append(idx)

    matched_set = set()
    matched_order: List[int] = []
    missing: List[str] = []

    for tok in numbers:
        try:
            val = int(tok)
        except Exception:
            missing.append(tok)
            continue
        hits = int_to_indices.get(val)
        if hits:
            for h_idx in hits:
                if h_idx not in matched_set:
                    matched_set.add(h_idx)
                    matched_order.append(h_idx)
        else:
            missing.append(tok)

    return matched_order, missing


# ---------------------------------------------------------------------------
# Multi-Camera Sort & Rename ("Sắp xếp & đổi tên bộ ảnh nhiều máy" — Ctrl+Shift+O)
# ---------------------------------------------------------------------------

def inspect_multicam_root(root_dir: str) -> List[Dict[str, Any]]:
    """Scans root folder + immediate subfolders (each subfolder = 1 camera) and counts JPG/RAW/Video."""
    if not root_dir or not os.path.isdir(root_dir):
        return []
    rows = []

    def _count_dir(dpath: str, display_name: str, is_root: bool):
        n_jpg, n_raw, n_vid, n_other = 0, 0, 0, 0
        try:
            for nm in os.listdir(dpath):
                fp = os.path.join(dpath, nm)
                if not os.path.isfile(fp):
                    continue
                ext = os.path.splitext(nm)[1].lower()
                if ext in RAW_EXTENSIONS:
                    n_raw += 1
                elif ext in STD_EXTENSIONS:
                    n_jpg += 1
                elif ext in VIDEO_EXTENSIONS:
                    n_vid += 1
                elif ext != ".xmp":
                    n_other += 1
        except Exception:
            pass
        if is_root and (n_jpg + n_raw + n_vid == 0):
            return
        rows.append({
            "path": dpath,
            "name": display_name,
            "is_root": is_root,
            "jpg": n_jpg,
            "raw": n_raw,
            "video": n_vid,
            "other": n_other,
            "offset_min": 0,
            "is_bride": ("gái" in display_name.lower() or "gai" in display_name.lower()),
        })

    _count_dir(root_dir, "(ảnh nằm ngay trong thư mục tổng)", True)
    try:
        for nm in sorted(os.listdir(root_dir)):
            sub = os.path.join(root_dir, nm)
            if os.path.isdir(sub) and nm not in ("File_Lẻ", "File_Video", "File_Rác"):
                _count_dir(sub, nm, False)
    except Exception:
        pass
    return rows


def plan_multicam_sort_rename(
    root_dir: str,
    cam_configs: List[Dict[str, Any]],
    prefix: str = "CNT",
    start_num: int = 1,
    digits: int = 4,
    group_by_date: bool = True,
    require_pair_jpg_raw: bool = False,
    move_video_and_junk: bool = True,
    bride_suffix: str = "Nhà Gái",
) -> List[Tuple[str, str, str]]:
    """
    Builds a safe preview plan of (src_path, dst_path, category) without modifying any files yet.
    """
    photo_groups: List[Dict[str, Any]] = []
    extra_moves: List[Tuple[str, str, str]] = []

    for cfg in cam_configs:
        dpath = cfg["path"]
        offset_sec = float(cfg.get("offset_min", 0)) * 60.0
        is_bride = bool(cfg.get("is_bride", False))
        if not os.path.isdir(dpath):
            continue

        by_stem: Dict[str, Dict[str, str]] = {}
        for nm in sorted(os.listdir(dpath)):
            fp = os.path.join(dpath, nm)
            if not os.path.isfile(fp):
                continue
            stem, ext = os.path.splitext(nm)
            ext_l = ext.lower()
            if ext_l in RAW_EXTENSIONS:
                by_stem.setdefault(stem.lower(), {})["raw"] = fp
            elif ext_l in STD_EXTENSIONS:
                by_stem.setdefault(stem.lower(), {})["jpg"] = fp
            elif ext_l == ".xmp":
                by_stem.setdefault(stem.lower(), {})["xmp"] = fp
            elif move_video_and_junk:
                if ext_l in VIDEO_EXTENSIONS:
                    extra_moves.append((fp, os.path.join(root_dir, "File_Video", nm), "Video"))
                else:
                    extra_moves.append((fp, os.path.join(root_dir, "File_Rác", nm), "Rác"))

        for _, fdict in by_stem.items():
            rp = fdict.get("raw", "")
            jp = fdict.get("jpg", "")
            xp = fdict.get("xmp", "")
            if not rp and not jp:
                continue
            if require_pair_jpg_raw and not (rp and jp):
                for p in (rp, jp, xp):
                    if p:
                        extra_moves.append((p, os.path.join(root_dir, "File_Lẻ", os.path.basename(p)), "File_Lẻ"))
                continue
            ref = jp or rp
            ts, _, _ = read_exif_basic(ref)
            adj_ts = ts + offset_sec
            date_tag = datetime.fromtimestamp(adj_ts).strftime("%Y-%m-%d") if adj_ts > 0 else "Khong_Ngay"
            photo_groups.append({
                "adj_ts": adj_ts,
                "date_tag": date_tag,
                "is_bride": is_bride,
                "raw": rp,
                "jpg": jp,
                "xmp": xp,
            })

    # Sort all cameras chronologically by adjusted capture timestamp!
    photo_groups.sort(key=lambda g: (g["adj_ts"], g["raw"] or g["jpg"]))

    plan: List[Tuple[str, str, str]] = []
    cur_n = int(start_num)
    clean_pre = prefix.strip() or "CNT"

    for grp in photo_groups:
        new_stem = f"{clean_pre}_{cur_n:0{digits}d}"
        cur_n += 1

        if group_by_date:
            folder_nm = f"{grp['date_tag']} {bride_suffix.strip()}" if (grp["is_bride"] and bride_suffix.strip()) else grp["date_tag"]
            dst_dir = os.path.join(root_dir, folder_nm)
        else:
            dst_dir = os.path.join(root_dir, bride_suffix.strip()) if (grp["is_bride"] and bride_suffix.strip()) else root_dir

        for k in ("raw", "jpg", "xmp"):
            src = grp[k]
            if src:
                ext = os.path.splitext(src)[1]
                plan.append((src, os.path.join(dst_dir, new_stem + ext), "Ảnh"))

    plan.extend(extra_moves)
    return plan


def execute_multicam_plan(plan: List[Tuple[str, str, str]]) -> Tuple[int, int]:
    """Two-phase collision-safe rename/move so swapping filenames never overwrites an existing file!"""
    ok_c, fail_c = 0, 0
    staged: List[Tuple[str, str]] = []
    uid = hashlib.md5(str(time.time()).encode()).hexdigest()[:6]

    for src, dst, _ in plan:
        if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst)):
            ok_c += 1
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp_dst = dst + f".__cnttmp_{uid}"
            shutil.move(src, tmp_dst)
            staged.append((tmp_dst, dst))
        except Exception:
            fail_c += 1

    for tmp_p, final_dst in staged:
        try:
            out_p = final_dst
            if os.path.exists(out_p):
                st, ex = os.path.splitext(out_p)
                out_p = f"{st}_{uid}{ex}"
            os.replace(tmp_p, out_p)
            ok_c += 1
        except Exception:
            fail_c += 1

    return ok_c, fail_c


# ---------------------------------------------------------------------------
# Full-Res Ultra-Sharp JPG Batch Export & File Copy/Move/Rename Helpers
# ---------------------------------------------------------------------------

def export_single_sharp_jpg(
    item: PhotoItem,
    out_dir: str,
    quality: int = 96,
    subsampling: int = 0,
    max_long_edge: int = 0,
    sharpen_amount: float = 0.35,
    contrast_boost: float = 0.08,
    use_paired_jpg_if_exists: bool = False,
    color_mode: str = "camera_match",
) -> Tuple[str, bool, str]:
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{item.stem}.jpg")
    try:
        has_dev = item.has_develop_edits
        if (not has_dev) and use_paired_jpg_if_exists and item.jpg_path and os.path.isfile(item.jpg_path) and max_long_edge == 0:
            shutil.copy2(item.jpg_path, out_path)
            sz_mb = os.path.getsize(out_path) / (1024.0 * 1024.0)
            return out_path, True, f"Copy JPG gốc ({sz_mb:.1f} MB)"

        rgb, _, (w, h) = decode_photo_rgb(
            item,
            tier=("embedded" if color_mode == "embedded" else "full_raw"),
            sharpen_amount=(0.0 if color_mode == "embedded" else sharpen_amount),
            contrast_boost=(0.0 if color_mode == "embedded" else contrast_boost),
            prefer_paired_jpg=use_paired_jpg_if_exists,
            color_mode=color_mode,
        )
        if has_dev:
            import quick_develop as qdev
            rgb = qdev.apply_develop_rgb(rgb, item.dev_params, apply_crop=True, fast_preview=False)
            h, w = rgb.shape[:2]
        pil_im = Image.fromarray(rgb)
        if max_long_edge > 0 and max(w, h) > max_long_edge:
            sc = max_long_edge / float(max(w, h))
            nw, nh = max(1, int(round(w * sc))), max(1, int(round(h * sc)))
            pil_im = pil_im.resize((nw, nh), Image.Resampling.LANCZOS)
            w, h = nw, nh

        save_kw: Dict[str, Any] = {
            "format": "JPEG",
            "quality": int(max(75, min(100, quality))),
            "subsampling": int(subsampling),
            "optimize": True,
            "icc_profile": _SRGB_PROFILE_BYTES,
        }
        exif_src = item.jpg_path if (item.jpg_path and os.path.isfile(item.jpg_path)) else item.primary_path
        try:
            with Image.open(exif_src) as src_im:
                raw_ex = src_im.info.get("exif")
                if raw_ex and len(raw_ex) < 62000:
                    save_kw["exif"] = raw_ex
        except Exception:
            pass

        try:
            pil_im.save(out_path, **save_kw)
        except Exception:
            save_kw.pop("exif", None)
            pil_im.save(out_path, **save_kw)

        sz_mb = os.path.getsize(out_path) / (1024.0 * 1024.0)
        return out_path, True, f"{w}×{h} ({sz_mb:.1f} MB)"
    except Exception as exc:
        return out_path, False, f"Lỗi: {exc}"


def batch_export_sharp_jpgs(
    items: List[PhotoItem],
    out_dir: str,
    quality: int = 96,
    subsampling: int = 0,
    max_long_edge: int = 0,
    sharpen_amount: float = 0.35,
    contrast_boost: float = 0.08,
    use_paired_jpg_if_exists: bool = False,
    color_mode: str = "camera_match",
    max_workers: int = 4,
    progress_cb: Optional[Callable[[int, int, str, bool, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    total = len(items)
    done, ok_cnt, fail_cnt = 0, 0, 0
    cancelled = False

    n_workers = max(1, min(8, int(max_workers)))
    ex = ThreadPoolExecutor(max_workers=n_workers)
    in_flight = set()
    it_iter = iter(items)
    exhausted = False
    window = n_workers * 2

    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            while not exhausted and len(in_flight) < window:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                try:
                    it = next(it_iter)
                except StopIteration:
                    exhausted = True
                    break
                fut = ex.submit(
                    export_single_sharp_jpg,
                    it, out_dir, quality, subsampling, max_long_edge,
                    sharpen_amount, contrast_boost, use_paired_jpg_if_exists, color_mode,
                )
                in_flight.add((fut, it.display_name))

            if cancelled or not in_flight:
                break

            futs_only = {f for f, _ in in_flight}
            done_futs, _ = wait(futs_only, timeout=0.08, return_when=FIRST_COMPLETED)
            still = set()
            for fut, nm in in_flight:
                if fut in done_futs:
                    try:
                        _, ok, msg = fut.result()
                    except Exception as exc:
                        ok, msg = False, str(exc)
                    done += 1
                    if ok:
                        ok_cnt += 1
                    else:
                        fail_cnt += 1
                    if progress_cb:
                        progress_cb(done, total, nm, ok, msg)
                else:
                    still.add((fut, nm))
            in_flight = still
    finally:
        ex.shutdown(wait=(not cancelled), cancel_futures=True)

    return {
        "total": total,
        "done": done,
        "ok": ok_cnt,
        "failed": fail_cnt,
        "cancelled": cancelled,
        "duration_sec": round(time.perf_counter() - t0, 1),
    }


def transfer_photo_items(
    items: List[PhotoItem],
    dst_dir: str,
    move: bool = False,
    include_xmp: bool = True,
) -> Tuple[int, int]:
    """Copy or Move selected PhotoItems (including paired RAW+JPG and .XMP sidecar)."""
    os.makedirs(dst_dir, exist_ok=True)
    ok_c, fail_c = 0, 0
    for it in items:
        try:
            files = []
            if it.raw_path and os.path.isfile(it.raw_path):
                files.append(it.raw_path)
            if it.jpg_path and os.path.isfile(it.jpg_path):
                files.append(it.jpg_path)
            if include_xmp:
                xp = os.path.splitext(it.primary_path)[0] + ".xmp"
                if not os.path.isfile(xp) and (it.rating > 0 or it.tagged or it.color_label):
                    write_xmp_metadata(it)
                if os.path.isfile(xp):
                    files.append(xp)
            for src in files:
                dst = os.path.join(dst_dir, os.path.basename(src))
                if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst)):
                    continue
                if move:
                    shutil.move(src, dst)
                else:
                    shutil.copy2(src, dst)
            ok_c += 1
        except Exception:
            fail_c += 1
    return ok_c, fail_c


def move_items_to_recycle_or_trash(items: List[PhotoItem], base_folder: str) -> Tuple[int, int]:
    """Moves deleted photos safely to Windows Recycle Bin (via SHFileOperationW) or _Trash fallback."""
    all_paths = []
    for it in items:
        for p in (it.raw_path, it.jpg_path, os.path.splitext(it.primary_path)[0] + ".xmp"):
            if p and os.path.isfile(p):
                all_paths.append(os.path.abspath(p))
    if not all_paths:
        return 0, 0

    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes

            class SHFILEOPSTRUCTW(ctypes.Structure):
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", wintypes.WORD),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", wintypes.LPVOID),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            FO_DELETE = 3
            FOF_ALLOWUNDO = 0x0040
            FOF_NOCONFIRMATION = 0x0010
            FOF_SILENT = 0x0004
            p_from = "\x00".join(all_paths) + "\x00\x00"
            op = SHFILEOPSTRUCTW(0, FO_DELETE, p_from, None, FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT, False, None, None)
            rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
            if rc == 0:
                return len(items), 0
        except Exception:
            pass

    trash_dir = os.path.join(base_folder or os.path.dirname(all_paths[0]), "_ThungRac_CNTPick")
    return transfer_photo_items(items, trash_dir, move=True, include_xmp=True)


# ---------------------------------------------------------------------------
# 1-Click In-App Auto-Updater (GitHub Releases API + version.json + Safe EXE Swap)
# ---------------------------------------------------------------------------

def parse_semver(ver_str: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver_str or "0"))
    if not nums:
        return (0, 0, 0)
    parts = [int(x) for x in nums[:4]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer_version(remote_ver: str, local_ver: str = APP_VERSION_STR) -> bool:
    return parse_semver(remote_ver) > parse_semver(local_ver)


def check_for_app_update(update_url: str, timeout: int = 10) -> Dict[str, Any]:
    """
    Checks for a newer CNT Pick release from either:
      1) GitHub Releases API (https://api.github.com/repos/chutoanfoto/CNT-Pick/releases/latest)
      2) Direct JSON manifest ({"version": "6.2.0", "download_url": "...", "notes": "...", "sha256": ""})
    """
    url = (update_url or "").strip()
    if not url:
        return {
            "ok": False,
            "configured": False,
            "has_update": False,
            "current_version": APP_VERSION_STR,
            "error": "Chưa cấu hình link nguồn cập nhật (GitHub Releases hoặc version.json).",
        }

    headers = {
        "User-Agent": f"CNT-Pick/{APP_VERSION_STR}",
        "Accept": "application/vnd.github+json, application/json",
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
    except urllib.error.HTTPError as e:
        return {
            "ok": False,
            "configured": True,
            "has_update": False,
            "current_version": APP_VERSION_STR,
            "error": f"Máy chủ báo lỗi HTTP {e.code}. Kiểm tra lại repo Public hoặc đã tạo Release chưa.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "configured": True,
            "has_update": False,
            "current_version": APP_VERSION_STR,
            "error": f"Không thể kết nối kiểm tra cập nhật: {exc}",
        }

    # Mode A: GitHub Releases API response
    if isinstance(data, dict) and "tag_name" in data and "assets" in data:
        latest_ver = str(data.get("tag_name", "")).lstrip("vV ").strip()
        notes = str(data.get("body") or "Bản cập nhật mới cải thiện giải mã RAW, AI lọc ảnh và hiệu năng.").strip()
        html_url = str(data.get("html_url") or "")
        dl_url = ""
        asset_name = ""
        asset_size = 0
        for asset in data.get("assets", []) or []:
            nm = str(asset.get("name", ""))
            if nm.lower().endswith(".exe"):
                dl_url = str(asset.get("browser_download_url", ""))
                asset_name = nm
                asset_size = int(asset.get("size") or 0)
                break
        if not dl_url:
            for asset in data.get("assets", []) or []:
                nm = str(asset.get("name", ""))
                if nm.lower().endswith(".zip"):
                    dl_url = str(asset.get("browser_download_url", ""))
                    asset_name = nm
                    asset_size = int(asset.get("size") or 0)
                    break
        return {
            "ok": True,
            "configured": True,
            "has_update": is_newer_version(latest_ver, APP_VERSION_STR),
            "current_version": APP_VERSION_STR,
            "latest_version": latest_ver or APP_VERSION_STR,
            "download_url": dl_url,
            "asset_name": asset_name,
            "asset_size": asset_size,
            "sha256": "",
            "notes": notes,
            "page_url": html_url,
            "error": "",
        }

    # Mode B: Custom version.json manifest
    if isinstance(data, dict) and "version" in data:
        latest_ver = str(data.get("version", "")).lstrip("vV ").strip()
        dl_url = str(data.get("download_url") or data.get("url") or "").strip()
        notes = str(data.get("notes") or data.get("changelog") or "Bản cập nhật mới.").strip()
        return {
            "ok": True,
            "configured": True,
            "has_update": is_newer_version(latest_ver, APP_VERSION_STR),
            "current_version": APP_VERSION_STR,
            "latest_version": latest_ver or APP_VERSION_STR,
            "download_url": dl_url,
            "asset_name": os.path.basename(dl_url.split("?")[0]) or "CNT Pick.exe",
            "asset_size": int(data.get("size_bytes") or 0),
            "sha256": str(data.get("sha256") or "").strip().lower(),
            "notes": notes,
            "page_url": str(data.get("page_url") or ""),
            "error": "",
        }

    return {
        "ok": False,
        "configured": True,
        "has_update": False,
        "current_version": APP_VERSION_STR,
        "error": "Định dạng JSON cập nhật không hợp lệ (cần GitHub Releases API hoặc version.json).",
    }


def download_update_file(
    download_url: str,
    dest_path: str,
    expected_sha256: str = "",
    verify_pe_exe: bool = True,
    progress_cb: Optional[Callable[[int, int, float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[bool, str]:
    """
    Downloads the new CNT Pick binary cleanly with speed reporting, PE 'MZ' header verification,
    and optional SHA-256 verification so an error page can NEVER overwrite a working app!
    """
    if not download_url:
        return False, "Không có link tải file cài đặt trong bản phát hành."

    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    tmp_path = dest_path + ".part"
    h_sha = hashlib.sha256()
    t0 = time.perf_counter()

    try:
        req = urllib.request.Request(download_url, headers={"User-Agent": f"CNT-Pick/{APP_VERSION_STR}"})
        with urllib.request.urlopen(req, timeout=35) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            first_bytes = b""
            with open(tmp_path, "wb") as f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        f.close()
                        try:
                            os.remove(tmp_path)
                        except Exception:
                            pass
                        return False, "Đã hủy tải bản cập nhật."
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    if len(first_bytes) < 4:
                        first_bytes += chunk[: 4 - len(first_bytes)]
                    f.write(chunk)
                    h_sha.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        dt = max(0.05, time.perf_counter() - t0)
                        speed_mbs = (downloaded / (1024.0 * 1024.0)) / dt
                        progress_cb(downloaded, total, speed_mbs)

        if verify_pe_exe:
            if not first_bytes.startswith(b"MZ"):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
                return False, "File tải về không phải file .exe hợp lệ (link có thể trả về trang web lỗi)."
            if os.path.getsize(tmp_path) < 8_000_000:
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
                return False, "File .exe tải về quá nhỏ / bị lỗi đường truyền."

        if expected_sha256:
            got = h_sha.hexdigest().lower()
            if got != expected_sha256.strip().lower():
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
                return False, "Sai mã kiểm tra toàn vẹn SHA-256 — đã hủy để bảo vệ phần mềm."

        os.replace(tmp_path, dest_path)
        return True, dest_path
    except Exception as exc:
        if os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        return False, f"Lỗi tải bản cập nhật: {exc}"


def clean_pyinstaller_env() -> Dict[str, str]:
    """Strips PyInstaller _MEI/_PYI env vars so a freshly spawned EXE runs as an isolated top-level app."""
    env = os.environ.copy()
    for k in list(env.keys()):
        if k.startswith("_PYI_") or k.startswith("_MEI") or k in ("TCL_LIBRARY", "TK_LIBRARY"):
            env.pop(k, None)
    return env


def _build_hidden_ps_update_b64(cur_exe: str, new_exe: str, bak_exe: str, pid: int) -> str:
    """Builds a UTF-16LE Base64 PowerShell command (zero temp .bat/.ps1 files, full Vietnamese Unicode path safe)."""
    def _ps_q(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    ps_script = (
        f"$pidOld = {int(pid)}; "
        f"$ppidOld = {int(os.getppid())}; "
        f"$cur = {_ps_q(cur_exe)}; "
        f"$new = {_ps_q(new_exe)}; "
        f"$bak = {_ps_q(bak_exe)}; "
        "foreach ($id in @($pidOld, $ppidOld)) { if ($id -gt 0) { try { Wait-Process -Id $id -Timeout 6 -ErrorAction SilentlyContinue } catch {} } }; "
        "try { Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and ($_.ExecutablePath.ToLower() -eq $cur.ToLower()) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } } catch {}; "
        "Start-Sleep -Milliseconds 350; "
        "$ok = $false; "
        "for ($i = 0; $i -lt 30; $i++) { "
        "  try { "
        "    if (Test-Path -LiteralPath $bak) { Remove-Item -LiteralPath $bak -Force -ErrorAction SilentlyContinue }; "
        "    if (Test-Path -LiteralPath $cur) { Move-Item -LiteralPath $cur -Destination $bak -Force }; "
        "    Move-Item -LiteralPath $new -Destination $cur -Force; "
        "    if (Test-Path -LiteralPath $cur) { $ok = $true; break }; "
        "  } catch { Start-Sleep -Milliseconds 300 } "
        "}; "
        "if ($ok) { "
        "  if (Test-Path -LiteralPath $bak) { Remove-Item -LiteralPath $bak -Force -ErrorAction SilentlyContinue }; "
        "  Start-Process -FilePath $cur; "
        "} else { "
        "  if ((-not (Test-Path -LiteralPath $cur)) -and (Test-Path -LiteralPath $bak)) { Move-Item -LiteralPath $bak -Destination $cur -Force -ErrorAction SilentlyContinue }; "
        "  if (Test-Path -LiteralPath $cur) { Start-Process -FilePath $cur }; "
        "}"
    )
    return base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")


def launch_windows_exe_self_update(new_exe_path: str, target_version: str = "") -> Tuple[bool, str]:
    """
    100% Silent, Zero-CMD-Window Windows Self-Updater (Windows 10 & Windows 11 Terminal safe):
      - Primary (when updating to v6.5.0+): Launches the newly downloaded GUI-subsystem EXE itself
        with `--apply-self-update <pid> <cur_exe>`. Because CNT Pick.exe is compiled with --windowed
        (IMAGE_SUBSYSTEM_WINDOWS_GUI), Windows NEVER allocates a console/CMD window!
      - Fallback (older/custom binary): Runs hidden PowerShell `-EncodedCommand` with ONLY
        `CREATE_NO_WINDOW` (NEVER combined with DETACHED_PROCESS!) + `STARTF_USESHOWWINDOW/SW_HIDE`
        + DEVNULL streams — zero .bat files, zero CMD flash!
    All AI Memory, 4 ONNX models, presets & user settings remain 100% intact.
    """
    if not sys.platform.startswith("win"):
        return False, "Tự thay thế file .exe chỉ hỗ trợ trên Windows."
    if not getattr(sys, "frozen", False):
        return False, "Đang chạy từ mã nguồn Python (.py). Đóng gói .exe bằng build_cnt_pick.py để dùng tự thay thế .exe."
    if not os.path.isfile(new_exe_path):
        return False, "Không tìm thấy file bản mới vừa tải."

    cur_exe = os.path.abspath(sys.executable)
    new_exe = os.path.abspath(new_exe_path)
    bak_exe = cur_exe + ".bak"
    pid = os.getpid()
    ppid = os.getppid()
    clean_env = clean_pyinstaller_env()

    # Primary: Pure Win32 GUI-subsystem self-apply (passes BOTH child PID + PyInstaller bootloader PPID!)
    use_gui_self = (not target_version) or (parse_semver(target_version) >= (6, 5, 2))
    if use_gui_self:
        try:
            subprocess.Popen(
                [new_exe, "--apply-self-update", str(pid), str(ppid), cur_exe],
                env=clean_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return True, "Đang cài đặt bản mới ngầm (không hiện CMD) và khởi động lại..."
        except Exception:
            pass

    # Fallback: Hidden PowerShell EncodedCommand (CREATE_NO_WINDOW ONLY + SW_HIDE, NEVER DETACHED_PROCESS!)
    try:
        enc_cmd = _build_hidden_ps_update_b64(cur_exe, new_exe, bak_exe, pid)
        CREATE_NO_WINDOW = 0x08000000
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle", "Hidden",
                "-ExecutionPolicy", "Bypass",
                "-EncodedCommand", enc_cmd,
            ],
            env=clean_env,
            startupinfo=si,
            creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        return True, "Đang cài đặt bản mới ngầm (không hiện CMD) và khởi động lại..."
    except Exception as exc:
        return False, f"Không thể khởi chạy trình thay thế bản mới: {exc}"
