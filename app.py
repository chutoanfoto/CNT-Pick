# -*- coding: utf-8 -*-
"""
CNT Pick v3.1 — Commercial Studio RAW Viewer, 4-Model Local AI Culler & Full-Res JPG Studio
V3.1 Upgrades:
  1. Commercial Studio Typography & Precision Tabular Numerals:
     - Clean dual-font hierarchy: Segoe UI Variable Display/Text for crisp Vietnamese UI + Cascadia/Consolas
       tabular monospace numerals for all photo indices, zoom %, dimensions, sharpness scores & status counters.
     - Uniform control heights (32px top command bar, 28px filter bar), custom vector combo chevrons,
       and refined 4-level surface elevation with translucent tinted status pills.
  2. Zero-Trap Keyboard & Mouse Focus Architecture:
     - Every non-text control (QPushButton, QComboBox, QSlider, QSplitter, QSplitterHandle, QFrame, QLabel)
       uses FocusPolicy.NoFocus so clicking ANY button, dropdown, sidebar item, or panel NEVER steals
       keyboard navigation (Arrow keys, Space, Enter, 1-5, T, P, Z, M, K, C, Delete) from the photo!
     - Clicking anywhere outside the search box (txt_search) immediately blurs txt_search and restores focus
       to the photo grid or Loupe canvas.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple


def _clean_pyi_env_early() -> Dict[str, str]:
    env = os.environ.copy()
    for k in list(env.keys()):
        if k.startswith("_PYI_") or k.startswith("_MEI") or k in ("TCL_LIBRARY", "TK_LIBRARY"):
            env.pop(k, None)
    return env


def _wait_and_kill_pid_win32(pid_val: int, timeout_ms: int = 6000) -> None:
    if not sys.platform.startswith("win") or pid_val <= 0:
        return
    try:
        import ctypes
        SYNCHRONIZE = 0x00100000
        PROCESS_TERMINATE = 0x0001
        WAIT_OBJECT_0 = 0x00000000
        h_proc = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE | PROCESS_TERMINATE, False, int(pid_val))
        if h_proc:
            rc = ctypes.windll.kernel32.WaitForSingleObject(h_proc, int(timeout_ms))
            if rc != WAIT_OBJECT_0:
                ctypes.windll.kernel32.TerminateProcess(h_proc, 0)
                ctypes.windll.kernel32.WaitForSingleObject(h_proc, 2500)
            ctypes.windll.kernel32.CloseHandle(h_proc)
    except Exception:
        pass


def _close_other_processes_locking_exe_win32(target_exe: str, exclude_pids: Set[int]) -> None:
    """Pure-ctypes Win32 Toolhelp32 scan (0% CMD) to release any stale CNT Pick.exe locking target_exe."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        PROCESS_TERMINATE = 0x0001
        SYNCHRONIZE = 0x00100000
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return
        norm_target = os.path.normcase(os.path.abspath(target_exe))
        target_base = os.path.basename(norm_target)
        to_close: List[int] = []
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(pe))
            while ok:
                pid_i = int(pe.th32ProcessID)
                if pid_i > 0 and pid_i not in exclude_pids and pe.szExeFile.lower() == target_base:
                    h_q = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_i)
                    if h_q:
                        try:
                            buf = ctypes.create_unicode_buffer(1024)
                            sz = wintypes.DWORD(1024)
                            if k32.QueryFullProcessImageNameW(h_q, 0, buf, ctypes.byref(sz)):
                                if os.path.normcase(os.path.abspath(buf.value)) == norm_target:
                                    to_close.append(pid_i)
                        finally:
                            k32.CloseHandle(h_q)
                ok = k32.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(pe))
        finally:
            k32.CloseHandle(ctypes.c_void_p(snap))

        for pid_i in to_close:
            _wait_and_kill_pid_win32(pid_i, timeout_ms=1200)
    except Exception:
        pass


def _handle_early_self_update_cli() -> None:
    """
    Runs BEFORE importing Qt/OpenCV/rawpy when CNT Pick.exe.new is invoked with:
      --apply-self-update <old_pid> <old_ppid> <target_exe_path>
      (also backwards-compatible with 2-arg: --apply-self-update <old_pid> <target_exe_path>)
    Zero CMD windows, handles PyInstaller --onefile dual-process bootloader locks cleanly!
    """
    if "--apply-self-update" not in sys.argv:
        return
    try:
        idx = sys.argv.index("--apply-self-update")
        rem = sys.argv[idx + 1:]
        if len(rem) >= 3 and rem[1].isdigit():
            old_pid = int(rem[0])
            old_ppid = int(rem[1])
            target_exe = os.path.abspath(rem[2])
        else:
            old_pid = int(rem[0])
            old_ppid = 0
            target_exe = os.path.abspath(rem[1])
    except Exception:
        os._exit(1)

    cur_new_exe = os.path.abspath(sys.executable)
    bak_exe = target_exe + ".bak"
    my_pids = {os.getpid(), os.getppid()}

    # 1. Wait cleanly for BOTH old Python child PID and old PyInstaller parent bootloader PID
    if old_pid > 0 and old_pid not in my_pids:
        _wait_and_kill_pid_win32(old_pid, timeout_ms=6500)
    if old_ppid > 0 and old_ppid not in my_pids:
        _wait_and_kill_pid_win32(old_ppid, timeout_ms=4500)

    # 2. Ensure NO other stale CNT Pick.exe background instance is locking target_exe
    _close_other_processes_locking_exe_win32(target_exe, exclude_pids=my_pids)
    time.sleep(0.35)

    # 3. Atomically replace target_exe with cur_new_exe (with .bak rollback safety + MZ verification)
    replaced = False
    for attempt in range(35):
        try:
            if os.path.exists(bak_exe):
                try:
                    os.remove(bak_exe)
                except Exception:
                    pass
            if os.path.exists(target_exe):
                os.replace(target_exe, bak_exe)
            shutil.copy2(cur_new_exe, target_exe)
            if os.path.isfile(target_exe) and os.path.getsize(target_exe) >= 1_000_000:
                with open(target_exe, "rb") as vf:
                    if vf.read(2) == b"MZ":
                        replaced = True
                        break
        except Exception:
            if attempt in (6, 15):
                _close_other_processes_locking_exe_win32(target_exe, exclude_pids=my_pids)
            time.sleep(0.30)

    if not replaced:
        if (not os.path.exists(target_exe)) and os.path.exists(bak_exe):
            try:
                os.replace(bak_exe, target_exe)
            except Exception:
                pass
    else:
        try:
            if os.path.exists(bak_exe):
                os.remove(bak_exe)
        except Exception:
            pass

    # 4. Relaunch updated CNT Pick.exe cleanly & pass --cleanup-update so .new/.bak vanish cleanly
    try:
        relaunch_exe = target_exe if os.path.isfile(target_exe) else cur_new_exe
        args = [relaunch_exe]
        if replaced and os.path.normcase(cur_new_exe) != os.path.normcase(relaunch_exe):
            args.extend(["--cleanup-update", cur_new_exe])
        subprocess.Popen(
            args,
            env=_clean_pyi_env_early(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception:
        pass
    os._exit(0)

_handle_early_self_update_cli()

import cv2
import numpy as np

from PySide6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView,
    QSystemTrayIcon,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QSplitterHandle,
    QStackedWidget,
    QTabBar,
    QStatusBar,
    QStyledItemDelegate,
    QStyle,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import ai_culling as aic
import dialogs as dlgs
import explorer_quicklook as eql
import quick_develop as qdev
import raw_engine as reng
from ui_icons import ensure_qss_control_icons, make_icon


# ---------------------------------------------------------------------------
# Precision Dual-Typography Helpers (UI Sans + Tabular Monospace Numerals)
# ---------------------------------------------------------------------------

def ui_font(pt: float = 9.0, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont("Segoe UI Variable Text", int(round(pt)), weight)
    f.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Arial"])
    f.setPointSizeF(pt)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return f


def mono_font(pt: float = 8.5, weight: QFont.Weight = QFont.Weight.DemiBold) -> QFont:
    f = QFont("Cascadia Mono", int(round(pt)), weight)
    f.setFamilies(["Cascadia Mono", "JetBrains Mono", "Consolas", "Courier New"])
    f.setPointSizeF(pt)
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setFixedPitch(True)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality)
    return f


# ---------------------------------------------------------------------------
# Color Themes (6 Calibrated Studio Palettes)
# ---------------------------------------------------------------------------

THEME_PALETTES: Dict[str, Dict[str, str]] = {
    "obsidian": {
        "bg": "#08090c", "surf": "#0e1015", "card": "#14171f", "card_hov": "#191d27",
        "bar": "#0b0d11", "sub": "#0a0c10", "border": "#202532", "border_hi": "#2d3548",
        "text": "#f3f4f6", "muted": "#8b95a5", "inp": "#0a0c10",
    },
    "dark": {
        "bg": "#111318", "surf": "#161920", "card": "#1d212b", "card_hov": "#232835",
        "bar": "#13161c", "sub": "#12151b", "border": "#282f3f", "border_hi": "#374156",
        "text": "#edf2f7", "muted": "#8f99a8", "inp": "#0d1016",
    },
    "gold": {
        "bg": "#100d08", "surf": "#17130c", "card": "#211b11", "card_hov": "#292216",
        "bar": "#14100a", "sub": "#120f09", "border": "#382e1c", "border_hi": "#4d3f26",
        "text": "#fef3c7", "muted": "#a89b78", "inp": "#0d0a06",
    },
    "midnight": {
        "bg": "#090f1b", "surf": "#0f1729", "card": "#152036", "card_hov": "#1b2944",
        "bar": "#0c1322", "sub": "#0b111f", "border": "#233352", "border_hi": "#314772",
        "text": "#e2e8f0", "muted": "#8ba3c7", "inp": "#080d17",
    },
    "neutral": {
        "bg": "#1c1c1e", "surf": "#232326", "card": "#2b2b2f", "card_hov": "#333338",
        "bar": "#1f1f22", "sub": "#1d1d20", "border": "#3a3a3f", "border_hi": "#4c4c52",
        "text": "#f2f2f5", "muted": "#9c9ca3", "inp": "#161618",
    },
    "light": {
        "bg": "#eef2f6", "surf": "#f8fafc", "card": "#ffffff", "card_hov": "#f1f5f9",
        "bar": "#ffffff", "sub": "#f1f5f9", "border": "#cbd5e1", "border_hi": "#94a3b8",
        "text": "#0f172a", "muted": "#64748b", "inp": "#ffffff",
    },
}


def build_stylesheet(theme_key: str, accent: str) -> str:
    p = THEME_PALETTES.get(theme_key, THEME_PALETTES["obsidian"])
    is_light = (theme_key == "light")
    btn_bg = "#e2e8f0" if is_light else p["card"]
    btn_hov = "#cbd5e1" if is_light else p["card_hov"]
    acc_hov = QColor(accent).lighter(116).name()
    acc_dark = QColor(accent).darker(118).name()
    assets = ensure_qss_control_icons(reng.get_app_data_dir(), is_light=is_light)
    chk_url = assets["check"]
    chev_url = assets["chevron"]
    chk_off_bg = "#ffffff" if is_light else "#0d1118"
    chk_off_bd = "#94a3b8" if is_light else "#3b475e"
    return f"""
    QMainWindow, QDialog, QWidget {{
        background-color: {p['bg']};
        color: {p['text']};
        font-family: "Segoe UI Variable Text", "Segoe UI", Arial, sans-serif;
        font-size: 12px;
    }}
    QFrame#TopToolbar {{
        background-color: {p['bar']};
        border-bottom: 1px solid {p['border']};
    }}
    QFrame#TabBarStrip {{
        background-color: {p['bar']};
        border-bottom: 1px solid {p['border']};
    }}
    QTabBar#FolderTabBar {{
        background: transparent;
        border: none;
    }}
    QTabBar#FolderTabBar::tab {{
        background-color: {p['surf']};
        color: {p['muted']};
        border: 1px solid {p['border']};
        border-bottom: none;
        border-top-left-radius: 7px;
        border-top-right-radius: 7px;
        padding: 4px 6px 4px 10px;
        margin-right: 3px;
        min-width: 96px;
        max-width: 196px;
        height: 22px;
        font-size: 11.2px;
        font-weight: 600;
    }}
    QTabBar#FolderTabBar::tab:hover {{
        background-color: {p['card']};
        color: {p['text']};
    }}
    QTabBar#FolderTabBar::tab:selected {{
        background-color: {p['sub']};
        color: {p['text']};
        border-color: {p['border_hi']};
        border-top: 2px solid {accent};
        font-weight: 700;
    }}
    QPushButton[tabCloseBtn="true"] {{
        background: transparent;
        border: none;
        border-radius: 4px;
        padding: 0px;
        min-height: 0px;
        margin-left: 3px;
    }}
    QPushButton[tabCloseBtn="true"]:hover {{
        background-color: rgba(239, 68, 68, 0.28);
    }}
    QFrame#AddressBar {{
        background-color: {p['surf']};
        border-bottom: 1px solid {p['border']};
    }}
    QFrame#ToolbarSep {{
        background-color: {p['border']};
        max-width: 1px;
        min-width: 1px;
        margin-top: 4px;
        margin-bottom: 4px;
    }}
    QPushButton[starChip="true"] {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 5px;
        padding: 1px 6px;
        min-height: 16px;
        min-width: 18px;
        color: {p['muted']};
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 10.6px;
        font-weight: 700;
    }}
    QPushButton[starChip="true"]:hover {{
        background-color: {p['card']};
        color: {p['text']};
    }}
    QPushButton[starChip="true"]:checked {{
        background-color: rgba(250, 204, 21, 0.22);
        border: 1px solid #facc15;
        color: #facc15;
    }}
    QFrame#FilterBar {{
        background-color: {p['sub']};
        border-bottom: 1px solid {p['border']};
    }}
    QFrame#LeftSidebar {{
        background-color: {p['surf']};
        border-right: 1px solid {p['border']};
    }}
    QFrame#RightDrawer {{
        background-color: {p['surf']};
        border-left: 1px solid {p['border']};
    }}
    QFrame#SettingsNav {{
        background-color: {p['bar']};
        border-right: 1px solid {p['border']};
    }}
    QFrame#PanelCard {{
        background-color: {p['card']};
        border: 1px solid {p['border']};
        border-radius: 10px;
    }}
    QFrame#SideGroupCard {{
        background-color: {'#f1f5f9' if is_light else '#11151e'};
        border: 1px solid {p['border']};
        border-radius: 9px;
    }}
    QLabel#SectionTitle {{
        color: {p['muted']};
        font-family: "Segoe UI Variable Display", "Segoe UI", Arial, sans-serif;
        font-weight: 800;
        font-size: 9.8px;
        letter-spacing: 0.85px;
        background: transparent;
    }}
    QCheckBox {{
        spacing: 8px;
        color: {p['text']};
        font-size: 11.4px;
        font-weight: 500;
        padding: 3px 5px;
        border-radius: 6px;
        background: transparent;
    }}
    QCheckBox:hover {{
        background-color: {'rgba(15,23,42,0.06)' if is_light else 'rgba(148,163,184,0.10)'};
    }}
    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 1.5px solid {chk_off_bd};
        background-color: {chk_off_bg};
    }}
    QCheckBox::indicator:hover {{
        border-color: {accent};
    }}
    QCheckBox::indicator:checked {{
        border: 1.5px solid {accent};
        background-color: {accent};
        image: url("{chk_url}");
    }}
    QPushButton {{
        background-color: {btn_bg};
        color: {p['text']};
        border: 1px solid {p['border']};
        border-radius: 8px;
        padding: 4px 10px;
        min-height: 20px;
        font-size: 11.4px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: {btn_hov};
        border-color: {p['border_hi']};
    }}
    QPushButton:pressed {{
        background-color: {p['inp']};
    }}
    QPushButton:checked {{
        background-color: {accent};
        color: #ffffff;
        border-color: {acc_hov};
    }}
    QPushButton:disabled {{
        opacity: 0.45;
        color: {p['muted']};
    }}
    QPushButton#AccentBtn {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {acc_hov}, stop:1 {accent});
        color: #ffffff;
        border: 1px solid {acc_hov};
        border-radius: 8px;
        padding: 4px 11px;
        font-weight: 700;
    }}
    QPushButton#AccentBtn:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {acc_hov}, stop:1 {acc_dark});
    }}
    QPushButton#GoldBtn {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #facc15, stop:1 #eab308);
        color: #090c10;
        border: 1px solid #fde047;
        border-radius: 8px;
        padding: 4px 12px;
        font-weight: 800;
    }}
    QPushButton#GoldBtn:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #fde047, stop:1 #facc15);
    }}
    QPushButton#AnalyzeBtn {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #7c3aed, stop:1 #2563eb);
        color: #ffffff;
        border: 1px solid #8b5cf6;
        border-radius: 8px;
        padding: 4px 11px;
        font-weight: 700;
    }}
    QPushButton#AnalyzeBtn:hover {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #8b5cf6, stop:1 #3b82f6);
    }}
    QPushButton#LrBtn {{
        background-color: rgba(49, 168, 255, 0.14);
        color: #7dd3fc;
        border: 1px solid rgba(49, 168, 255, 0.45);
        border-radius: 8px;
        padding: 4px 10px;
        font-weight: 700;
    }}
    QPushButton#LrBtn:hover {{
        background-color: rgba(49, 168, 255, 0.25);
        border-color: #38bdf8;
        color: #ffffff;
    }}
    QPushButton#DangerBtn {{
        background-color: #991b1b;
        color: #ffffff;
        border: 1px solid #ef4444;
        border-radius: 8px;
        font-weight: 700;
    }}
    QPushButton[iconOnly="true"] {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 7px;
        padding: 0px;
    }}
    QPushButton[iconOnly="true"]:hover {{
        background-color: {btn_hov};
        border-color: {p['border']};
    }}
    QPushButton[iconOnly="true"]:checked {{
        background-color: {accent};
        border-color: {accent};
    }}
    QPushButton[segPill="true"] {{
        background-color: transparent;
        border: none;
        border-radius: 6px;
        padding: 3px 9px;
        min-height: 18px;
        color: {p['muted']};
        font-size: 11px;
        font-weight: 700;
    }}
    QPushButton[segPill="true"]:hover {{
        color: {p['text']};
    }}
    QPushButton[segPill="true"]:checked {{
        background-color: {accent};
        color: #ffffff;
    }}
    QPushButton[navTab="true"] {{
        background-color: transparent;
        border: none;
        border-left: 3px solid transparent;
        border-radius: 8px;
        text-align: left;
        padding: 8px 10px;
        font-weight: 600;
        color: {p['muted']};
    }}
    QPushButton[navTab="true"]:hover {{
        background-color: {p['card']};
        color: {p['text']};
    }}
    QPushButton[navTab="true"]:checked {{
        background-color: {p['card']};
        border-left: 3px solid {accent};
        color: {p['text']};
        font-weight: 700;
    }}
    QPushButton[sideItem="true"] {{
        background-color: transparent;
        border: none;
        border-radius: 7px;
        text-align: left;
        padding: 5px 8px;
        min-height: 18px;
        color: {p['text']};
        font-size: 11.4px;
        font-weight: 500;
    }}
    QPushButton[sideItem="true"]:hover {{
        background-color: {p['card']};
    }}
    QLineEdit, QComboBox, QSpinBox, QTextEdit {{
        background-color: {p['inp']};
        color: {p['text']};
        border: 1px solid {p['border']};
        border-radius: 7px;
        padding: 4px 8px;
        min-height: 19px;
        font-size: 11.4px;
        font-weight: 500;
    }}
    QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{
        border-color: {p['border_hi']};
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTextEdit:focus {{
        border-color: {accent};
    }}
    QComboBox {{
        padding-right: 24px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        image: url("{chev_url}");
        width: 12px;
        height: 12px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {p['card']};
        color: {p['text']};
        border: 1px solid {accent};
        border-radius: 7px;
        selection-background-color: {accent};
        selection-color: #ffffff;
        outline: none;
        padding: 4px;
    }}
    QSlider::groove:horizontal {{
        height: 4px;
        background: {p['border']};
        border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        background: {accent};
        border: 2px solid {p['bg']};
        width: 13px;
        height: 13px;
        margin: -5px 0;
        border-radius: 7px;
    }}
    QSlider::sub-page:horizontal {{
        background: {accent};
        border-radius: 2px;
    }}
    QListWidget {{
        background-color: {p['bg']};
        border: none;
        outline: none;
    }}
    QTableWidget {{
        background-color: {p['inp']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        gridline-color: {p['border']};
    }}
    QHeaderView::section {{
        background-color: {p['card']};
        color: {p['muted']};
        border: none;
        border-bottom: 1px solid {p['border']};
        padding: 5px 6px;
        font-weight: 700;
        font-size: 11px;
    }}
    QMenu {{
        background-color: {p['card']};
        border: 1px solid {accent};
        border-radius: 9px;
        padding: 5px;
    }}
    QMenu::item {{
        padding: 6px 14px;
        border-radius: 6px;
    }}
    QMenu::item:selected {{
        background-color: {accent};
        color: #ffffff;
    }}
    QProgressBar {{
        background-color: {p['inp']};
        border: 1px solid {p['border']};
        border-radius: 5px;
        text-align: center;
        height: 17px;
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 10px;
        font-weight: 700;
    }}
    QProgressBar::chunk {{
        background-color: {accent};
        border-radius: 4px;
    }}
    QStatusBar {{
        background-color: {p['bar']};
        border-top: 1px solid {p['border']};
        color: {p['muted']};
        font-size: 11px;
    }}
    QSplitter::handle {{
        background-color: {p['border']};
    }}
    QSplitter::handle:hover {{
        background-color: {accent};
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 7px;
    }}
    QScrollBar::handle:vertical {{
        background: {p['border']};
        min-height: 28px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {p['border_hi']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    """


@dataclass
class FolderTabState:
    folder: str = ""
    items: List[reng.PhotoItem] = field(default_factory=list)
    ai_metrics_cache: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    current_stem: str = ""
    scroll_y: int = 0
    back_history: List[str] = field(default_factory=list)
    forward_history: List[str] = field(default_factory=list)


class StudioSplitterHandle(QSplitterHandle):
    """Splitter handle that resets sidebar width to default when double-clicked."""
    def mouseDoubleClickEvent(self, event):
        sp = self.splitter()
        if isinstance(sp, StudioSplitter):
            for idx in range(sp.count()):
                if sp.handle(idx) is self:
                    sp.handleDoubleClicked.emit(idx)
                    break
        super().mouseDoubleClickEvent(event)


class StudioSplitter(QSplitter):
    handleDoubleClicked = Signal(int)

    def createHandle(self):
        return StudioSplitterHandle(self.orientation(), self)


class SidebarFitScrollArea(QScrollArea):
    """ScrollArea that locks child widget width to exact viewport width — 0px horizontal clipping ever!"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")

    def _sync_width(self):
        w = self.widget()
        if w is not None:
            vw = self.viewport().width()
            if vw > 20:
                w.setFixedWidth(vw)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_width()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_width()


class RecentFolderRow(QWidget):
    """Crisp 2-line elided recent-folder item (never overlaps or clips text!)."""
    clicked = Signal(str)
    clicked_new_tab = Signal(str)

    def __init__(self, name: str, parent_dir: str, full_path: str, parent=None):
        super().__init__(parent)
        self.name = name
        self.parent_dir = parent_dir
        self.full_path = full_path
        self._hovered = False
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(f"{full_path}\n(Nhấp giữa hoặc Ctrl+Click để mở ở tab mới)")

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.clicked_new_tab.emit(self.full_path)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.clicked_new_tab.emit(self.full_path)
            else:
                self.clicked.emit(self.full_path)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if self._hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(148, 163, 184, 26)))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 1.0, -0.5, -1.0), 7.0, 7.0)

        ic_pm = make_icon("folder_filled", "#eab308", 15).pixmap(15, 15)
        p.drawPixmap(8, 7, ic_pm)

        tx = 29
        avail_w = max(24, self.width() - tx - 8)
        p.setFont(ui_font(8.6, QFont.Weight.DemiBold))
        p.setPen(QColor("#e2e8f0"))
        line1 = p.fontMetrics().elidedText(self.name, Qt.TextElideMode.ElideRight, avail_w)
        p.drawText(QRectF(tx, 3.0, avail_w, 17.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, line1)

        p.setFont(mono_font(7.2, QFont.Weight.Normal))
        p.setPen(QColor("#64748b"))
        line2 = p.fontMetrics().elidedText(self.parent_dir, Qt.TextElideMode.ElideMiddle, avail_w)
        p.drawText(QRectF(tx, 20.0, avail_w, 15.0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, line2)


class DriveNavRow(QWidget):
    """Crisp single-line elided drive/SD card item for Left Sidebar."""
    clicked = Signal(str)
    clicked_new_tab = Signal(str)

    def __init__(self, label: str, root_path: str, is_removable: bool = False, parent=None):
        super().__init__(parent)
        self.label = label
        self.root_path = root_path
        self.is_removable = is_removable
        self._hovered = False
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(f"{root_path} — {label}\n(Nhấp giữa hoặc Ctrl+Click để mở ở tab mới)")

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.clicked_new_tab.emit(self.root_path)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.clicked_new_tab.emit(self.root_path)
            else:
                self.clicked.emit(self.root_path)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if self._hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(148, 163, 184, 26)))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 1.0, -0.5, -1.0), 6.0, 6.0)

        ic_pm = make_icon("sdcard" if self.is_removable else "drive", "#38bdf8" if self.is_removable else "#94a3b8", 14).pixmap(14, 14)
        p.drawPixmap(8, int((self.height() - 14) * 0.5), ic_pm)

        tx = 28
        avail_w = max(24, self.width() - tx - 8)
        p.setFont(ui_font(8.6, QFont.Weight.Medium))
        p.setPen(QColor("#cbd5e1"))
        txt = p.fontMetrics().elidedText(self.label, Qt.TextElideMode.ElideRight, avail_w)
        p.drawText(QRectF(tx, 0.0, avail_w, float(self.height())), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, txt)


class AddressLineEdit(QLineEdit):
    """Explorer/Chrome-grade Address Bar: Enter = current tab, Ctrl+Enter = new tab, Esc = revert."""
    navigate_requested = Signal(str, bool)
    escape_requested = Signal()

    def keyPressEvent(self, event):
        k = event.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            new_tab = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            self.navigate_requested.emit(self.text(), new_tab)
            event.accept()
            return
        if k == Qt.Key.Key_Escape:
            self.escape_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class FolderTabBar(QTabBar):
    """Chrome-style folder tab bar: supports drag-reorder & middle-click to close tab."""
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            idx = self.tabAt(event.position().toPoint())
            if idx >= 0:
                self.tabCloseRequested.emit(idx)
                event.accept()
                return
        super().mouseReleaseEvent(event)


class FolderTreeRow(QWidget):
    """TMV-style folder tree row with crisp anti-aliased L-connector elbows & count pill badge!"""
    clicked = Signal(str)
    clicked_new_tab = Signal(str)

    def __init__(self, depth: int, name: str, full_path: str, is_leaf: bool = False, count: int = 0, accent: str = "#3b82f6", parent=None):
        super().__init__(parent)
        self.depth = max(0, int(depth))
        self.name = name
        self.full_path = full_path
        self.is_leaf = is_leaf
        self.count = count
        self.accent = accent
        self._hovered = False
        self.setFixedHeight(28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(full_path)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.clicked_new_tab.emit(self.full_path)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.clicked_new_tab.emit(self.full_path)
            else:
                self.clicked.emit(self.full_path)
        super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        r = QRectF(self.rect()).adjusted(0.5, 1.0, -0.5, -1.0)
        acc = QColor(self.accent)
        if self.is_leaf:
            bg = QColor(acc.red(), acc.green(), acc.blue(), 48 if not self._hovered else 66)
            bd = QColor(acc.red(), acc.green(), acc.blue(), 115)
            p.setBrush(QBrush(bg))
            p.setPen(QPen(bd, 1.0))
            p.drawRoundedRect(r, 7.0, 7.0)
        elif self._hovered:
            p.setBrush(QBrush(QColor(148, 163, 184, 24)))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(r, 7.0, 7.0)

        step = 10.5
        base_x = 7.0 + self.depth * step
        cy = self.height() * 0.5

        # Crisp TMV L-shaped rounded connector elbow from parent column!
        if self.depth > 0:
            vx = 7.0 + (self.depth - 1) * step + 5.0
            elbow = QPainterPath()
            elbow.moveTo(vx, 0.0)
            elbow.lineTo(vx, cy - 4.0)
            elbow.quadTo(vx, cy, vx + 4.0, cy)
            elbow.lineTo(base_x - 3.0, cy)
            p.setPen(QPen(QColor("#384358"), 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(elbow)

        # Folder Icon (vivid blue for active folder, warm gold for ancestors)
        ic_col = self.accent if self.is_leaf else "#d4a72c"
        ic_pm = make_icon("folder_filled", ic_col, 15).pixmap(15, 15)
        p.drawPixmap(int(base_x), int((self.height() - 15) * 0.5), ic_pm)

        text_x = base_x + 20.0
        right_lim = self.width() - 8.0

        # Active folder count pill badge on the right (like TMV [422])
        if self.is_leaf:
            cnt_txt = str(self.count)
            p.setFont(mono_font(7.6, QFont.Weight.Bold))
            cw = max(28.0, p.fontMetrics().horizontalAdvance(cnt_txt) + 12.0)
            ch = 17.0
            cr = QRectF(self.width() - cw - 6.0, (self.height() - ch) * 0.5, cw, ch)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(acc.red(), acc.green(), acc.blue(), 68)))
            p.drawRoundedRect(cr, ch * 0.5, ch * 0.5)
            p.setPen(QColor("#cbd5e1"))
            p.drawText(cr, Qt.AlignmentFlag.AlignCenter, cnt_txt)
            right_lim = cr.left() - 6.0

        # Elided folder name (never overflows!)
        p.setFont(ui_font(8.8, QFont.Weight.Bold if self.is_leaf else QFont.Weight.Medium))
        p.setPen(QColor("#f8fafc" if self.is_leaf else "#cbd5e1"))
        avail_w = max(24, int(right_lim - text_x))
        elided = p.fontMetrics().elidedText(self.name, Qt.TextElideMode.ElideRight, avail_w)
        p.drawText(QRectF(text_x, 0.0, avail_w, float(self.height())), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)


def cover_source_rect(src_w: float, src_h: float, dst_w: float, dst_h: float, v_bias: float = 0.28) -> QRectF:
    if src_w <= 0 or src_h <= 0 or dst_w <= 0 or dst_h <= 0:
        return QRectF(0, 0, src_w, src_h)
    src_ar = src_w / src_h
    dst_ar = dst_w / dst_h
    if src_ar > dst_ar:
        cw = src_h * dst_ar
        return QRectF((src_w - cw) * 0.5, 0.0, cw, src_h)
    ch = src_w / dst_ar
    return QRectF(0.0, (src_h - ch) * v_bias, src_w, ch)


def rgb_to_qpixmap(rgb: np.ndarray) -> QPixmap:
    if rgb is None or rgb.size == 0:
        return QPixmap()
    c = np.ascontiguousarray(rgb)
    h, w, ch = c.shape
    return QPixmap.fromImage(QImage(c.data, w, h, ch * w, QImage.Format.Format_RGB888).copy())


# ---------------------------------------------------------------------------
# Background Workers (Thumbnails + EXIF + 3-Tier Sharp RAW with 16-bit Color Match)
# ---------------------------------------------------------------------------

class ThumbAndExifWorker(QThread):
    thumb_ready = Signal(str, QImage)
    exif_progress = Signal(int, int)

    def __init__(self, items: List[reng.PhotoItem], max_edge: int = 360, max_workers: int = 6):
        super().__init__()
        self.items = list(items)
        self.max_edge = max_edge
        self.max_workers = max(2, min(8, max_workers))
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def _one(self, idx: int) -> Tuple[int, str, Optional[QImage], float, str]:
        if self._cancel.is_set():
            return idx, "", None, 0.0, ""
        it = self.items[idx]
        rgb = reng.extract_fast_thumbnail_rgb(it, max_edge=self.max_edge)
        qimg = None
        if rgb is not None and not self._cancel.is_set():
            c = np.ascontiguousarray(rgb)
            h, w, ch = c.shape
            qimg = QImage(c.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
        ts, dt_s, _ = reng.read_exif_basic(it.jpg_path or it.primary_path)
        return idx, it.primary_path, qimg, ts, dt_s

    def run(self):
        total = len(self.items)
        done = 0
        ex = ThreadPoolExecutor(max_workers=self.max_workers)
        in_flight = set()
        it = iter(range(total))
        exhausted = False
        window = self.max_workers * 3
        try:
            while not self._cancel.is_set():
                while not exhausted and len(in_flight) < window:
                    if self._cancel.is_set():
                        break
                    try:
                        idx = next(it)
                    except StopIteration:
                        exhausted = True
                        break
                    in_flight.add(ex.submit(self._one, idx))
                if self._cancel.is_set() or not in_flight:
                    break
                done_futs, in_flight = wait(in_flight, timeout=0.05, return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    if self._cancel.is_set():
                        break
                    try:
                        idx, path, qi, ts, dt_s = fut.result()
                        if ts > 0:
                            self.items[idx].capture_ts = ts
                            self.items[idx].capture_str = dt_s
                        if qi is not None:
                            self.thumb_ready.emit(path, qi)
                        done += 1
                        if done % 10 == 0 or done == total:
                            self.exif_progress.emit(done, total)
                    except Exception:
                        done += 1
        finally:
            ex.shutdown(wait=False, cancel_futures=True)


class RawDecodeManager(QThread):
    image_ready = Signal(str, str, str, QImage, str, int, int, float)
    decode_failed = Signal(str, str, str)

    def __init__(self, max_cache: int = 44):
        super().__init__()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._stop = False
        self._queue: List[Tuple[int, str, reng.PhotoItem, str, str, float, float, bool]] = []
        self._in_prog: set = set()
        self._cache: OrderedDict[Tuple[str, str, str], Tuple[QImage, str, int, int]] = OrderedDict()
        self._max_cache = max_cache
        self._pool = ThreadPoolExecutor(max_workers=3)

    def clear_cache(self):
        with self._lock:
            self._cache.clear()
            self._queue.clear()

    def get_cached(self, path: str, tier: str, color_mode: str) -> Optional[Tuple[QImage, str, int, int]]:
        with self._lock:
            v = self._cache.get((path, tier, color_mode))
            if v is not None:
                self._cache.move_to_end((path, tier, color_mode))
            return v

    def request(self, item: reng.PhotoItem, tier: str, color_mode: str = "camera_match", priority: int = 0, sharpen: float = 0.34, contrast: float = 0.08, prefer_jpg: bool = False):
        key = (item.primary_path, tier, color_mode)
        with self._cv:
            if key in self._cache or key in self._in_prog:
                return
            self._queue = [q for q in self._queue if (q[1], q[3], q[4]) != key]
            self._queue.append((priority, item.primary_path, item, tier, color_mode, sharpen, contrast, prefer_jpg))
            self._queue.sort(key=lambda x: x[0])
            if len(self._queue) > 16:
                self._queue = self._queue[:16]
            self._cv.notify_all()

    def stop_manager(self):
        with self._cv:
            self._stop = True
            self._queue.clear()
            self._cv.notify_all()
        self._pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _fast_qt_decode_std(path: str, tier: str) -> Optional[Tuple[QImage, str, int, int]]:
        """Ultra-fast native C++ libjpeg-turbo / Qt QImageReader decoder (~30-60ms vs ~330ms Pillow)."""
        try:
            reader = QImageReader(path)
            reader.setAutoTransform(True)
            max_d = 1600 if tier == "embedded" else (2560 if tier == "half_raw" else None)
            orig_sz = reader.size()
            if max_d is not None and orig_sz.isValid():
                ow, oh = orig_sz.width(), orig_sz.height()
                if max(ow, oh) > max_d:
                    sc = max_d / float(max(ow, oh))
                    reader.setScaledSize(QSize(max(1, int(round(ow * sc))), max(1, int(round(oh * sc)))))
            qi = reader.read()
            if qi.isNull():
                return None
            w, h = qi.width(), qi.height()
            ext_lbl = os.path.splitext(path)[1].upper().lstrip(".") or "IMG"
            lbl = f"{ext_lbl} Gốc ({w}×{h})" if max_d is None else f"{ext_lbl} Nhanh ({w}×{h})"
            return qi, lbl, w, h
        except Exception:
            return None

    def _decode(self, item: reng.PhotoItem, tier: str, color_mode: str, sharpen: float, contrast: float, prefer_jpg: bool):
        key = (item.primary_path, tier, color_mode)
        t0 = time.perf_counter()
        try:
            qi = None
            lbl = ""
            w, h = 0, 0
            use_std = (not item.is_raw) or (prefer_jpg and bool(item.jpg_path) and os.path.isfile(item.jpg_path))
            if use_std:
                std_src = item.jpg_path if (item.jpg_path and os.path.isfile(item.jpg_path)) else item.primary_path
                fast_res = self._fast_qt_decode_std(std_src, tier)
                if fast_res is not None:
                    qi, lbl, w, h = fast_res
            if qi is None:
                rgb, lbl, (w, h) = reng.decode_photo_rgb(
                    item, tier=tier, sharpen_amount=sharpen, contrast_boost=contrast,
                    prefer_paired_jpg=prefer_jpg, color_mode=color_mode,
                )
                c = np.ascontiguousarray(rgb)
                qi = QImage(c.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
            ms = (time.perf_counter() - t0) * 1000.0
            with self._lock:
                self._cache[key] = (qi, lbl, w, h)
                self._cache.move_to_end(key)
                while len(self._cache) > self._max_cache:
                    self._cache.popitem(last=False)
            self.image_ready.emit(item.primary_path, tier, color_mode, qi, lbl, w, h, ms)
        except Exception:
            self.decode_failed.emit(item.primary_path, tier, color_mode)
        finally:
            with self._cv:
                self._in_prog.discard(key)
                self._cv.notify_all()

    def run(self):
        while True:
            with self._cv:
                while not self._stop and (not self._queue or len(self._in_prog) >= 3):
                    self._cv.wait(timeout=0.15)
                if self._stop:
                    break
                if not self._queue:
                    continue
                _, path, item, tier, cm, sh, ct, pj = self._queue.pop(0)
                key = (path, tier, cm)
                if key in self._cache or key in self._in_prog:
                    continue
                self._in_prog.add(key)
            self._pool.submit(self._decode, item, tier, cm, sh, ct, pj)


# ---------------------------------------------------------------------------
# Pro Studio Contact Sheet Card Delegate (Calibrated Fonts, Tabular Numbers & Pills)
# ---------------------------------------------------------------------------

ROLE_ITEM_IDX = Qt.ItemDataRole.UserRole + 1


class StudioPhotoCardDelegate(QStyledItemDelegate):
    def __init__(self, main_win: "MainWindow", parent=None):
        super().__init__(parent)
        self.main_win = main_win

    def sizeHint(self, option, index) -> QSize:
        sz = int(self.main_win.settings.get("thumb_size", 200))
        return QSize(sz, int(sz * 0.85) + 50)

    def checkbox_rect_in(self, card_rect: QRect) -> QRect:
        return QRect(card_rect.left() + 9, card_rect.top() + 9, 20, 20)

    def stars_rect_in(self, card_rect: QRect) -> QRect:
        return QRect(card_rect.left() + 7, card_rect.bottom() - 22, 78, 18)

    def ai_badge_rect_in(self, card_rect: QRect) -> QRect:
        img_bottom = card_rect.top() + 3 + (card_rect.height() - 50)
        return QRect(card_rect.left() + 9, img_bottom - 23, 62, 20)

    def paint(self, p: QPainter, option, index):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        idx = index.data(ROLE_ITEM_IDX)
        if not isinstance(idx, int) or idx < 0 or idx >= len(self.main_win.items):
            p.restore()
            return
        it = self.main_win.items[idx]
        accent_hex = self.main_win.settings.get("accent", "#3b82f6")
        theme = THEME_PALETTES.get(self.main_win.settings.get("theme", "obsidian"), THEME_PALETTES["obsidian"])

        rect = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        card_path = QPainterPath()
        card_path.addRoundedRect(QRectF(rect), 9.0, 9.0)
        p.fillPath(card_path, QColor(theme["card_hov"] if hovered and not selected else theme["card"]))

        # Subtle color label bar along bottom edge
        if it.color_label in reng.COLOR_LABELS:
            bar_c = QColor(reng.COLOR_LABELS[it.color_label][2])
            p.save()
            p.setClipPath(card_path)
            p.fillRect(QRect(rect.left(), rect.bottom() - 3, rect.width(), 4), bar_c)
            p.restore()

        img_rect = QRect(rect.left() + 3, rect.top() + 3, rect.width() - 6, rect.height() - 50)
        img_clip = QPainterPath()
        img_clip.addRoundedRect(QRectF(img_rect), 6.5, 6.5)
        p.save()
        p.setClipPath(img_clip)
        p.fillRect(img_rect, QColor("#0a0c10"))

        pm = self.main_win.get_thumb(it.primary_path)
        if pm is not None and not pm.isNull():
            src = cover_source_rect(pm.width(), pm.height(), img_rect.width(), img_rect.height(), v_bias=0.28)
            p.drawPixmap(QRectF(img_rect), pm, src)
        else:
            p.setPen(QColor("#475569"))
            p.setFont(mono_font(8.0, QFont.Weight.Normal))
            p.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "···")

        # Refined AI status badges at bottom-left of image (always shows ✓ GIỮ or ✕ LOẠI after AI scan!)
        by = img_rect.bottom() - 21
        bx = img_rect.left() + 6
        if it.ai_analyzed:
            if it.is_ai_reject:
                bx += self._pill(p, bx, by, "✕ LOẠI", QColor(220, 38, 38, 242), QColor("#ffffff")) + 4
            else:
                bx += self._pill(p, bx, by, "✓ GIỮ", QColor(22, 163, 74, 240), QColor("#ffffff")) + 4

        if it.is_best_in_group and not it.is_ai_reject:
            bx += self._pill(p, bx, by, "★ ĐẸP NHẤT", QColor(16, 185, 129, 235), QColor("#041f15")) + 4
        elif it.is_blurry and it.is_ai_reject:
            bx += self._pill(p, bx, by, "MỜ", QColor(185, 28, 28, 232), QColor("#ffffff")) + 4
        elif it.is_blink and it.is_ai_reject:
            bx += self._pill(p, bx, by, "NHẮM MẮT", QColor(217, 119, 6, 235), QColor("#ffffff")) + 4
        elif it.exposure_issue and it.is_ai_reject:
            bx += self._pill(p, bx, by, "TỐI" if it.exposure_issue == "dark" else "CHÁY", QColor(124, 58, 237, 235), QColor("#ffffff")) + 4
        elif it.is_dup_discard and it.is_ai_reject:
            bx += self._pill(p, bx, by, f"TRÙNG #{it.dup_group_id+1}", QColor(37, 99, 235, 225), QColor("#ffffff")) + 4
        p.restore()

        # Top-Left Tag Checkbox
        cb_r = self.checkbox_rect_in(rect)
        if it.tagged:
            p.setPen(QPen(QColor(accent_hex), 1.5))
            p.setBrush(QBrush(QColor(accent_hex)))
            p.drawRoundedRect(QRectF(cb_r), 4.5, 4.5)
            p.setPen(QPen(QColor("#ffffff"), 2.0))
            p.setFont(ui_font(9.0, QFont.Weight.Bold))
            p.drawText(QRectF(cb_r), Qt.AlignmentFlag.AlignCenter, "✓")
        else:
            p.setPen(QPen(QColor(226, 232, 240, 180), 1.35))
            p.setBrush(QBrush(QColor(10, 12, 18, 155)))
            p.drawRoundedRect(QRectF(cb_r), 4.5, 4.5)

        if it.color_label in reng.COLOR_LABELS:
            col_c = QColor(reng.COLOR_LABELS[it.color_label][2])
            p.setPen(QPen(QColor("#ffffff"), 1.3))
            p.setBrush(QBrush(col_c))
            p.drawEllipse(QRectF(rect.right() - 21, rect.top() + 10, 11, 11))

        if it.has_develop_edits:
            ex_x = rect.right() - (42 if it.color_label in reng.COLOR_LABELS else 26)
            ed_r = QRectF(ex_x, rect.top() + 8, 17, 15)
            p.setPen(QPen(QColor(250, 204, 21, 160), 1.0))
            p.setBrush(QBrush(QColor(12, 16, 24, 200)))
            p.drawRoundedRect(ed_r, 3.5, 3.5)
            p.setPen(QColor("#fde047"))
            p.setFont(ui_font(8.0, QFont.Weight.Bold))
            p.drawText(ed_r, Qt.AlignmentFlag.AlignCenter, "±")

        # Footer Row 1: Tabular Filename + Translucent Glass Format Pill
        fy1 = rect.bottom() - 42
        badge = it.badge_type
        p.setFont(mono_font(6.8, QFont.Weight.Bold))
        bw = p.fontMetrics().horizontalAdvance(badge) + 10
        br = QRectF(rect.right() - bw - 7, fy1 + 1, bw, 15)
        if it.is_raw:
            p.setPen(QPen(QColor(245, 158, 11, 110), 1.0))
            p.setBrush(QBrush(QColor(245, 158, 11, 36)))
            p.drawRoundedRect(br, 4.0, 4.0)
            p.setPen(QColor("#fbbf24"))
        else:
            p.setPen(QPen(QColor(56, 189, 248, 110), 1.0))
            p.setBrush(QBrush(QColor(56, 189, 248, 34)))
            p.drawRoundedRect(br, 4.0, 4.0)
            p.setPen(QColor("#38bdf8"))
        p.drawText(br, Qt.AlignmentFlag.AlignCenter, badge)

        p.setFont(mono_font(8.0, QFont.Weight.DemiBold))
        p.setPen(QColor(theme["text"]))
        avail_w = rect.width() - int(bw) - 20
        nm = p.fontMetrics().elidedText(it.display_name, Qt.TextElideMode.ElideMiddle, max(40, avail_w))
        p.drawText(QRectF(rect.left() + 8, fy1, avail_w, 16), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, nm)

        # Footer Row 2: 5 Stars + Tabular Sharpness Score
        fy2 = rect.bottom() - 22
        p.setFont(ui_font(9.2, QFont.Weight.Bold))
        sx = rect.left() + 8
        for s_i in range(1, 6):
            p.setPen(QColor("#facc15") if s_i <= it.rating else QColor("#475569"))
            p.drawText(QRectF(sx, fy2, 13, 16), Qt.AlignmentFlag.AlignCenter, "★" if s_i <= it.rating else "☆")
            sx += 13

        if it.ai_analyzed:
            p.setFont(mono_font(7.4, QFont.Weight.DemiBold))
            p.setPen(QColor(theme["muted"]))
            p.drawText(QRectF(rect.right() - 62, fy2, 55, 16), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"Nét {it.sharpness_score:.0f}")

        if selected:
            p.setPen(QPen(QColor(accent_hex), 2.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), 9.0, 9.0)
        elif hovered:
            p.setPen(QPen(QColor(theme["border_hi"]), 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 9.0, 9.0)
        elif it.ai_analyzed:
            b_col = QColor("#dc2626") if it.is_ai_reject else QColor("#16a34a")
            p.setPen(QPen(b_col, 1.45))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(rect), 9.0, 9.0)
        else:
            p.setPen(QPen(QColor(theme["border"]), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(rect), 9.0, 9.0)

        p.restore()

    def _pill(self, p: QPainter, x: float, y: float, txt: str, bg: QColor, fg: QColor) -> float:
        p.setFont(ui_font(7.0, QFont.Weight.Bold))
        w = p.fontMetrics().horizontalAdvance(txt) + 11
        r = QRectF(x, y, w, 17)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(r, 4.5, 4.5)
        p.setPen(fg)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
        return w


# ---------------------------------------------------------------------------
# Ultra-Sharp Loupe Canvas (Precision Telemetry HUD + 1:1 Zoom + Focus Peaking)
# ---------------------------------------------------------------------------

class LoupeCanvas(QWidget):
    need_full_res = Signal()
    request_step = Signal(int)
    sync_transform = Signal(float, float, float)
    cropBoxChanged = Signal(bool)  # True when committed (mouse release), False while dragging

    def __init__(self, main_win: "MainWindow", sync_peer: bool = False, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.sync_peer = sync_peer
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._qimg = QImage()          # Original decoded RGB QImage (unedited source)
        self._raw_rgb: Optional[np.ndarray] = None  # Cached RGB uint8 numpy array for fast Tone/Crop preview
        self._pm = QPixmap()           # Display pixmap (edited or original depending on peek/crop mode)
        self._peak_pm = QPixmap()
        self._focus_peaking = False
        self._badge = ""
        self._upgrading = False
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._panning = False
        self._last_pos = QPointF()
        self._item: Optional[reng.PhotoItem] = None

        # Quick Develop & Interactive Crop State
        self._before_after_peek = False
        self._crop_mode = False
        self._crop_drag_handle = ""    # "", "move", "tl","tr","bl","br","t","b","l","r"
        self._crop_drag_start_pt = QPointF()
        self._crop_drag_start_box = (0.0, 0.0, 1.0, 1.0)
        self._last_draw_rect = QRectF()
        self._toast_text = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

    def show_toast(self, text: str, duration_ms: int = 1900):
        self._toast_text = str(text or "")
        if self._toast_text:
            self._toast_timer.start(max(400, int(duration_ms)))
        self.update()

    def _clear_toast(self):
        self._toast_text = ""
        self.update()

    def _qimg_to_rgb(self, qimg: QImage) -> Optional[np.ndarray]:
        if qimg.isNull():
            return None
        q_rgb = qimg.convertToFormat(QImage.Format.Format_RGB888)
        w, h, bpl = q_rgb.width(), q_rgb.height(), q_rgb.bytesPerLine()
        return np.frombuffer(q_rgb.bits(), dtype=np.uint8).reshape((h, bpl))[:, :w * 3].reshape((h, w, 3)).copy()

    def get_source_rgb(self) -> Optional[np.ndarray]:
        if self._raw_rgb is None and not self._qimg.isNull():
            self._raw_rgb = self._qimg_to_rgb(self._qimg)
        return self._raw_rgb

    def set_photo(self, item: Optional[reng.PhotoItem], qimg: QImage, badge: str = "", upgrading: bool = False, reset_view: bool = False):
        self._item = item
        self._qimg = qimg
        self._raw_rgb = None  # Lazy RGB conversion: 0ms overhead when viewing unedited JPG/RAW!
        self._peak_pm = QPixmap()
        self._badge = badge
        self._upgrading = upgrading
        if reset_view:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        self.rebuild_display_pixmap(fast_preview=False)

    def set_before_after_peek(self, on: bool):
        self._before_after_peek = bool(on)
        self.rebuild_display_pixmap(fast_preview=False)

    def set_crop_mode(self, on: bool):
        self._crop_mode = bool(on)
        self._crop_drag_handle = ""
        if self._crop_mode:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        self.rebuild_display_pixmap(fast_preview=False)

    def is_crop_mode(self) -> bool:
        return self._crop_mode

    def rebuild_display_pixmap(self, fast_preview: bool = False):
        self._peak_pm = QPixmap()
        if self._qimg.isNull():
            self._pm = QPixmap()
            self.update()
            return

        dp: Optional[qdev.DevelopParams] = self._item.dev_params if (self._item is not None) else None
        if self._before_after_peek or dp is None or dp.is_identity():
            self._pm = QPixmap.fromImage(self._qimg)
            self.update()
            return

        src = self.get_source_rgb()
        if src is None:
            self._pm = QPixmap.fromImage(self._qimg)
            self.update()
            return

        # For smooth 60fps dragging on huge 42MP full-res RAWs, process on a capped 1920px proxy while dragging!
        work = src
        if fast_preview and max(src.shape[0], src.shape[1]) > 1800:
            sc = 1800.0 / float(max(src.shape[0], src.shape[1]))
            work = cv2.resize(src, (max(1, int(src.shape[1] * sc)), max(1, int(src.shape[0] * sc))), interpolation=cv2.INTER_AREA)

        if self._crop_mode:
            # In Crop mode: apply Tone/Presence + Angle rotation, but keep FULL frame so user sees crop overlay!
            out = qdev.apply_tone_and_presence_rgb(work, dp, fast_preview=fast_preview)
            if abs(dp.crop_angle) >= 0.01:
                out = qdev.rotate_rgb_center(out, dp.crop_angle, fast_preview=fast_preview)
        else:
            out = qdev.apply_develop_rgb(work, dp, apply_crop=True, fast_preview=fast_preview)

        self._pm = rgb_to_qpixmap(out)
        self.update()

    def set_focus_peaking(self, on: bool):
        self._focus_peaking = on
        self._peak_pm = QPixmap()
        self.update()

    def apply_synced_view(self, zoom: float, pan_xn: float, pan_yn: float):
        self._zoom = zoom
        self._pan = QPointF(pan_xn * max(1, self.width()), pan_yn * max(1, self.height()))
        if zoom >= 1.35:
            self.need_full_res.emit()
        self.update()

    def toggle_1to1(self, anchor: Optional[QPointF] = None):
        if self._pm.isNull() or self._crop_mode:
            return
        if self._zoom > 1.05:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        else:
            fs = self._fit_scale()
            self._zoom = max(2.2, min(8.0, 1.0 / max(fs, 0.05)))
            if anchor is not None:
                c = QPointF(self.width() * 0.5, self.height() * 0.5)
                self._pan = (c - anchor) * (self._zoom - 1.0) * 0.7
            self.need_full_res.emit()
        self._emit_sync()
        self.update()

    def _emit_sync(self):
        if self.sync_peer:
            self.sync_transform.emit(self._zoom, self._pan.x() / max(1, self.width()), self._pan.y() / max(1, self.height()))

    def _fit_scale(self) -> float:
        if self._pm.isNull():
            return 1.0
        margin = 44.0 if self._crop_mode else 24.0
        bw = max(1.0, self.width() - margin)
        bh = max(1.0, self.height() - margin)
        return min(bw / float(self._pm.width()), bh / float(self._pm.height()))

    def _disp_pm(self) -> QPixmap:
        if not self._focus_peaking or self._pm.isNull():
            return self._pm
        if not self._peak_pm.isNull():
            return self._peak_pm
        try:
            q_rgb = self._pm.toImage().convertToFormat(QImage.Format.Format_RGB888)
            w, h, bpl = q_rgb.width(), q_rgb.height(), q_rgb.bytesPerLine()
            arr = np.frombuffer(q_rgb.bits(), dtype=np.uint8).reshape((h, bpl))[:, :w * 3].reshape((h, w, 3))
            self._peak_pm = rgb_to_qpixmap(reng.render_focus_peaking(arr))
            return self._peak_pm
        except Exception:
            return self._pm

    def _draw_pill(self, p: QPainter, x: float, y: float, txt: str, bg: QColor, fg: QColor = QColor("#ffffff"), use_mono: bool = True) -> float:
        p.setFont(mono_font(8.2, QFont.Weight.Bold) if use_mono else ui_font(8.5, QFont.Weight.Bold))
        tw = p.fontMetrics().horizontalAdvance(txt) + 16
        th = p.fontMetrics().height() + 7
        r = QRectF(x, y, tw, th)
        p.setPen(QPen(QColor(255, 255, 255, 32), 1.0))
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(r, th / 2.0, th / 2.0)
        p.setPen(fg)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
        return tw

    def _get_crop_pixel_rect(self) -> QRectF:
        dr = self._last_draw_rect
        if dr.isEmpty() or self._item is None or self._item.dev_params is None:
            return dr
        dp = self._item.dev_params
        return QRectF(
            dr.left() + dp.crop_left * dr.width(),
            dr.top() + dp.crop_top * dr.height(),
            (dp.crop_right - dp.crop_left) * dr.width(),
            (dp.crop_bottom - dp.crop_top) * dr.height(),
        )

    def _hit_test_crop(self, pt: QPointF) -> str:
        cr = self._get_crop_pixel_rect()
        if cr.isEmpty():
            return ""
        tol = 13.0
        on_l = abs(pt.x() - cr.left()) <= tol
        on_r = abs(pt.x() - cr.right()) <= tol
        on_t = abs(pt.y() - cr.top()) <= tol
        on_b = abs(pt.y() - cr.bottom()) <= tol
        in_x = (cr.left() - tol <= pt.x() <= cr.right() + tol)
        in_y = (cr.top() - tol <= pt.y() <= cr.bottom() + tol)

        if on_t and on_l:
            return "tl"
        if on_t and on_r:
            return "tr"
        if on_b and on_l:
            return "bl"
        if on_b and on_r:
            return "br"
        if on_t and in_x:
            return "t"
        if on_b and in_x:
            return "b"
        if on_l and in_y:
            return "l"
        if on_r and in_y:
            return "r"
        if cr.contains(pt):
            return "move"
        return ""

    def _target_aspect_ratio_px(self) -> Optional[float]:
        """Returns locked width/height pixel aspect ratio, or None if unlocked / Free."""
        if self._item is None or self._item.dev_params is None or self._pm.isNull():
            return None
        dp = self._item.dev_params
        if not dp.crop_locked or dp.crop_aspect == "free":
            return None
        if dp.crop_aspect == "original":
            return float(self._pm.width()) / max(1.0, float(self._pm.height()))
        for k, _, val in qdev.ASPECT_PRESETS:
            if k == dp.crop_aspect and val is not None:
                return float(val)
        return None

    def _draw_crop_overlay(self, p: QPainter):
        dr = self._last_draw_rect
        cr = self._get_crop_pixel_rect()
        if dr.isEmpty() or cr.isEmpty():
            return

        # Darken area outside crop rectangle
        outer_path = QPainterPath()
        outer_path.addRect(dr)
        inner_path = QPainterPath()
        inner_path.addRect(cr)
        mask_path = outer_path.subtracted(inner_path)
        p.fillPath(mask_path, QColor(0, 0, 0, 168))

        # Rule-of-thirds overlay grid
        dp = self._item.dev_params if self._item else None
        ov_mode = dp.crop_overlay if dp else "always"
        show_grid = (ov_mode == "always") or (ov_mode == "auto" and bool(self._crop_drag_handle))
        if show_grid:
            p.setPen(QPen(QColor(255, 255, 255, 115), 1.0))
            for frac in (1.0 / 3.0, 2.0 / 3.0):
                gx = cr.left() + cr.width() * frac
                gy = cr.top() + cr.height() * frac
                p.drawLine(QPointF(gx, cr.top()), QPointF(gx, cr.bottom()))
                p.drawLine(QPointF(cr.left(), gy), QPointF(cr.right(), gy))

        # Crisp white crop border
        p.setPen(QPen(QColor("#ffffff"), 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(cr)

        # Lightroom-style thick corner & mid-edge L-brackets
        p.setPen(QPen(QColor("#ffffff"), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap))
        arm = min(18.0, cr.width() * 0.18, cr.height() * 0.18)
        l, t, r, b = cr.left(), cr.top(), cr.right(), cr.bottom()
        # 4 Corners
        p.drawLine(QPointF(l, t), QPointF(l + arm, t)); p.drawLine(QPointF(l, t), QPointF(l, t + arm))
        p.drawLine(QPointF(r, t), QPointF(r - arm, t)); p.drawLine(QPointF(r, t), QPointF(r, t + arm))
        p.drawLine(QPointF(l, b), QPointF(l + arm, b)); p.drawLine(QPointF(l, b), QPointF(l, b - arm))
        p.drawLine(QPointF(r, b), QPointF(r - arm, b)); p.drawLine(QPointF(r, b), QPointF(r, b - arm))
        # 4 Edge midpoint bars
        mx, my = (l + r) * 0.5, (t + b) * 0.5
        eb = min(14.0, cr.width() * 0.12, cr.height() * 0.12)
        p.drawLine(QPointF(mx - eb, t), QPointF(mx + eb, t))
        p.drawLine(QPointF(mx - eb, b), QPointF(mx + eb, b))
        p.drawLine(QPointF(l, my - eb), QPointF(l, my + eb))
        p.drawLine(QPointF(r, my - eb), QPointF(r, my + eb))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.fillRect(self.rect(), QColor("#06070a"))

        pm = self._disp_pm()
        if pm.isNull():
            p.setPen(QColor("#64748b"))
            p.setFont(ui_font(10.0, QFont.Weight.Medium))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Đang giải mã RAW siêu nét...")
            return

        sc = self._fit_scale() * (1.0 if self._crop_mode else self._zoom)
        dw, dh = pm.width() * sc, pm.height() * sc
        cx = self.width() * 0.5 + (0.0 if self._crop_mode else self._pan.x())
        cy = self.height() * 0.5 + (0.0 if self._crop_mode else self._pan.y())
        self._last_draw_rect = QRectF(cx - dw * 0.5, cy - dh * 0.5, dw, dh)
        p.drawPixmap(self._last_draw_rect, pm, QRectF(pm.rect()))

        if self._crop_mode:
            self._draw_crop_overlay(p)

        bx, by = 14.0, 14.0
        if self._badge:
            is_sharp = ("RAW" in self._badge or "Gốc" in self._badge)
            bx += self._draw_pill(p, bx, by, self._badge, QColor(6, 78, 59, 228) if is_sharp else QColor(24, 32, 46, 228), QColor("#a7f3d0" if is_sharp else "#e2e8f0")) + 6
        if self._upgrading:
            bx += self._draw_pill(p, bx, by, "Đang nâng nét RAW...", QColor(120, 53, 15, 228), QColor("#fde68a")) + 6
        if self._before_after_peek:
            bx += self._draw_pill(p, bx, by, "ẢNH GỐC (TRƯỚC CHỈNH)", QColor(180, 83, 9, 235), QColor("#fef3c7"), use_mono=False) + 6
        if self._crop_mode:
            bx += self._draw_pill(p, bx, by, "CROP & XOAY (Enter áp dụng · X đổi chiều)", QColor(30, 64, 175, 232), QColor("#dbeafe"), use_mono=False) + 6
        elif self._item is not None and self._item.has_develop_edits:
            bx += self._draw_pill(p, bx, by, "± ĐÃ CHỈNH NHANH", QColor(120, 53, 15, 220), QColor("#fde047"), use_mono=False) + 6
        if self._focus_peaking:
            self._draw_pill(p, bx, by, "FOCUS PEAKING (K)", QColor(20, 83, 45, 232), QColor("#86efac"))

        bot_y = self.height() - 36.0
        lx = 14.0
        lx += self._draw_pill(p, lx, bot_y, f"Zoom {int(round(sc * 100)):3d}%", QColor(13, 16, 23, 228), QColor("#cbd5e1")) + 6
        if self._item is not None:
            if self._item.tagged:
                lx += self._draw_pill(p, lx, bot_y, "✓ ĐÃ TAG (T)", QColor(37, 99, 235, 235), use_mono=False) + 6
            if self._item.rating > 0:
                lx += self._draw_pill(p, lx, bot_y, "★" * self._item.rating, QColor(28, 24, 12, 235), QColor("#facc15"), use_mono=False) + 6
            if self._item.color_label in reng.COLOR_LABELS:
                cname, _, chex = reng.COLOR_LABELS[self._item.color_label]
                lx += self._draw_pill(p, lx, bot_y, cname, QColor(chex), use_mono=False) + 6
            if self._item.ai_analyzed:
                if self._item.is_blink:
                    self._draw_pill(p, lx, bot_y, "NHẮM MẮT", QColor(194, 65, 12, 235), use_mono=False)
                elif self._item.is_blurry:
                    self._draw_pill(p, lx, bot_y, f"MỜ (Nét {self._item.sharpness_score:.0f})", QColor(185, 28, 28, 235))
                else:
                    self._draw_pill(p, lx, bot_y, f"NÉT {self._item.sharpness_score:.0f}", QColor(15, 118, 110, 228))

        if self._toast_text:
            p.setFont(ui_font(9.2, QFont.Weight.Bold))
            tw = p.fontMetrics().horizontalAdvance(self._toast_text) + 28
            th = p.fontMetrics().height() + 14
            tx = (self.width() - tw) * 0.5
            ty = self.height() - th - 48.0
            tr = QRectF(tx, ty, tw, th)
            p.setPen(QPen(QColor(74, 222, 128, 165), 1.2))
            p.setBrush(QBrush(QColor(9, 18, 14, 236)))
            p.drawRoundedRect(tr, th * 0.5, th * 0.5)
            p.setPen(QColor("#86efac"))
            p.drawText(tr, Qt.AlignmentFlag.AlignCenter, self._toast_text)

    def mousePressEvent(self, event):
        self.setFocus()
        if self._crop_mode and event.button() == Qt.MouseButton.LeftButton and self._item is not None:
            if self._item.dev_params is None:
                self._item.dev_params = qdev.DevelopParams()
            h_hit = self._hit_test_crop(event.position())
            if h_hit:
                self._crop_drag_handle = h_hit
                self._crop_drag_start_pt = event.position()
                dp = self._item.dev_params
                self._crop_drag_start_box = (dp.crop_left, dp.crop_top, dp.crop_right, dp.crop_bottom)
                self.update()
                return
        if event.button() == Qt.MouseButton.MiddleButton:
            self.toggle_1to1(event.position())
            return
        if event.button() == Qt.MouseButton.LeftButton and not self._crop_mode:
            if self._zoom > 1.03:
                self._panning = True
                self._last_pos = event.position()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            else:
                self.toggle_1to1(event.position())
        super().mousePressEvent(event)

    def _apply_crop_drag(self, pos: QPointF):
        dr = self._last_draw_rect
        if dr.width() < 20 or dr.height() < 20 or self._item is None or self._item.dev_params is None:
            return
        dp = self._item.dev_params
        dx = (pos.x() - self._crop_drag_start_pt.x()) / dr.width()
        dy = (pos.y() - self._crop_drag_start_pt.y()) / dr.height()
        l0, t0, r0, b0 = self._crop_drag_start_box

        # Bounds allowed (inscribed bounds when Constrain to Image is active and rotated)
        if dp.crop_constrain and abs(dp.crop_angle) >= 0.01 and not self._pm.isNull():
            bl, bt, br, bb = qdev.compute_inscribed_box_norm(self._pm.width(), self._pm.height(), dp.crop_angle)
        else:
            bl, bt, br, bb = 0.0, 0.0, 1.0, 1.0

        min_s = 0.06
        h_id = self._crop_drag_handle
        if h_id == "move":
            w0, h0 = r0 - l0, b0 - t0
            nl = max(bl, min(br - w0, l0 + dx))
            nt = max(bt, min(bb - h0, t0 + dy))
            dp.crop_left, dp.crop_top, dp.crop_right, dp.crop_bottom = nl, nt, nl + w0, nt + h0
            self.cropBoxChanged.emit(False)
            self.update()
            return

        nl, nt, nr, nb = l0, t0, r0, b0
        if "l" in h_id:
            nl = max(bl, min(r0 - min_s, l0 + dx))
        if "r" in h_id:
            nr = max(l0 + min_s, min(br, r0 + dx))
        if "t" in h_id:
            nt = max(bt, min(b0 - min_s, t0 + dy))
        if "b" in h_id:
            nb = max(t0 + min_s, min(bb, b0 + dy))

        # Enforce locked aspect ratio cleanly in image pixel aspect space
        target_ar = self._target_aspect_ratio_px()
        if target_ar is not None and not self._pm.isNull():
            img_ar = float(self._pm.width()) / max(1.0, float(self._pm.height()))
            # Normalized ratio: (w_norm * img_ar) / h_norm == target_ar  =>  w_norm / h_norm == target_ar / img_ar
            k_norm = target_ar / max(1e-4, img_ar)

            if h_id in ("t", "b"):
                ch = nb - nt
                cw = ch * k_norm
                cx = 0.5 * (l0 + r0)
                if cw > (br - bl):
                    cw = br - bl
                    ch = cw / k_norm
                    if h_id == "t":
                        nt = b0 - ch
                    else:
                        nb = t0 + ch
                nl = max(bl, min(br - cw, cx - cw * 0.5))
                nr = nl + cw
            elif h_id in ("l", "r"):
                cw = nr - nl
                ch = cw / k_norm
                cy = 0.5 * (t0 + b0)
                if ch > (bb - bt):
                    ch = bb - bt
                    cw = ch * k_norm
                    if h_id == "l":
                        nl = r0 - cw
                    else:
                        nr = l0 + cw
                nt = max(bt, min(bb - ch, cy - ch * 0.5))
                nb = nt + ch
            else:
                # Corner drag: anchor opposite corner!
                ax = r0 if "l" in h_id else l0
                ay = b0 if "t" in h_id else t0
                max_w = (ax - bl) if "l" in h_id else (br - ax)
                max_h = (ay - bt) if "t" in h_id else (bb - ay)
                cw = max(min_s, min(max_w, abs((nl if "l" in h_id else nr) - ax)))
                ch = cw / k_norm
                if ch > max_h:
                    ch = max_h
                    cw = ch * k_norm
                if ch < min_s:
                    ch = min_s
                    cw = min(max_w, ch * k_norm)
                nl = (ax - cw) if "l" in h_id else ax
                nr = ax if "l" in h_id else (ax + cw)
                nt = (ay - ch) if "t" in h_id else ay
                nb = ay if "t" in h_id else (ay + ch)

        dp.crop_left = float(np.clip(nl, 0.0, 0.96))
        dp.crop_top = float(np.clip(nt, 0.0, 0.96))
        dp.crop_right = float(np.clip(nr, dp.crop_left + 0.04, 1.0))
        dp.crop_bottom = float(np.clip(nb, dp.crop_top + 0.04, 1.0))
        self.cropBoxChanged.emit(False)
        self.update()

    def mouseMoveEvent(self, event):
        if self._crop_mode:
            if self._crop_drag_handle:
                self._apply_crop_drag(event.position())
                return
            hit = self._hit_test_crop(event.position())
            cur_map = {
                "tl": Qt.CursorShape.SizeFDiagCursor,
                "br": Qt.CursorShape.SizeFDiagCursor,
                "tr": Qt.CursorShape.SizeBDiagCursor,
                "bl": Qt.CursorShape.SizeBDiagCursor,
                "t":  Qt.CursorShape.SizeVerCursor,
                "b":  Qt.CursorShape.SizeVerCursor,
                "l":  Qt.CursorShape.SizeHorCursor,
                "r":  Qt.CursorShape.SizeHorCursor,
                "move": Qt.CursorShape.SizeAllCursor,
            }
            self.setCursor(cur_map.get(hit, Qt.CursorShape.ArrowCursor))
            return

        if self._panning:
            self._pan += event.position() - self._last_pos
            self._last_pos = event.position()
            self._emit_sync()
            self.update()
        elif self._zoom > 1.03:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._crop_mode and self._crop_drag_handle:
            self._crop_drag_handle = ""
            self.cropBoxChanged.emit(True)
            self.update()
            return
        self._panning = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        if self._pm.isNull() or self._crop_mode:
            return
        if self.main_win.settings.get("wheel_mode", "zoom") == "navigate" and not self.sync_peer:
            self.request_step.emit(-1 if event.angleDelta().y() > 0 else 1)
            return
        factor = 1.22 if event.angleDelta().y() > 0 else (1.0 / 1.22)
        nz = float(np.clip(self._zoom * factor, 1.0, 10.0))
        if nz <= 1.04:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        else:
            c = QPointF(self.width() * 0.5, self.height() * 0.5)
            rel = event.position() - c - self._pan
            self._pan = self._pan - rel * (nz / self._zoom - 1.0)
            self._zoom = nz
            if nz >= 1.35:
                self.need_full_res.emit()
        self._emit_sync()
        self.update()


# ---------------------------------------------------------------------------
# Main Window — CNT Pick v3.1 Commercial Studio Edition
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self, viewer_startup: bool = False):
        super().__init__()
        self.cfg_mgr = reng.ConfigManager()
        self.settings = self.cfg_mgr.load()

        self.setWindowTitle(f"CNT Pick v{reng.APP_VERSION_STR} — Duyệt RAW Siêu Nét & Lọc Ảnh AI")
        self.setWindowIcon(make_icon("logo", "#ffffff", 32))
        self.setMinimumSize(780, 520)
        self.setAcceptDrops(True)

        self.current_folder: str = ""
        self.items: List[reng.PhotoItem] = []
        self.visible_indices: List[int] = []
        self.current_index: int = -1
        self.ai_metrics_cache: Dict[int, Dict[str, Any]] = {}
        self._tag_filter = "all"
        self._selected_stars: Set[int] = set()
        self._selected_colors: Set[str] = set()

        # Chrome-style Folder Tabs + Per-Tab History
        self._tabs: List[FolderTabState] = []
        self._active_tab_idx: int = -1
        self._switching_tabs: bool = False

        # Fullscreen Loupe & Resizable Sidebar State
        self._loupe_in_fullscreen: bool = False
        self._pre_loupe_was_maximized: bool = False
        self._left_sidebar_width: int = max(215, min(420, int(self.settings.get("left_sidebar_width", 242))))
        self._right_drawer_width: int = max(210, min(460, int(self.settings.get("right_drawer_width", 272))))

        self._viewer_mode: bool = bool(viewer_startup)
        self._viewer_fast_loaded: bool = False
        self._studio_hydrated: bool = not bool(viewer_startup)
        self._quicklook_source_hwnd: int = 0
        self.ai_cull_workspace: Optional[Any] = None

        self._thumb_cache: Dict[str, QPixmap] = {}
        self._thumb_worker: Optional[ThumbAndExifWorker] = None
        self._update_info: Optional[Dict[str, Any]] = None
        self._update_check_worker: Optional[dlgs.UpdateCheckThread] = None
        self._compare_indices: List[int] = []
        self._compare_canvases: List[LoupeCanvas] = []
        self._develop_clipboard: Optional[qdev.DevelopParams] = None
        self._force_quit_flag: bool = False
        self._tray_notified_once: bool = False
        self._tray_icon: Optional[QSystemTrayIcon] = None
        self._ipc_server: Optional[QLocalServer] = None
        self._dev_hq_timer = QTimer(self)
        self._dev_hq_timer.setSingleShot(True)
        self._dev_hq_timer.setInterval(95)
        self._dev_hq_timer.timeout.connect(self._render_develop_hq_preview)

        self.raw_decoder = RawDecodeManager(max_cache=44)
        self.raw_decoder.image_ready.connect(self._on_raw_decoded)
        self.raw_decoder.decode_failed.connect(self._on_raw_decode_failed)
        self.raw_decoder.start()

        self._build_ui()
        self._lock_chrome_no_focus()
        self._bind_shortcuts()
        self.apply_theme(self.settings.get("theme", "obsidian"), self.settings.get("accent", "#3b82f6"))
        if viewer_startup:
            self._apply_viewer_chrome(True)
        else:
            self._ensure_ai_cull_workspace()
            self.refresh_ai_models_pill()
            self._refresh_sidebar_recent_and_drives()
        self._tray_retry_count: int = 0
        self._tray_retry_timer = QTimer(self)
        self._tray_retry_timer.setInterval(1500)
        self._tray_retry_timer.timeout.connect(self._retry_system_tray)

        self._quicklook_watcher = eql.ExplorerQuickLookWatcher(reng.ALL_PHOTO_EXTENSIONS, self)
        self._quicklook_watcher.photo_quicklook_requested.connect(self._on_explorer_quicklook)
        self._quicklook_watcher.set_enabled(bool(self.settings.get("quicklook_space_explorer", True)))
        self._bg_watchdog_timer = QTimer(self)
        self._bg_watchdog_timer.setInterval(20000)
        self._bg_watchdog_timer.timeout.connect(self._on_bg_watchdog_tick)
        self._bg_watchdog_timer.start()

        self._setup_system_tray()
        self._sync_app_quit_policy()
        self._fit_window()
        QTimer.singleShot(1200, self._sync_windows_integration_paths)

        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.installEventFilter(self)
        if bool(self.settings.get("auto_check_update", True)):
            QTimer.singleShot(2800, self._check_update_silently)

        if not reng.HAS_RAWPY:
            QTimer.singleShot(
                450,
                lambda: QMessageBox.warning(
                    self,
                    "Thiếu thư viện giải mã RAW (rawpy)",
                    "Chưa cài 'rawpy' trong môi trường Python.\n"
                    "Chạy lệnh sau để mở khóa duyệt RAW siêu nét & xuất JPG Full-Res:\n\n"
                    ".venv\\Scripts\\pip.exe install rawpy",
                ),
            )

    def _fit_window(self):
        scr = QApplication.primaryScreen()
        if scr:
            g = scr.availableGeometry()
            w = min(g.width() - 20, max(1220, int(g.width() * 0.95)))
            h = min(g.height() - 20, max(720, int(g.height() * 0.92)))
            self.resize(w, h)
            self.move(g.x() + (g.width() - w) // 2, g.y() + (g.height() - h) // 2)

    # ------------------------------------------------------------------
    # Bulletproof Focus Architecture (Zero Stuck Button/Dropdown Focus!)
    # ------------------------------------------------------------------

    def _lock_chrome_no_focus(self):
        """
        Sets FocusPolicy.NoFocus on EVERY non-text control (buttons, dropdowns, sliders, splitters,
        splitter handles, frames, labels, status bar). Clicking any of them NEVER steals keyboard focus!
        """
        for cls in (QPushButton, QCheckBox, QComboBox, QSlider, QFrame, QLabel, QStatusBar, QSplitter, QTabBar):
            for w in self.findChildren(cls):
                w.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        for sp in self.findChildren(QSplitter):
            for idx in range(sp.count()):
                h = sp.handle(idx)
                if h is not None:
                    h.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        for cmb in self.findChildren(QComboBox):
            cmb.activated.connect(lambda _=0: QTimer.singleShot(0, self._restore_workspace_focus))

    def _restore_workspace_focus(self):
        """Returns keyboard focus immediately to the active photo workspace (Grid / Loupe / Compare / AI Studio)."""
        if not self.isVisible():
            return
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QTextEdit, QSpinBox)):
            fw.clearFocus()
        if self._is_in_ai_studio():
            self.ai_cull_workspace.restore_focus()
            return
        cur_p = self.center_stack.currentIndex()
        if cur_p == 0:
            self.grid_list.setFocus(Qt.FocusReason.OtherFocusReason)
        elif cur_p == 1:
            self.loupe_canvas.setFocus(Qt.FocusReason.OtherFocusReason)
        elif cur_p == 2 and self._compare_canvases:
            self._compare_canvases[0].setFocus(Qt.FocusReason.OtherFocusReason)

    def _run_modal_dialog(self, dlg):
        try:
            return dlg.exec()
        finally:
            QTimer.singleShot(0, self._restore_workspace_focus)

    def apply_theme(self, theme_key: str, accent: str):
        self.settings["theme"] = theme_key
        self.settings["accent"] = accent
        self.setStyleSheet(build_stylesheet(theme_key, accent))
        if hasattr(self, "grid_list"):
            self.grid_list.viewport().update()

    def apply_updated_settings(self, new_cfg: Dict[str, Any]):
        old_q = (
            self.settings.get("raw_quality_mode"),
            self.settings.get("raw_color_mode"),
            self.settings.get("raw_sharpen_pct"),
            self.settings.get("raw_contrast_polish"),
            self.settings.get("prefer_paired_jpg"),
        )
        self.settings.update(new_cfg)
        self.cfg_mgr.save(self.settings)
        self.apply_theme(self.settings.get("theme", "obsidian"), self.settings.get("accent", "#3b82f6"))
        self.btn_studio.setText(f"  {self.settings.get('studio_name', 'CHU TOÀN')}  ")
        if hasattr(self, "cmb_loupe_color"):
            ic_l = self.cmb_loupe_color.findData(self.settings.get("raw_color_mode", "camera_match"))
            if ic_l >= 0:
                self.cmb_loupe_color.blockSignals(True)
                self.cmb_loupe_color.setCurrentIndex(ic_l)
                self.cmb_loupe_color.blockSignals(False)
        new_q = (
            self.settings.get("raw_quality_mode"),
            self.settings.get("raw_color_mode"),
            self.settings.get("raw_sharpen_pct"),
            self.settings.get("raw_contrast_polish"),
            self.settings.get("prefer_paired_jpg"),
        )
        if old_q != new_q:
            self.raw_decoder.clear_cache()
            if self.center_stack.currentIndex() == 1 and 0 <= self.current_index < len(self.items):
                self._load_loupe_for_index(self.current_index, reset_view=False)
        if hasattr(self, "_quicklook_watcher"):
            ql_on = bool(self.settings.get("quicklook_space_explorer", True))
            self._quicklook_watcher.set_enabled(ql_on)
            if hasattr(self, "_tray_act_quicklook") and self._tray_act_quicklook is not None:
                self._tray_act_quicklook.blockSignals(True)
                self._tray_act_quicklook.setChecked(ql_on)
                self._tray_act_quicklook.blockSignals(False)
        self._sync_app_quit_policy()
        if bool(self.settings.get("minimize_to_tray", False)) and self._tray_icon is None:
            self._setup_system_tray()
        self.refresh_ai_models_pill()
        self._update_status_bar()

    def refresh_ai_models_pill(self):
        rdy, tot = aic.count_ready_models()
        ort_ok = aic.is_onnxruntime_available()
        if rdy == tot and ort_ok:
            self.btn_ai_models.setText(f" AI {rdy}/{tot}")
            self.btn_ai_models.setIcon(make_icon("ai_chip", "#4ade80", 14))
            self.btn_ai_models.setStyleSheet(
                "background-color: rgba(16, 185, 129, 0.14); border: 1px solid rgba(16, 185, 129, 0.45); "
                "border-radius: 14px; color: #6ee7b7; padding: 2px 10px; font-size: 10.8px; font-weight: 800;"
            )
            self.btn_ai_models.setToolTip("Đã đủ 4/4 Model AI Local Offline (YuNet + FaceMesh 478 + EyeCNN + MobileNetV3)")
        else:
            self.btn_ai_models.setText(f" Tải AI {rdy}/{tot}")
            self.btn_ai_models.setIcon(make_icon("download", "#fde047", 14))
            self.btn_ai_models.setStyleSheet(
                "background-color: rgba(245, 158, 11, 0.14); border: 1px solid rgba(245, 158, 11, 0.45); "
                "border-radius: 14px; color: #fde047; padding: 2px 10px; font-size: 10.8px; font-weight: 800;"
            )
            self.btn_ai_models.setToolTip("Bấm để tải 4 Model AI Local Offline (~8.9 MB)")

    def clear_all_caches(self):
        self._thumb_cache.clear()
        self.raw_decoder.clear_cache()
        self.grid_list.viewport().update()

    # ------------------------------------------------------------------
    # Commercial Pro UI Layout
    # ------------------------------------------------------------------

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        def _vsep() -> QFrame:
            sp = QFrame()
            sp.setObjectName("ToolbarSep")
            sp.setFixedWidth(1)
            return sp

        # ============== ROW 1: CHROME-STYLE TAB STRIP & SYSTEM UTILITY HEADER (38px) ==============
        tb = QFrame()
        self.top_toolbar = tb
        tb.setObjectName("TopToolbar")
        tb.setFixedHeight(38)
        tl = QHBoxLayout(tb)
        tl.setContentsMargins(10, 4, 10, 0)
        tl.setSpacing(6)

        logo_lbl = QLabel()
        logo_lbl.setPixmap(make_icon("logo", "#ffffff", 21).pixmap(21, 21))
        logo_lbl.setStyleSheet("padding-bottom: 3px; background: transparent;")
        brand_lbl = QLabel("CNT PICK")
        brand_lbl.setStyleSheet(
            'font-family: "Segoe UI Variable Display", "Segoe UI", Arial, sans-serif; '
            'font-weight: 900; font-size: 12.8px; letter-spacing: 0.8px; padding-bottom: 3px; background: transparent;'
        )
        ver_lbl = QLabel(f"v{reng.APP_VERSION_STR}")
        ver_lbl.setFont(mono_font(7.2, QFont.Weight.Bold))
        ver_lbl.setStyleSheet(
            "background-color: rgba(250, 204, 21, 0.14); border: 1px solid rgba(250, 204, 21, 0.36); "
            "color: #fde047; border-radius: 5px; padding: 1px 5px; margin-bottom: 3px;"
        )
        tl.addWidget(logo_lbl)
        tl.addWidget(brand_lbl)
        tl.addWidget(ver_lbl)
        tl.addSpacing(4)
        tl.addWidget(_vsep())
        tl.addSpacing(4)

        # Inline Chrome-Style Folder Tabs right in the top bar (saves an entire 34px row!)
        self.tab_bar_frame = QWidget()
        self.tab_bar_frame.setStyleSheet("background: transparent;")
        tbf_lay = QHBoxLayout(self.tab_bar_frame)
        tbf_lay.setContentsMargins(0, 2, 0, 0)
        tbf_lay.setSpacing(3)

        self.folder_tab_bar = FolderTabBar()
        self.folder_tab_bar.setObjectName("FolderTabBar")
        self.folder_tab_bar.setMovable(True)
        self.folder_tab_bar.setTabsClosable(False)  # Custom high-contrast close button per tab!
        self.folder_tab_bar.setExpanding(False)
        self.folder_tab_bar.setDrawBase(False)
        self.folder_tab_bar.setDocumentMode(True)
        self.folder_tab_bar.setUsesScrollButtons(True)
        self.folder_tab_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.folder_tab_bar.currentChanged.connect(self._on_tab_bar_changed)
        self.folder_tab_bar.tabCloseRequested.connect(self.close_tab)
        self.folder_tab_bar.tabMoved.connect(self._on_tab_moved)

        self.btn_new_tab = QPushButton()
        self.btn_new_tab.setProperty("iconOnly", True)
        self.btn_new_tab.setFixedSize(26, 26)
        self.btn_new_tab.setIcon(make_icon("plus", "#cbd5e1", 14))
        self.btn_new_tab.setToolTip("Mở thêm tab thư mục mới (Ctrl+N)")
        self.btn_new_tab.clicked.connect(self.open_new_tab_dialog)

        tbf_lay.addWidget(self.folder_tab_bar, 0)
        tbf_lay.addWidget(self.btn_new_tab)
        tbf_lay.addStretch(1)
        tl.addWidget(self.tab_bar_frame, 1)

        # Quiet Right System Utility Cluster
        sys_wrap = QWidget()
        sys_wrap.setStyleSheet("background: transparent;")
        sys_lay = QHBoxLayout(sys_wrap)
        sys_lay.setContentsMargins(0, 0, 0, 4)
        sys_lay.setSpacing(5)

        self.btn_ai_models = QPushButton(" AI 0/4")
        self.btn_ai_models.setFixedHeight(27)
        self.btn_ai_models.clicked.connect(self.open_ai_models_dialog)
        sys_lay.addWidget(self.btn_ai_models)

        self.btn_update_pill = QPushButton(" Cập nhật")
        self.btn_update_pill.setIcon(make_icon("update", "#cbd5e1", 13))
        self.btn_update_pill.setFixedHeight(27)
        self.btn_update_pill.setStyleSheet("border-radius: 13px; font-weight: 700; font-size: 10.8px; padding: 2px 10px;")
        self.btn_update_pill.setToolTip("Kiểm tra & cập nhật phiên bản CNT Pick mới trong 1 chạm")
        self.btn_update_pill.clicked.connect(self.open_update_dialog)
        sys_lay.addWidget(self.btn_update_pill)

        self.btn_studio = QPushButton(f"  {self.settings.get('studio_name', 'CHU TOÀN')}  ")
        self.btn_studio.setFixedHeight(27)
        self.btn_studio.setStyleSheet("border-radius: 13px; font-weight: 700; font-size: 10.8px; padding: 2px 10px;")
        self.btn_studio.setToolTip("Bấm để mở Cài đặt Studio")
        self.btn_studio.clicked.connect(self.open_settings_dialog)
        sys_lay.addWidget(self.btn_studio)

        b_bug = QPushButton()
        b_bug.setProperty("iconOnly", True)
        b_bug.setFixedSize(28, 28)
        b_bug.setIcon(make_icon("bug", "#f87171", 15))
        b_bug.setToolTip("Báo lỗi & Chụp màn hình ngay trong app (tối đa 3 ảnh)")
        b_bug.clicked.connect(self.open_bug_report_dialog)
        sys_lay.addWidget(b_bug)

        b_set = QPushButton()
        b_set.setProperty("iconOnly", True)
        b_set.setFixedSize(28, 28)
        b_set.setIcon(make_icon("settings", "#cbd5e1", 15))
        b_set.setToolTip("Cài đặt giao diện, chất lượng RAW, AI & ứng dụng chỉnh sửa")
        b_set.clicked.connect(self.open_settings_dialog)
        sys_lay.addWidget(b_set)

        b_hlp = QPushButton()
        b_hlp.setProperty("iconOnly", True)
        b_hlp.setFixedSize(28, 28)
        b_hlp.setIcon(make_icon("help", "#cbd5e1", 15))
        b_hlp.setToolTip("Bảng phím tắt nhanh 3 cột (?)")
        b_hlp.clicked.connect(lambda: self._run_modal_dialog(dlgs.ShortcutsDialog(self)))
        sys_lay.addWidget(b_hlp)

        tl.addWidget(sys_wrap, 0)
        outer.addWidget(tb)

        # ============== ROW 2: UNIFIED NAVIGATION + WORKFLOW COMMAND BAR (40px) ==============
        self.address_bar_frame = QFrame()
        self.address_bar_frame.setObjectName("AddressBar")
        self.address_bar_frame.setFixedHeight(40)
        ab_lay = QHBoxLayout(self.address_bar_frame)
        ab_lay.setContentsMargins(10, 5, 10, 5)
        ab_lay.setSpacing(5)

        self.btn_nav_back = QPushButton()
        self.btn_nav_back.setProperty("iconOnly", True)
        self.btn_nav_back.setFixedSize(27, 27)
        self.btn_nav_back.setIcon(make_icon("back", "#cbd5e1", 14))
        self.btn_nav_back.setToolTip("Quay lại thư mục trước (Alt+←)")
        self.btn_nav_back.setEnabled(False)
        self.btn_nav_back.clicked.connect(lambda: self._navigate_history(-1))

        self.btn_nav_fwd = QPushButton()
        self.btn_nav_fwd.setProperty("iconOnly", True)
        self.btn_nav_fwd.setFixedSize(27, 27)
        self.btn_nav_fwd.setIcon(make_icon("forward", "#cbd5e1", 14))
        self.btn_nav_fwd.setToolTip("Đi tới thư mục sau (Alt+→)")
        self.btn_nav_fwd.setEnabled(False)
        self.btn_nav_fwd.clicked.connect(lambda: self._navigate_history(1))

        self.btn_nav_up = QPushButton()
        self.btn_nav_up.setProperty("iconOnly", True)
        self.btn_nav_up.setFixedSize(27, 27)
        self.btn_nav_up.setIcon(make_icon("up_dir", "#cbd5e1", 14))
        self.btn_nav_up.setToolTip("Lên thư mục cha (Alt+↑)")
        self.btn_nav_up.setEnabled(False)
        self.btn_nav_up.clicked.connect(self._go_parent_folder)

        b_ref = QPushButton()
        b_ref.setProperty("iconOnly", True)
        b_ref.setFixedSize(27, 27)
        b_ref.setIcon(make_icon("refresh", "#cbd5e1", 14))
        b_ref.setToolTip("Tải lại thư mục hiện tại")
        b_ref.clicked.connect(self.reload_current_folder)

        self.txt_address = AddressLineEdit()
        self.txt_address.setFixedHeight(28)
        self.txt_address.setMinimumWidth(190)
        self.txt_address.setFont(mono_font(8.2, QFont.Weight.Normal))
        self.txt_address.setPlaceholderText(r'Dán đường dẫn (vd: "E:\2026\T11") + Enter · Ctrl+Enter mở tab mới · Ctrl+L')
        self.txt_address.navigate_requested.connect(self._on_address_submitted)
        self.txt_address.escape_requested.connect(self._revert_address_and_focus)

        ab_lay.addWidget(self.btn_nav_back)
        ab_lay.addWidget(self.btn_nav_fwd)
        ab_lay.addWidget(self.btn_nav_up)
        ab_lay.addWidget(b_ref)
        ab_lay.addWidget(self.txt_address, 1)
        ab_lay.addSpacing(3)
        ab_lay.addWidget(_vsep())
        ab_lay.addSpacing(3)

        # Chronological Studio Workflow: Mở / Nhập → Lọc AI → Quản lý (Sắp xếp · Lọc số) → Xuất JPG
        b_open = QPushButton(" Mở")
        b_open.setIcon(make_icon("folder", "#7dd3fc", 14))
        b_open.setFixedHeight(29)
        b_open.setToolTip("Mở thư mục ảnh RAW/JPG (Ctrl+O)")
        b_open.clicked.connect(self.open_folder)
        ab_lay.addWidget(b_open)

        b_imp = QPushButton(" Nhập thẻ")
        b_imp.setIcon(make_icon("import", "#38bdf8", 14))
        b_imp.setFixedHeight(29)
        b_imp.setToolTip("Nhập ảnh từ thẻ nhớ / ổ đĩa (Ctrl+G)")
        b_imp.clicked.connect(self.open_import_dialog)
        ab_lay.addWidget(b_imp)

        self.btn_ai_studio = QPushButton(" Lọc AI Studio")
        self.btn_ai_studio.setIcon(make_icon("sparkle", "#ffffff", 14))
        self.btn_ai_studio.setObjectName("AnalyzeBtn")
        self.btn_ai_studio.setCheckable(True)
        self.btn_ai_studio.setFixedHeight(29)
        self.btn_ai_studio.setToolTip("Mở không gian Lọc Ảnh AI Studio (Ctrl+J)")
        self.btn_ai_studio.clicked.connect(self.toggle_ai_studio_workspace)
        ab_lay.addWidget(self.btn_ai_studio)

        b_sort_mc = QPushButton(" Sắp xếp")
        b_sort_mc.setIcon(make_icon("multicam", "#fbbf24", 14))
        b_sort_mc.setFixedHeight(29)
        b_sort_mc.setToolTip("Sắp xếp & đổi tên bộ ảnh nhiều máy (Ctrl+Shift+O)")
        b_sort_mc.clicked.connect(self.open_multicam_dialog)
        ab_lay.addWidget(b_sort_mc)

        b_num = QPushButton(" Lọc số")
        b_num.setIcon(make_icon("hash_num", "#38bdf8", 14))
        b_num.setFixedHeight(29)
        b_num.setToolTip("Lọc ảnh theo số khách chọn Zalo/Messenger (Ctrl+Shift+L)")
        b_num.clicked.connect(self.open_client_number_dialog)
        ab_lay.addWidget(b_num)

        b_exp = QPushButton(" Xuất JPG Nét")
        b_exp.setIcon(make_icon("export", "#090c10", 14))
        b_exp.setObjectName("GoldBtn")
        b_exp.setFixedHeight(29)
        b_exp.setToolTip("Xuất JPG Siêu Nét Full-Res từ RAW thật + Chuẩn màu máy (Ctrl+Shift+S)")
        b_exp.clicked.connect(self.open_export_jpg_dialog)
        ab_lay.addWidget(b_exp)

        # ============== ROW 3: PURE GRID FILTER & DISPLAY CONTROL BAR (38px) ==============
        fb = QFrame()
        self.filter_bar = fb
        fb.setObjectName("FilterBar")
        fb.setFixedHeight(38)
        fl = QHBoxLayout(fb)
        fl.setContentsMargins(10, 4, 10, 4)
        fl.setSpacing(6)

        seg_box = QFrame()
        seg_box.setFixedHeight(28)
        seg_box.setStyleSheet("background-color: rgba(128,128,128,0.12); border-radius: 6px;")
        sl = QHBoxLayout(seg_box)
        sl.setContentsMargins(2, 2, 2, 2)
        sl.setSpacing(2)
        self.tag_grp = QButtonGroup(self)
        for txt, key in (("Tất cả", "all"), ("Đã tag", "tagged"), ("Chưa tag", "untagged")):
            bp = QPushButton(txt)
            bp.setProperty("segPill", True)
            bp.setCheckable(True)
            bp.setFixedHeight(24)
            if key == "all":
                bp.setChecked(True)
            self.tag_grp.addButton(bp)
            bp.clicked.connect(lambda checked=False, k=key: self._set_tag_filter(k))
            sl.addWidget(bp)
        fl.addWidget(seg_box)

        self.cmb_ai = QComboBox()
        self.cmb_ai.setFixedHeight(28)
        self.cmb_ai.setMinimumWidth(102)
        self.cmb_ai.addItem("AI: Tất cả", "all")
        self.cmb_ai.addItem("✓ Ảnh Giữ", "ai_pass")
        self.cmb_ai.addItem("✕ Ảnh Loại", "ai_reject")
        self.cmb_ai.addItem("★ Đẹp nhất", "ai_best")
        self.cmb_ai.addItem("Ảnh trùng", "ai_dup")
        self.cmb_ai.addItem("Ảnh mờ", "ai_blur")
        self.cmb_ai.addItem("Sai sáng", "ai_exp")
        self.cmb_ai.addItem("Nhắm mắt", "ai_blink")
        self.cmb_ai.currentIndexChanged.connect(lambda _: self._apply_filters())
        fl.addWidget(self.cmb_ai)

        # Multi-Select Star Filter (Photo Mechanic / Bridge style: checkbox pause + 0★ 1 2 3 4 5★)
        star_box = QFrame()
        star_box.setFixedHeight(28)
        star_box.setStyleSheet("background-color: rgba(128,128,128,0.11); border-radius: 6px;")
        stl = QHBoxLayout(star_box)
        stl.setContentsMargins(5, 2, 5, 2)
        stl.setSpacing(2)

        self.chk_star_filter = QCheckBox()
        self.chk_star_filter.setChecked(False)
        self.chk_star_filter.setToolTip("Bật / tạm tắt lọc theo sao (vẫn giữ các mức sao đã chọn)")
        self.chk_star_filter.setStyleSheet("QCheckBox { padding: 0px 2px; spacing: 0px; } QCheckBox::indicator { width: 14px; height: 14px; }")
        self.chk_star_filter.toggled.connect(lambda _: self._on_star_filter_toggled())
        stl.addWidget(self.chk_star_filter)

        self._star_btns: Dict[int, QPushButton] = {}
        for st_val, st_lbl in ((0, "0★"), (1, "1"), (2, "2"), (3, "3"), (4, "4"), (5, "5★")):
            bs = QPushButton(st_lbl)
            bs.setProperty("starChip", True)
            bs.setCheckable(True)
            bs.setFixedHeight(22)
            bs.setToolTip(f"Lọc ảnh {st_val} sao (chọn nhiều mức cùng lúc, vd: 4 và 5★)")
            bs.clicked.connect(lambda checked=False, v=st_val: self._toggle_star_level(v, checked))
            self._star_btns[st_val] = bs
            stl.addWidget(bs)
        fl.addWidget(star_box)

        # Multi-Select Color Label Filter (checkbox pause + 5 color swatches + None)
        col_box = QFrame()
        col_box.setFixedHeight(28)
        col_box.setStyleSheet("background-color: rgba(128,128,128,0.11); border-radius: 6px;")
        cl_lay = QHBoxLayout(col_box)
        cl_lay.setContentsMargins(5, 2, 6, 2)
        cl_lay.setSpacing(4)

        self.chk_color_filter = QCheckBox()
        self.chk_color_filter.setChecked(False)
        self.chk_color_filter.setToolTip("Bật / tạm tắt lọc theo nhãn màu (vẫn giữ các màu đã chọn)")
        self.chk_color_filter.setStyleSheet("QCheckBox { padding: 0px 2px; spacing: 0px; } QCheckBox::indicator { width: 14px; height: 14px; }")
        self.chk_color_filter.toggled.connect(lambda _: self._on_color_filter_toggled())
        cl_lay.addWidget(self.chk_color_filter)

        self._color_btns: Dict[str, QPushButton] = {}
        for ck, (cn, _, chex) in reng.COLOR_LABELS.items():
            bc = QPushButton()
            bc.setCheckable(True)
            bc.setFixedSize(17, 17)
            bc.setToolTip(f"Lọc nhãn {cn} (chọn nhiều màu cùng lúc)")
            bc.setStyleSheet(
                f"QPushButton {{ background-color: {chex}; border-radius: 8px; border: 1.5px solid rgba(0,0,0,0.45); padding: 0px; min-height: 0px; }}"
                f"QPushButton:hover {{ border: 2px solid #cbd5e1; }}"
                f"QPushButton:checked {{ border: 2.5px solid #ffffff; }}"
            )
            bc.clicked.connect(lambda checked=False, k=ck: self._toggle_color_level(k, checked))
            self._color_btns[ck] = bc
            cl_lay.addWidget(bc)

        bc_none = QPushButton("∅")
        bc_none.setCheckable(True)
        bc_none.setFixedSize(19, 19)
        bc_none.setToolTip("Lọc ảnh không có nhãn màu")
        bc_none.setStyleSheet(
            "QPushButton { background: transparent; color: #94a3b8; border: 1px solid #334155; border-radius: 9px; padding: 0px; min-height: 0px; font-size: 10px; font-weight: 700; }"
            "QPushButton:hover { border-color: #94a3b8; color: #ffffff; }"
            "QPushButton:checked { background-color: #475569; border: 2px solid #ffffff; color: #ffffff; }"
        )
        bc_none.clicked.connect(lambda checked=False: self._toggle_color_level("none", checked))
        self._color_btns["none"] = bc_none
        cl_lay.addWidget(bc_none)
        fl.addWidget(col_box)

        self.cmb_ftype = QComboBox()
        self.cmb_ftype.setFixedHeight(28)
        self.cmb_ftype.setMinimumWidth(110)
        self.cmb_ftype.addItem("RAW+JPG gộp", "paired")
        self.cmb_ftype.addItem("Tất cả file", "all")
        self.cmb_ftype.addItem("Chỉ RAW", "raw_only")
        self.cmb_ftype.addItem("Chỉ JPG", "jpg_only")
        idx_ft = self.cmb_ftype.findData(self.settings.get("file_view_mode", "paired"))
        if idx_ft >= 0:
            self.cmb_ftype.setCurrentIndex(idx_ft)
        self.cmb_ftype.currentIndexChanged.connect(self._on_file_view_mode_changed)
        fl.addWidget(self.cmb_ftype)

        self.txt_search = QLineEdit()
        self.txt_search.setFixedHeight(28)
        self.txt_search.setPlaceholderText("Tìm tên ảnh...")
        self.txt_search.setMinimumWidth(105)
        self.txt_search.setMaximumWidth(175)
        self.txt_search.textChanged.connect(lambda _: self._apply_filters())
        self.txt_search.returnPressed.connect(self._restore_workspace_focus)
        fl.addWidget(self.txt_search)

        fl.addStretch()

        self.cmb_sort = QComboBox()
        self.cmb_sort.setFixedHeight(28)
        self.cmb_sort.setMinimumWidth(108)
        self.cmb_sort.addItem("Ngày chụp ↑", "date_asc")
        self.cmb_sort.addItem("Ngày chụp ↓", "date_desc")
        self.cmb_sort.addItem("Tên file ↑", "name_asc")
        self.cmb_sort.addItem("Tên file ↓", "name_desc")
        self.cmb_sort.addItem("Độ nét ↓", "sharp_desc")
        self.cmb_sort.currentIndexChanged.connect(lambda _: self._apply_filters())
        fl.addWidget(self.cmb_sort)

        self.sld_size = QSlider(Qt.Orientation.Horizontal)
        self.sld_size.setRange(150, 320)
        self.sld_size.setValue(int(self.settings.get("thumb_size", 200)))
        self.sld_size.setFixedWidth(74)
        self.sld_size.setToolTip("Chỉnh kích thước ô ảnh trong lưới")
        self.sld_size.valueChanged.connect(self._on_thumb_size_changed)
        fl.addWidget(self.sld_size)

        fl.addWidget(_vsep())

        b_cmp = QPushButton(" So sánh")
        b_cmp.setFixedHeight(28)
        b_cmp.setIcon(make_icon("compare", "#cbd5e1", 14))
        b_cmp.setToolTip("So sánh đồng bộ 2–4 ảnh đang chọn (Phím C)")
        b_cmp.clicked.connect(self.toggle_compare_view)
        fl.addWidget(b_cmp)

        self.btn_info = QPushButton(" EXIF")
        self.btn_info.setFixedHeight(28)
        self.btn_info.setIcon(make_icon("info", "#cbd5e1", 14))
        self.btn_info.setCheckable(True)
        self.btn_info.setToolTip("Bật / tắt ngăn thông tin EXIF bên phải (Phím I)")
        self.btn_info.toggled.connect(self._on_info_drawer_toggled)
        fl.addWidget(self.btn_info)

        # ============== MAIN WORKSPACE STACK (0 = Grid/Loupe | 1 = AI Photo Studio) ==============
        self.main_workspace_stack = QStackedWidget()
        grid_ws_page = QWidget()
        grid_ws_lay = QVBoxLayout(grid_ws_page)
        grid_ws_lay.setContentsMargins(0, 0, 0, 0)
        grid_ws_lay.setSpacing(0)
        grid_ws_lay.addWidget(self.address_bar_frame)
        grid_ws_lay.addWidget(fb)

        # ============== MAIN SPLITTER (Resizable Left/Right Sidebars + Double-Click Reset!) ==============
        self.splitter = StudioSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(5)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        self.splitter.handleDoubleClicked.connect(self._on_splitter_handle_dblclick)

        # ---- Left Sidebar (FitWidthScrollArea — 0% Clipping, 0% Text Overlap!) ----
        self.left_sidebar = QFrame()
        self.left_sidebar.setObjectName("LeftSidebar")
        self.left_sidebar.setMinimumWidth(215)
        self.left_sidebar.setMaximumWidth(420)
        ls_outer = QVBoxLayout(self.left_sidebar)
        ls_outer.setContentsMargins(0, 0, 0, 0)
        ls_outer.setSpacing(0)

        self.left_scroll = SidebarFitScrollArea()
        ls_host = QWidget()
        ls_host.setStyleSheet("background: transparent;")
        sl_lay = QVBoxLayout(ls_host)
        sl_lay.setContentsMargins(10, 10, 10, 12)
        sl_lay.setSpacing(7)

        h1 = QHBoxLayout()
        h1.setSpacing(6)
        ic1 = QLabel(); ic1.setPixmap(make_icon("folder_filled", "#3b82f6", 14).pixmap(14, 14))
        l_open = QLabel("THƯ MỤC ĐANG MỞ"); l_open.setObjectName("SectionTitle")
        self.btn_up_dir = QPushButton()
        self.btn_up_dir.setProperty("iconOnly", True)
        self.btn_up_dir.setFixedSize(23, 23)
        self.btn_up_dir.setIcon(make_icon("up_dir", "#94a3b8", 13))
        self.btn_up_dir.setStyleSheet(
            "QPushButton { background-color: rgba(148,163,184,0.08); border: 1px solid #283044; border-radius: 6px; }"
            "QPushButton:hover { background-color: rgba(59,130,246,0.20); border-color: #3b82f6; }"
        )
        self.btn_up_dir.setToolTip("Lên thư mục cha (Alt+↑)")
        self.btn_up_dir.clicked.connect(self._go_parent_folder)
        h1.addWidget(ic1); h1.addWidget(l_open); h1.addStretch(); h1.addWidget(self.btn_up_dir)
        sl_lay.addLayout(h1)

        self.tree_box = QVBoxLayout()
        self.tree_box.setSpacing(2)
        sl_lay.addLayout(self.tree_box)

        div_s1 = QFrame()
        div_s1.setFrameShape(QFrame.Shape.HLine)
        div_s1.setStyleSheet("background-color: #202532; max-height: 1px; border: none; margin: 3px 0;")
        sl_lay.addWidget(div_s1)

        h2 = QHBoxLayout()
        h2.setSpacing(6)
        ic2 = QLabel(); ic2.setPixmap(make_icon("clock", "#94a3b8", 13).pixmap(13, 13))
        l_rec = QLabel("GẦN ĐÂY"); l_rec.setObjectName("SectionTitle")
        h2.addWidget(ic2); h2.addWidget(l_rec); h2.addStretch()
        sl_lay.addLayout(h2)

        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(2)
        sl_lay.addLayout(self.recent_box)

        div_s2 = QFrame()
        div_s2.setFrameShape(QFrame.Shape.HLine)
        div_s2.setStyleSheet("background-color: #202532; max-height: 1px; border: none; margin: 3px 0;")
        sl_lay.addWidget(div_s2)

        h3 = QHBoxLayout()
        h3.setSpacing(6)
        ic3 = QLabel(); ic3.setPixmap(make_icon("drive", "#94a3b8", 13).pixmap(13, 13))
        l_drv = QLabel("Ổ ĐĨA / THẺ NHỚ"); l_drv.setObjectName("SectionTitle")
        b_drv_r = QPushButton()
        b_drv_r.setProperty("iconOnly", True)
        b_drv_r.setFixedSize(22, 22)
        b_drv_r.setIcon(make_icon("refresh", "#94a3b8", 13))
        b_drv_r.setToolTip("Làm mới danh sách ổ đĩa / thẻ nhớ")
        b_drv_r.clicked.connect(self._refresh_sidebar_recent_and_drives)
        h3.addWidget(ic3); h3.addWidget(l_drv); h3.addStretch(); h3.addWidget(b_drv_r)
        sl_lay.addLayout(h3)

        self.drives_box = QVBoxLayout()
        self.drives_box.setSpacing(2)
        sl_lay.addLayout(self.drives_box)

        sl_lay.addStretch()
        self.left_scroll.setWidget(ls_host)
        ls_outer.addWidget(self.left_scroll, 1)

        # ---- Center Stack: 0 = Grid | 1 = Loupe | 2 = Compare ----
        self.center_stack = QStackedWidget()

        self.grid_list = QListWidget()
        self.grid_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid_list.setMovement(QListWidget.Movement.Static)
        self.grid_list.setSpacing(6)
        self.grid_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.card_delegate = StudioPhotoCardDelegate(self, self.grid_list)
        self.grid_list.setItemDelegate(self.card_delegate)
        self.grid_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid_list.customContextMenuRequested.connect(self._show_context_menu)
        self.grid_list.currentRowChanged.connect(self._on_grid_row_changed)
        self.grid_list.itemSelectionChanged.connect(self._update_status_bar)
        self.grid_list.itemDoubleClicked.connect(lambda _: self.open_loupe_view())
        self.grid_list.viewport().installEventFilter(self)

        # Page 1: Full-Screen Ultra-Sharp Loupe View
        loupe_page = QWidget()
        lpl = QVBoxLayout(loupe_page)
        lpl.setContentsMargins(0, 0, 0, 0)
        lpl.setSpacing(0)

        loupe_bar = QFrame()
        loupe_bar.setObjectName("TopToolbar")
        loupe_bar.setFixedHeight(42)
        lbl_lay = QHBoxLayout(loupe_bar)
        lbl_lay.setContentsMargins(12, 5, 12, 5)
        lbl_lay.setSpacing(7)

        b_back = QPushButton(" Quay lại (Esc)")
        b_back.setFixedHeight(30)
        b_back.setIcon(make_icon("back", "#cbd5e1", 14))
        b_back.setToolTip("Quay lại lưới ảnh (Esc)")
        b_back.clicked.connect(self.close_loupe_or_compare)
        self.btn_loupe_back = b_back

        self.btn_v_prev = QPushButton()
        self.btn_v_prev.setProperty("iconOnly", True)
        self.btn_v_prev.setFixedSize(30, 30)
        self.btn_v_prev.setIcon(make_icon("prev", "#e2e8f0", 16))
        self.btn_v_prev.setToolTip("Ảnh trước (←)")
        self.btn_v_prev.clicked.connect(lambda: self.step_photo(-1))
        self.btn_v_prev.setVisible(False)

        self.btn_v_next = QPushButton()
        self.btn_v_next.setProperty("iconOnly", True)
        self.btn_v_next.setFixedSize(30, 30)
        self.btn_v_next.setIcon(make_icon("next", "#e2e8f0", 16))
        self.btn_v_next.setToolTip("Ảnh sau (→)")
        self.btn_v_next.clicked.connect(lambda: self.step_photo(1))
        self.btn_v_next.setVisible(False)

        self.lbl_loupe_title = QLabel("")
        self.lbl_loupe_title.setFont(mono_font(9.0, QFont.Weight.Bold))
        self.lbl_loupe_title.setStyleSheet("background: transparent;")

        self.cmb_loupe_color = QComboBox()
        self.cmb_loupe_color.setFixedHeight(30)
        self.cmb_loupe_color.setFixedWidth(196)
        self.cmb_loupe_color.addItem("Màu Preview + Nét RAW (M)", "camera_match")
        self.cmb_loupe_color.addItem("Preview máy gốc (M)", "embedded")
        self.cmb_loupe_color.addItem("RAW Phẳng cảm biến", "raw_flat")
        ic_l = self.cmb_loupe_color.findData(self.settings.get("raw_color_mode", "camera_match"))
        if ic_l >= 0:
            self.cmb_loupe_color.setCurrentIndex(ic_l)
        self.cmb_loupe_color.currentIndexChanged.connect(self._on_loupe_color_mode_changed)

        self.btn_loupe_hq = QPushButton(" HQ RAW (H)")
        self.btn_loupe_hq.setFixedHeight(30)
        self.btn_loupe_hq.setIcon(make_icon("hq_raw", "#facc15", 15))
        self.btn_loupe_hq.setCheckable(True)
        self.btn_loupe_hq.setToolTip("Bật để luôn tải RAW Full-Res 100% cảm biến (tự động bật HQ khi zoom vào ảnh!) [Phím H]")
        self.btn_loupe_hq.toggled.connect(self._on_loupe_hq_toggled)

        self.btn_loupe_1to1 = QPushButton(" Soi 1:1 (Z)")
        self.btn_loupe_1to1.setFixedHeight(30)
        self.btn_loupe_1to1.setIcon(make_icon("loupe", "#cbd5e1", 14))
        self.btn_loupe_1to1.clicked.connect(lambda: self.loupe_canvas.toggle_1to1())

        self.btn_loupe_peak = QPushButton(" Báo nét (K)")
        self.btn_loupe_peak.setFixedHeight(30)
        self.btn_loupe_peak.setIcon(make_icon("peak", "#86efac", 14))
        self.btn_loupe_peak.setCheckable(True)
        self.btn_loupe_peak.toggled.connect(lambda ch: self.loupe_canvas.set_focus_peaking(ch))

        self.btn_loupe_dev = QPushButton(" Chỉnh sáng (D)")
        self.btn_loupe_dev.setFixedHeight(30)
        self.btn_loupe_dev.setIcon(make_icon("develop", "#38bdf8", 14))
        self.btn_loupe_dev.setCheckable(True)
        self.btn_loupe_dev.setToolTip("Mở bảng chỉnh ánh sáng nhanh kiểu Lightroom (Tone & Presence) [Phím D]")
        self.btn_loupe_dev.clicked.connect(self.toggle_develop_panel)

        self.btn_loupe_crop = QPushButton(" Crop (R)")
        self.btn_loupe_crop.setFixedHeight(30)
        self.btn_loupe_crop.setIcon(make_icon("crop", "#facc15", 14))
        self.btn_loupe_crop.setCheckable(True)
        self.btn_loupe_crop.setToolTip("Mở công cụ Crop & Xoay thẳng ảnh kiểu Lightroom [Phím R]")
        self.btn_loupe_crop.clicked.connect(self.toggle_crop_mode)

        self.btn_loupe_copy_img = QPushButton(" Copy ảnh")
        self.btn_loupe_copy_img.setFixedHeight(30)
        self.btn_loupe_copy_img.setIcon(make_icon("copy", "#38bdf8", 14))
        self.btn_loupe_copy_img.setToolTip("Copy thẳng ảnh hiện tại vào Clipboard để dán vào Zalo / Messenger [Ctrl+C]")
        self.btn_loupe_copy_img.clicked.connect(self.copy_current_image_to_clipboard)

        self.btn_loupe_fs = QPushButton()
        self.btn_loupe_fs.setProperty("iconOnly", True)
        self.btn_loupe_fs.setCheckable(True)
        self.btn_loupe_fs.setFixedSize(30, 30)
        self.btn_loupe_fs.setIcon(make_icon("fullscreen", "#cbd5e1", 15))
        self.btn_loupe_fs.setToolTip("Bật / tắt xem toàn màn hình ẩn thanh tiêu đề (F11)")
        self.btn_loupe_fs.clicked.connect(self.toggle_loupe_fullscreen)

        b_l_exp = QPushButton(" Xuất JPG Nét")
        b_l_exp.setFixedHeight(30)
        b_l_exp.setIcon(make_icon("export", "#090c10", 14))
        b_l_exp.setObjectName("GoldBtn")
        b_l_exp.clicked.connect(lambda: self._run_modal_dialog(dlgs.ExportJpgDialog(self, default_scope="selected", parent=self)))
        self.btn_loupe_exp = b_l_exp

        self.btn_v_open_studio = QPushButton(" Mở Studio đầy đủ")
        self.btn_v_open_studio.setFixedHeight(30)
        self.btn_v_open_studio.setIcon(make_icon("grid_studio", "#ffffff", 14))
        self.btn_v_open_studio.setObjectName("AccentBtn")
        self.btn_v_open_studio.setToolTip("Mở giao diện Studio đầy đủ (lưới ảnh, cây thư mục, lọc AI & xuất hàng loạt)")
        self.btn_v_open_studio.clicked.connect(self.exit_viewer_to_studio)
        self.btn_v_open_studio.setVisible(False)

        lbl_lay.addWidget(b_back)
        lbl_lay.addWidget(self.btn_v_prev)
        lbl_lay.addWidget(self.btn_v_next)
        lbl_lay.addSpacing(6)
        lbl_lay.addWidget(self.lbl_loupe_title, 1)
        lbl_lay.addWidget(self.cmb_loupe_color)
        lbl_lay.addWidget(self.btn_loupe_hq)
        lbl_lay.addWidget(self.btn_loupe_1to1)
        lbl_lay.addWidget(self.btn_loupe_peak)
        lbl_lay.addWidget(self.btn_loupe_dev)
        lbl_lay.addWidget(self.btn_loupe_crop)
        lbl_lay.addWidget(self.btn_loupe_copy_img)
        lbl_lay.addWidget(b_l_exp)
        lbl_lay.addWidget(self.btn_loupe_fs)
        lbl_lay.addWidget(self.btn_v_open_studio)
        lpl.addWidget(loupe_bar)

        self.loupe_canvas = LoupeCanvas(self, sync_peer=False)
        self.loupe_canvas.need_full_res.connect(self._request_full_res_current)
        self.loupe_canvas.request_step.connect(self.step_photo)
        self.loupe_canvas.cropBoxChanged.connect(self._on_canvas_crop_changed)
        lpl.addWidget(self.loupe_canvas, 1)

        # Page 2: Synchronized Compare View
        cmp_page = QWidget()
        cml = QVBoxLayout(cmp_page)
        cml.setContentsMargins(0, 0, 0, 0)
        cml.setSpacing(0)

        cmp_bar = QFrame()
        cmp_bar.setObjectName("TopToolbar")
        cmp_bar.setFixedHeight(42)
        cbl = QHBoxLayout(cmp_bar)
        cbl.setContentsMargins(12, 5, 12, 5)
        b_cback = QPushButton(" Đóng so sánh (Esc / C)")
        b_cback.setFixedHeight(30)
        b_cback.setIcon(make_icon("back", "#cbd5e1", 14))
        b_cback.clicked.connect(self.close_loupe_or_compare)
        l_chint = QLabel("So sánh đồng bộ Zoom & Pan — cuộn chuột hoặc bấm Z để soi 1:1 cùng lúc trên tất cả ảnh")
        l_chint.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
        cbl.addWidget(b_cback)
        cbl.addSpacing(10)
        cbl.addWidget(l_chint, 1)
        cml.addWidget(cmp_bar)

        self.cmp_grid_host = QWidget()
        self.cmp_grid = QGridLayout(self.cmp_grid_host)
        self.cmp_grid.setContentsMargins(4, 4, 4, 4)
        self.cmp_grid.setSpacing(4)
        cml.addWidget(self.cmp_grid_host, 1)

        # Page 3: Welcome / Home Page (shown when all tabs are closed or on fresh launch)
        home_page = QWidget()
        hpl = QVBoxLayout(home_page)
        hpl.setContentsMargins(36, 36, 36, 36)
        hpl.setSpacing(14)
        hpl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        home_card = QFrame()
        home_card.setObjectName("PanelCard")
        home_card.setMaximumWidth(540)
        hcl = QVBoxLayout(home_card)
        hcl.setContentsMargins(32, 28, 32, 26)
        hcl.setSpacing(12)
        hcl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        h_ico = QLabel()
        h_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_ico.setPixmap(make_icon("logo", "#ffffff", 54).pixmap(54, 54))
        h_ico.setStyleSheet("border: none; background: transparent;")
        hcl.addWidget(h_ico)

        h_title = QLabel(f"CNT Pick v{reng.APP_VERSION_STR} — Chu Toàn Foto Studio")
        h_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_title.setStyleSheet("font-size: 16px; font-weight: 800; border: none; background: transparent;")
        hcl.addWidget(h_title)

        h_sub = QLabel(
            "Kéo thả thư mục ảnh RAW/JPG vào đây, dán đường dẫn lên Thanh địa chỉ (Ctrl+L), "
            "hoặc bấm nút bên dưới để mở thư mục ảnh đầu tiên."
        )
        h_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_sub.setWordWrap(True)
        h_sub.setStyleSheet("color: #94a3b8; font-size: 12px; border: none; background: transparent;")
        hcl.addWidget(h_sub)

        h_btns = QHBoxLayout()
        h_btns.setSpacing(10)
        b_h_open = QPushButton(" Mở thư mục ảnh (Ctrl+O)")
        b_h_open.setIcon(make_icon("folder", "#ffffff", 15))
        b_h_open.setObjectName("AccentBtn")
        b_h_open.setFixedHeight(36)
        b_h_open.clicked.connect(self.open_folder)

        b_h_imp = QPushButton(" Nhập từ thẻ nhớ (Ctrl+G)")
        b_h_imp.setIcon(make_icon("import", "#facc15", 15))
        b_h_imp.setFixedHeight(36)
        b_h_imp.clicked.connect(self.open_import_dialog)

        h_btns.addWidget(b_h_open)
        h_btns.addWidget(b_h_imp)
        hcl.addLayout(h_btns)

        h_tip = QLabel("Mẹo v6.5: Ctrl+N mở nhiều tab thư mục · Chuột giữa vào thư mục bên trái mở tab mới · Nháy đúp mép thanh bên để đặt lại độ rộng.")
        h_tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h_tip.setWordWrap(True)
        h_tip.setStyleSheet("color: #64748b; font-size: 10.5px; border: none; background: transparent;")
        hcl.addWidget(h_tip)

        hpl.addWidget(home_card)

        self.center_stack.addWidget(self.grid_list)
        self.center_stack.addWidget(loupe_page)
        self.center_stack.addWidget(cmp_page)
        self.center_stack.addWidget(home_page)
        self.center_stack.setCurrentIndex(3)

        # ---- Collapsible & Resizable Right EXIF Drawer ----
        self.right_drawer = QFrame()
        self.right_drawer.setObjectName("RightDrawer")
        self.right_drawer.setMinimumWidth(210)
        self.right_drawer.setMaximumWidth(460)
        self.right_drawer.setVisible(False)
        rdl = QVBoxLayout(self.right_drawer)
        rdl.setContentsMargins(13, 13, 13, 13)
        rdl.setSpacing(10)

        l_di = QLabel("THÔNG TIN ẢNH & EXIF")
        l_di.setObjectName("SectionTitle")
        rdl.addWidget(l_di)

        self.lbl_exif_drawer = QLabel("Chọn một ảnh để xem thông số EXIF.")
        self.lbl_exif_drawer.setWordWrap(True)
        self.lbl_exif_drawer.setStyleSheet("font-size: 11.5px; line-height: 1.55; background: transparent;")
        rdl.addWidget(self.lbl_exif_drawer)

        l_qa = QLabel("THAO TÁC NHANH")
        l_qa.setObjectName("SectionTitle")
        rdl.addWidget(l_qa)

        b_lr = QPushButton(" Mở bằng Lightroom / C1 (Ctrl+E)")
        b_lr.setIcon(make_icon("lightroom", "#31a8ff", 16))
        b_lr.clicked.connect(lambda: self.open_in_external_editor(photoshop=False))
        b_ps = QPushButton(" Mở bằng Camera Raw / PS (Ctrl+R)")
        b_ps.setIcon(make_icon("photoshop", "#38bdf8", 16))
        b_ps.clicked.connect(lambda: self.open_in_external_editor(photoshop=True))
        b_xmp = QPushButton(" Ghi file .XMP cho ảnh chọn")
        b_xmp.setIcon(make_icon("check", "#4ade80", 14))
        b_xmp.clicked.connect(self.write_xmp_selected)
        for b in (b_lr, b_ps, b_xmp):
            rdl.addWidget(b)
        rdl.addStretch()

        # ---- Collapsible Right Lightroom Quick Develop Panel ----
        self.develop_panel = qdev.QuickDevelopPanel(self)
        self.develop_panel.setVisible(False)
        self.develop_panel.paramsChangedLive.connect(self._on_develop_live_changed)
        self.develop_panel.paramsCommitted.connect(self._on_develop_committed)
        self.develop_panel.cropModeToggled.connect(self._on_develop_crop_tab_toggled)
        self.develop_panel.autoStraightenRequested.connect(self._auto_straighten_current)
        self.develop_panel.aspectChanged.connect(self._on_crop_aspect_changed)
        self.develop_panel.swapOrientationRequested.connect(self._swap_crop_orientation)
        self.develop_panel.constrainToggled.connect(self._on_crop_constrain_toggled)
        self.develop_panel.overlayModeChanged.connect(lambda _: self.loupe_canvas.update())
        self.develop_panel.copyRequested.connect(self.copy_develop_settings)
        self.develop_panel.pasteRequested.connect(self.paste_develop_settings)
        self.develop_panel.beforeAfterToggled.connect(self._on_before_after_toggled)
        self.develop_panel.quickSaveJpgRequested.connect(self.quick_save_current_edited_jpg)
        self.develop_panel.closePanelRequested.connect(self._close_develop_panel)

        self.splitter.addWidget(self.left_sidebar)
        self.splitter.addWidget(self.center_stack)
        self.splitter.addWidget(self.right_drawer)
        self.splitter.addWidget(self.develop_panel)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setStretchFactor(3, 0)
        self.splitter.setSizes([self._left_sidebar_width, 1080, 0, 0])
        QTimer.singleShot(0, self._apply_saved_splitter_sizes)
        grid_ws_lay.addWidget(self.splitter, 1)

        self.main_workspace_stack.addWidget(grid_ws_page)
        outer.addWidget(self.main_workspace_stack, 1)

        # ============== PRECISION TELEMETRY STATUS BAR ==============
        sb = QStatusBar()
        self.status_bar_widget = sb
        sb.setFixedHeight(27)
        self.setStatusBar(sb)
        self.lbl_status_left = QLabel("Sẵn sàng · Kéo thả thư mục ảnh RAW (.ARW, .CR3, .NEF, .RAF, .DNG) để duyệt siêu nét")
        self.lbl_status_left.setFont(mono_font(8.2, QFont.Weight.DemiBold))
        self.lbl_status_right = QLabel(f"Chu Toàn Foto  ·  CNT Pick v{reng.APP_VERSION_STR}")
        self.lbl_status_right.setFont(mono_font(8.0, QFont.Weight.Bold))
        self.lbl_status_right.setStyleSheet("color: #60a5fa; padding-right: 10px;")
        sb.addWidget(self.lbl_status_left, 1)
        sb.addPermanentWidget(self.lbl_status_right)

    # ------------------------------------------------------------------
    # Global Event Filter: Card Clicks + Auto-Blur Search + Bulletproof Keys!
    # ------------------------------------------------------------------

    def _is_typing_in_text_input(self) -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QLineEdit, QTextEdit, QSpinBox))

    def _ensure_ai_cull_workspace(self):
        if self.ai_cull_workspace is None:
            import ai_cull_workspace as acw
            self.ai_cull_workspace = acw.AICullWorkspace(self)
            self.main_workspace_stack.addWidget(self.ai_cull_workspace)
        return self.ai_cull_workspace

    def _is_in_ai_studio(self) -> bool:
        return self.ai_cull_workspace is not None and hasattr(self, "main_workspace_stack") and self.main_workspace_stack.currentIndex() == 1

    def _is_inside_search_box(self, widget) -> bool:
        cur = widget
        while cur is not None:
            if isinstance(cur, (QLineEdit, QTextEdit, QSpinBox)):
                return True
            cur = cur.parentWidget()
        return False

    def eventFilter(self, obj, event):
        etype = event.type()

        # 0. Bulletproof Ctrl+A / Ctrl+D interceptor (prevents Qt QListWidget ambiguous shortcut conflict!)
        if etype in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and self.isActiveWindow():
            if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and not (
                event.modifiers() & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier)
            ):
                k_code = event.key()
                if k_code == Qt.Key.Key_A:
                    if etype == QEvent.Type.ShortcutOverride:
                        event.accept()
                        return True
                    self._shortcut_select_all()
                    return True
                if k_code == Qt.Key.Key_D:
                    if etype == QEvent.Type.ShortcutOverride:
                        event.accept()
                        return True
                    self._shortcut_clear_selection()
                    return True
                if k_code == Qt.Key.Key_C and not self._is_typing_in_text_input():
                    if etype == QEvent.Type.ShortcutOverride:
                        event.accept()
                        return True
                    self.copy_current_image_to_clipboard()
                    return True
                if k_code == Qt.Key.Key_Tab:
                    if etype == QEvent.Type.ShortcutOverride:
                        event.accept()
                        return True
                    self.cycle_tab(1)
                    return True
            if (event.modifiers() & Qt.KeyboardModifier.ControlModifier) and (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                    if etype == QEvent.Type.ShortcutOverride:
                        event.accept()
                        return True
                    self.cycle_tab(-1)
                    return True

        # 1. Direct clicks on Tag Checkbox, AI Keep/Reject Badge & 5 Stars inside Grid Cards
        if obj is self.grid_list.viewport() and etype == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton:
                self.grid_list.setFocus(Qt.FocusReason.MouseFocusReason)
                pos = event.position().toPoint()
                m_idx = self.grid_list.indexAt(pos)
                if m_idx.isValid():
                    rec_idx = m_idx.data(ROLE_ITEM_IDX)
                    v_rect = self.grid_list.visualRect(m_idx).adjusted(4, 4, -4, -4)
                    if isinstance(rec_idx, int) and 0 <= rec_idx < len(self.items) and self.items[rec_idx].ai_analyzed:
                        if self.card_delegate.ai_badge_rect_in(v_rect).contains(pos):
                            self.set_ai_keep_for_indices([rec_idx], bool(self.items[rec_idx].is_ai_reject))
                            return True
                    if self.card_delegate.checkbox_rect_in(v_rect).contains(pos):
                        if isinstance(rec_idx, int) and 0 <= rec_idx < len(self.items):
                            self.items[rec_idx].tagged = not self.items[rec_idx].tagged
                            reng.write_xmp_metadata(self.items[rec_idx])
                            self.grid_list.viewport().update()
                            self._update_status_bar()
                            return True
                    st_rect = self.card_delegate.stars_rect_in(v_rect)
                    if st_rect.contains(pos):
                        star_clicked = max(1, min(5, int((pos.x() - st_rect.left()) / 13) + 1))
                        if isinstance(rec_idx, int) and 0 <= rec_idx < len(self.items):
                            it = self.items[rec_idx]
                            it.rating = 0 if it.rating == star_clicked else star_clicked
                            reng.write_xmp_metadata(it)
                            self.grid_list.viewport().update()
                            self._update_status_bar()
                            return True

        # 2. Any Mouse Press in MainWindow outside txt_search immediately returns focus to photo workspace!
        if etype == QEvent.Type.MouseButtonPress and self.isActiveWindow():
            if QApplication.activePopupWidget() is None and isinstance(obj, QWidget):
                if self.isAncestorOf(obj) and not self._is_inside_search_box(obj):
                    _is_ai_vp = (self.ai_cull_workspace is not None and (obj is self.ai_cull_workspace.det_canvas or obj is self.ai_cull_workspace.grid_view.viewport()))
                    if obj is not self.grid_list.viewport() and obj is not self.loupe_canvas and not _is_ai_vp:
                        QTimer.singleShot(0, self._restore_workspace_focus)

        # 3. Restore focus cleanly whenever MainWindow becomes active (closing dialogs / returning from Explorer)
        if obj is self and etype == QEvent.Type.WindowActivate:
            if not self._is_typing_in_text_input():
                QTimer.singleShot(0, self._restore_workspace_focus)

        # 4. Global Key Guard when MainWindow is active (never gets trapped on buttons/dropdowns/splitters!)
        if etype == QEvent.Type.KeyPress and self.isActiveWindow():
            key = event.key()
            if self._is_typing_in_text_input():
                if key == Qt.Key.Key_Escape:
                    self._restore_workspace_focus()
                    return True
                return super().eventFilter(obj, event)

            if QApplication.activePopupWidget() is not None:
                return super().eventFilter(obj, event)

            if self._is_in_ai_studio():
                if self.ai_cull_workspace.handle_key_shortcut(key):
                    return True
                return super().eventFilter(obj, event)

            cur_p = self.center_stack.currentIndex()
            if cur_p == 1:  # Loupe View
                if not self.loupe_canvas.hasFocus():
                    self.loupe_canvas.setFocus(Qt.FocusReason.OtherFocusReason)
                if key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_PageDown):
                    self.step_photo(1)
                    return True
                if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_PageUp):
                    self.step_photo(-1)
                    return True
            elif cur_p == 2:  # Compare View
                if key in (Qt.Key.Key_Right, Qt.Key.Key_Down):
                    self.step_photo(1)
                    return True
                if key in (Qt.Key.Key_Left, Qt.Key.Key_Up):
                    self.step_photo(-1)
                    return True
            elif cur_p == 0:  # Grid View
                if not self.grid_list.hasFocus():
                    self.grid_list.setFocus(Qt.FocusReason.OtherFocusReason)
                if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                    if self.visible_indices and self.grid_list.currentRow() < 0:
                        self.grid_list.setCurrentRow(0)
                        return True
                    if obj is not self.grid_list:
                        QApplication.sendEvent(self.grid_list, event)
                        return True

        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Full Studio Keyboard Shortcuts
    # ------------------------------------------------------------------

    def _bind_shortcuts(self):
        QShortcut(QKeySequence("Space"), self, self._shortcut_space_loupe)
        QShortcut(QKeySequence("Return"), self, self._shortcut_return_loupe)
        QShortcut(QKeySequence("Escape"), self, self._shortcut_escape)
        QShortcut(QKeySequence("Z"), self, self._shortcut_zoom_1to1)
        QShortcut(QKeySequence("H"), self, self._shortcut_hq_raw)
        QShortcut(QKeySequence("K"), self, self._shortcut_focus_peaking)
        QShortcut(QKeySequence("G"), self, self._shortcut_ai_keep_main)
        QShortcut(QKeySequence("X"), self, self._shortcut_ai_reject_main)
        QShortcut(QKeySequence("M"), self, self.toggle_loupe_color_mode)
        QShortcut(QKeySequence("I"), self, lambda: self.btn_info.toggle() if not self._is_typing_in_text_input() else None)
        QShortcut(QKeySequence("T"), self, self.toggle_tag_selected)
        for s_n in range(6):
            QShortcut(QKeySequence(str(s_n)), self, lambda v=s_n: self.set_rating_selected(v))
        QShortcut(QKeySequence("6"), self, lambda: self.toggle_color_selected("red"))
        QShortcut(QKeySequence("7"), self, lambda: self.toggle_color_selected("yellow"))
        QShortcut(QKeySequence("8"), self, lambda: self.toggle_color_selected("green"))
        QShortcut(QKeySequence("9"), self, lambda: self.toggle_color_selected("blue"))
        QShortcut(QKeySequence("P"), self, lambda: self.toggle_color_selected("purple"))
        QShortcut(QKeySequence("C"), self, self.toggle_compare_view)
        QShortcut(QKeySequence("Delete"), self, self.delete_selected_to_trash)
        QShortcut(QKeySequence("Ctrl+Shift+T"), self, self.select_all_tagged)
        QShortcut(QKeySequence("Ctrl+O"), self, self.open_folder)
        QShortcut(QKeySequence("Ctrl+J"), self, self.open_analyze_dialog)
        QShortcut(QKeySequence("Ctrl+G"), self, self.open_import_dialog)
        QShortcut(QKeySequence("Ctrl+E"), self, lambda: self.open_in_external_editor(photoshop=False))
        QShortcut(QKeySequence("Ctrl+R"), self, lambda: self.open_in_external_editor(photoshop=True))
        QShortcut(QKeySequence("Ctrl+Shift+Y"), self, lambda: self.transfer_selected(move=False))
        QShortcut(QKeySequence("Ctrl+Shift+M"), self, lambda: self.transfer_selected(move=True))
        QShortcut(QKeySequence("Ctrl+Shift+R"), self, self.open_batch_rename_dialog)
        QShortcut(QKeySequence("Ctrl+Shift+O"), self, self.open_multicam_dialog)
        QShortcut(QKeySequence("Ctrl+Shift+L"), self, self.open_client_number_dialog)
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, self.open_export_jpg_dialog)
        QShortcut(QKeySequence("D"), self, self._shortcut_develop_panel)
        QShortcut(QKeySequence("R"), self, self._shortcut_crop_mode)
        QShortcut(QKeySequence("\\"), self, self._shortcut_before_after)
        QShortcut(QKeySequence("Ctrl+Shift+C"), self, self.copy_develop_settings)
        QShortcut(QKeySequence("Ctrl+Shift+V"), self, self.paste_develop_settings)
        QShortcut(QKeySequence("Ctrl+Q"), self, self.force_quit_app)
        QShortcut(QKeySequence("Ctrl+N"), self, self.open_new_tab_dialog)
        QShortcut(QKeySequence("Ctrl+W"), self, self._shortcut_close_current_tab)
        QShortcut(QKeySequence("Ctrl+L"), self, self._focus_address_bar)
        QShortcut(QKeySequence("Alt+Left"), self, lambda: self._navigate_history(-1))
        QShortcut(QKeySequence("Alt+Right"), self, lambda: self._navigate_history(1))
        QShortcut(QKeySequence("Alt+Up"), self, self._go_parent_folder)
        QShortcut(QKeySequence("F11"), self, self.toggle_loupe_fullscreen)

    def _close_viewer_and_return_focus(self):
        src_hwnd = self._quicklook_source_hwnd
        self._quicklook_source_hwnd = 0
        self.close()
        if src_hwnd:
            QTimer.singleShot(35, lambda h=src_hwnd: eql.restore_foreground_window(h))

    def _shortcut_space_loupe(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_Space)
            return
        if self.center_stack.currentIndex() == 1 and self.loupe_canvas.is_crop_mode():
            self.develop_panel.set_active_tab(0)
            self._on_develop_committed()
            return
        if self._viewer_mode:
            self._close_viewer_and_return_focus()
            return
        self.toggle_loupe_view()

    def _shortcut_return_loupe(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_Return)
            return
        if self.center_stack.currentIndex() == 1 and self.loupe_canvas.is_crop_mode():
            self.develop_panel.set_active_tab(0)
            self._on_develop_committed()
            return
        if self._viewer_mode:
            self.exit_viewer_to_studio()
            return
        self.toggle_loupe_view()

    def _shortcut_escape(self):
        if self._is_typing_in_text_input():
            self._restore_workspace_focus()
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_Escape)
            return
        if self.center_stack.currentIndex() == 1 and self.loupe_canvas.is_crop_mode():
            self.develop_panel.set_active_tab(0)
            self._on_develop_committed()
            return
        if self._viewer_mode:
            self._close_viewer_and_return_focus()
            return
        self.close_loupe_or_compare()

    def _shortcut_develop_panel(self):
        if self._is_typing_in_text_input() or self._is_in_ai_studio():
            return
        self.toggle_develop_panel()

    def _shortcut_crop_mode(self):
        if self._is_typing_in_text_input() or self._is_in_ai_studio():
            return
        self.toggle_crop_mode()

    def _shortcut_before_after(self):
        if self._is_typing_in_text_input() or self._is_in_ai_studio():
            return
        if self.center_stack.currentIndex() == 1:
            nxt = not self.loupe_canvas._before_after_peek
            self.develop_panel.set_before_after_checked(nxt)
            self._on_before_after_toggled(nxt)

    def _shortcut_focus_peaking(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_K)
            return
        self.btn_loupe_peak.toggle()

    def _shortcut_hq_raw(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_H)
            return
        if self.center_stack.currentIndex() == 1:
            self.btn_loupe_hq.toggle()

    def _shortcut_ai_keep_main(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_G)
            return
        sel = [i for i in self.get_selected_indices() if self.items[i].ai_analyzed]
        if sel:
            self.set_ai_keep_for_indices(sel, True)

    def _shortcut_ai_reject_main(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_X)
            return
        if self.center_stack.currentIndex() == 1 and self.loupe_canvas.is_crop_mode():
            self._swap_crop_orientation()
            return
        sel = [i for i in self.get_selected_indices() if self.items[i].ai_analyzed]
        if sel:
            self.set_ai_keep_for_indices(sel, False)

    def set_ai_keep_for_indices(self, indices: List[int], keep: bool):
        """Manual Keep/Reject override right from Main Grid — syncs live back into AI Studio & AI Learner!"""
        changed = False
        for idx in indices:
            if 0 <= idx < len(self.items):
                it = self.items[idx]
                it.ai_analyzed = True
                it.ai_decision_keep = bool(keep)
                it.ai_reason_vi = "Bạn chọn Giữ từ Lưới chính" if keep else "Bạn chọn Loại từ Lưới chính"
                changed = True
        if changed and self.ai_cull_workspace is not None:
            self.ai_cull_workspace.sync_manual_override_from_main(indices, keep)
        if changed:
            self.refresh_all_views()

    def _shortcut_select_all(self):
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QTextEdit)):
            fw.selectAll()
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.select_all_in_grid()
            return
        self.grid_list.setFocus(Qt.FocusReason.OtherFocusReason)
        self.grid_list.selectAll()
        self._update_status_bar()

    def _shortcut_clear_selection(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.clear_selection_in_grid()
            return
        self.grid_list.clearSelection()
        self._update_status_bar()

    # ------------------------------------------------------------------
    # Sidebar: Open Folder Tree, Recent Folders, Drives
    # ------------------------------------------------------------------

    def _clear_layout(self, lay):
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

    def _go_parent_folder(self):
        if not self.current_folder:
            return
        parent = os.path.dirname(os.path.abspath(self.current_folder).rstrip("\\/"))
        if parent and os.path.isdir(parent) and os.path.normcase(parent) != os.path.normcase(self.current_folder):
            self.load_folder(parent)
        self._restore_workspace_focus()

    def _refresh_sidebar_tree(self):
        self._clear_layout(self.tree_box)
        if not self.current_folder:
            lb_e = QLabel("Chưa mở thư mục nào")
            lb_e.setStyleSheet("color: #64748b; font-size: 11px; padding: 4px 6px; background: transparent;")
            self.tree_box.addWidget(lb_e)
            if hasattr(self, "btn_up_dir"):
                self.btn_up_dir.setEnabled(False)
            return

        abs_p = os.path.abspath(self.current_folder)
        if hasattr(self, "btn_up_dir"):
            parent = os.path.dirname(abs_p.rstrip("\\/"))
            self.btn_up_dir.setEnabled(bool(parent and os.path.normcase(parent) != os.path.normcase(abs_p)))

        parts = []
        cur = abs_p
        while True:
            head, tail = os.path.split(cur)
            if tail:
                parts.append((tail, cur))
                cur = head
            else:
                if head:
                    parts.append((head.rstrip("\\/"), head))
                break
        parts.reverse()

        acc = self.settings.get("accent", "#3b82f6")
        for depth, (name, full_p) in enumerate(parts[-6:]):
            is_leaf = (os.path.normcase(full_p) == os.path.normcase(abs_p))
            row_w = FolderTreeRow(depth=depth, name=name, full_path=full_p, is_leaf=is_leaf, count=len(self.items), accent=acc)
            row_w.clicked.connect(self.load_folder)
            row_w.clicked_new_tab.connect(self.open_folder_in_new_tab)
            self.tree_box.addWidget(row_w)

    def _refresh_sidebar_recent_and_drives(self):
        self._clear_layout(self.recent_box)
        recents = self.settings.get("recent_folders", [])
        for fp in recents[:6]:
            nm = os.path.basename(fp.rstrip("\\/")) or fp
            parent = os.path.dirname(fp)
            row = RecentFolderRow(nm, parent, fp)
            row.clicked.connect(self.load_folder)
            row.clicked_new_tab.connect(self.open_folder_in_new_tab)
            self.recent_box.addWidget(row)

        self._clear_layout(self.drives_box)
        for root_p, lbl, is_rem in reng.list_system_drives():
            drow = DriveNavRow(lbl, root_p, is_removable=is_rem)
            drow.clicked.connect(lambda rp=root_p: self._open_drive_picker(rp, new_tab=False))
            drow.clicked_new_tab.connect(lambda rp=root_p: self._open_drive_picker(rp, new_tab=True))
            self.drives_box.addWidget(drow)

    def _open_drive_picker(self, drive_root: str, new_tab: bool = False):
        d = QFileDialog.getExistingDirectory(self, f"Chọn thư mục ảnh trong {drive_root}", drive_root)
        if d:
            if new_tab:
                self.open_folder_in_new_tab(d)
            else:
                self.load_folder(d)
        self._restore_workspace_focus()

    # ------------------------------------------------------------------
    # Resizable Left & Right Sidebars (Save Width + Double-Click Reset!)
    # ------------------------------------------------------------------

    def _on_splitter_moved(self, pos: int, index: int):
        sizes = self.splitter.sizes()
        if len(sizes) >= 4:
            if self.left_sidebar.isVisible() and sizes[0] >= 215:
                self._left_sidebar_width = int(sizes[0])
                self.settings["left_sidebar_width"] = self._left_sidebar_width
            if self.right_drawer.isVisible() and sizes[2] >= 210:
                self._right_drawer_width = int(sizes[2])
                self.settings["right_drawer_width"] = self._right_drawer_width

    def _on_splitter_handle_dblclick(self, handle_idx: int):
        sizes = self.splitter.sizes()
        if len(sizes) < 4:
            return
        if handle_idx == 1 and self.left_sidebar.isVisible():
            default_l = 242
            delta = sizes[0] - default_l
            sizes[0] = default_l
            sizes[1] = max(300, sizes[1] + delta)
            self._left_sidebar_width = default_l
            self.settings["left_sidebar_width"] = default_l
            self.splitter.setSizes(sizes)
            self.cfg_mgr.save(self.settings)
            self._update_status_bar(extra="Đã đặt lại độ rộng thanh thư mục trái về mặc định")
        elif handle_idx == 2 and self.right_drawer.isVisible():
            default_r = 272
            delta = sizes[2] - default_r
            sizes[2] = default_r
            sizes[1] = max(300, sizes[1] + delta)
            self._right_drawer_width = default_r
            self.settings["right_drawer_width"] = default_r
            self.splitter.setSizes(sizes)
            self.cfg_mgr.save(self.settings)
            self._update_status_bar(extra="Đã đặt lại độ rộng thanh thông tin phải về mặc định")

    # ------------------------------------------------------------------
    # Chrome-Style Folder Tabs, Address Bar & Back/Forward History
    # ------------------------------------------------------------------

    def _tab_display_label(self, folder: str) -> str:
        nm = os.path.basename(folder.rstrip("\\/")) or folder
        return nm if len(nm) <= 22 else nm[:20] + "…"

    def _add_styled_tab(self, folder: str) -> int:
        idx = self.folder_tab_bar.addTab(self._tab_display_label(folder))
        self.folder_tab_bar.setTabToolTip(idx, folder)
        b_x = QPushButton()
        b_x.setProperty("tabCloseBtn", True)
        b_x.setFixedSize(18, 18)
        b_x.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b_x.setIcon(make_icon("x_close", "#cbd5e1", 10))
        b_x.setIconSize(QSize(10, 10))
        b_x.setToolTip("Đóng tab này (Ctrl+W)")
        b_x.clicked.connect(lambda _=False, btn=b_x: self._close_tab_by_button(btn))
        self.folder_tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide, b_x)
        return idx

    def _close_tab_by_button(self, btn: QPushButton):
        for i in range(self.folder_tab_bar.count()):
            if self.folder_tab_bar.tabButton(i, QTabBar.ButtonPosition.RightSide) is btn:
                self.close_tab(i)
                return

    def _save_current_tab_snapshot(self):
        if 0 <= self._active_tab_idx < len(self._tabs):
            st = self._tabs[self._active_tab_idx]
            st.folder = self.current_folder
            st.items = list(self.items)
            st.ai_metrics_cache = dict(self.ai_metrics_cache)
            if 0 <= self.current_index < len(self.items):
                st.current_stem = self.items[self.current_index].stem
            st.scroll_y = self.grid_list.verticalScrollBar().value()

    def _save_tabs_to_settings(self):
        self.settings["open_tabs"] = [t.folder for t in self._tabs if t.folder and os.path.isdir(t.folder)]
        self.settings["active_tab_index"] = max(0, min(max(0, len(self.settings["open_tabs"]) - 1), self._active_tab_idx))
        self.cfg_mgr.save(self.settings)

    def _update_nav_buttons_and_address(self):
        if hasattr(self, "txt_address"):
            self.txt_address.blockSignals(True)
            self.txt_address.setText(self.current_folder or "")
            self.txt_address.blockSignals(False)
        has_dir = bool(self.current_folder and os.path.isdir(self.current_folder))
        has_parent = False
        if has_dir:
            abs_p = os.path.abspath(self.current_folder)
            par = os.path.dirname(abs_p.rstrip("\\/"))
            has_parent = bool(par and os.path.normcase(par) != os.path.normcase(abs_p))
        if hasattr(self, "btn_nav_up"):
            self.btn_nav_up.setEnabled(has_parent)
        if 0 <= self._active_tab_idx < len(self._tabs):
            st = self._tabs[self._active_tab_idx]
            self.btn_nav_back.setEnabled(len(st.back_history) > 0)
            self.btn_nav_fwd.setEnabled(len(st.forward_history) > 0)
        else:
            if hasattr(self, "btn_nav_back"):
                self.btn_nav_back.setEnabled(False)
            if hasattr(self, "btn_nav_fwd"):
                self.btn_nav_fwd.setEnabled(False)

    def open_new_tab_dialog(self):
        if self._viewer_mode:
            self.exit_viewer_to_studio()
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục mở ở Tab mới", self.current_folder)
        if d:
            self.open_folder_in_new_tab(d)
        self._restore_workspace_focus()

    def open_folder_in_new_tab(self, folder: str, select_file: str = ""):
        if not folder or not os.path.isdir(folder):
            return
        if self._viewer_mode:
            self.exit_viewer_to_studio()
        abs_f = os.path.abspath(folder)
        self._save_current_tab_snapshot()
        new_st = FolderTabState(folder=abs_f)
        self._tabs.append(new_st)
        new_idx = len(self._tabs) - 1

        self._switching_tabs = True
        self._add_styled_tab(abs_f)
        self.folder_tab_bar.setCurrentIndex(new_idx)
        self._active_tab_idx = new_idx
        self._switching_tabs = False

        self.load_folder(abs_f, _from_tab_create=True)
        if select_file:
            self._select_file_in_current_folder(select_file)
        self._save_tabs_to_settings()

    def _on_tab_bar_changed(self, idx: int):
        if self._switching_tabs:
            return
        if self._is_in_ai_studio():
            self.switch_main_workspace(0)
        self.switch_to_tab(idx)

    def switch_to_tab(self, idx: int):
        if idx < 0 or idx >= len(self._tabs) or idx == self._active_tab_idx:
            return
        if self._loupe_in_fullscreen or self.center_stack.currentIndex() in (1, 2):
            self.close_loupe_or_compare()
        self._save_current_tab_snapshot()

        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.cancel()
            self._thumb_worker.wait(80)

        self._switching_tabs = True
        self._active_tab_idx = idx
        if self.folder_tab_bar.currentIndex() != idx:
            self.folder_tab_bar.setCurrentIndex(idx)
        self._switching_tabs = False

        st = self._tabs[idx]
        self._viewer_fast_loaded = False
        self.current_folder = st.folder
        self.setWindowTitle(f"CNT Pick v{reng.APP_VERSION_STR} — {self.current_folder}")
        self.ai_metrics_cache = dict(st.ai_metrics_cache)
        if st.items:
            self.items = list(st.items)
        else:
            fmode = str(self.cmb_ftype.currentData() or "paired")
            self.items = reng.scan_folder_photos(self.current_folder, file_view_mode=fmode)
            st.items = list(self.items)

        self.center_stack.setCurrentIndex(0)
        self._refresh_sidebar_tree()
        self._update_nav_buttons_and_address()
        self._apply_filters(select_first=True)
        if st.current_stem:
            for r_i, item_i in enumerate(self.visible_indices):
                if self.items[item_i].stem == st.current_stem:
                    self.grid_list.setCurrentRow(r_i)
                    break
        if st.scroll_y > 0:
            self.grid_list.verticalScrollBar().setValue(st.scroll_y)
        if any(it.primary_path not in self._thumb_cache for it in self.items):
            self._start_thumb_worker()
        if self.ai_cull_workspace is not None:
            self.ai_cull_workspace.sync_folder_from_main()
        self._save_tabs_to_settings()
        self._restore_workspace_focus()

    def _on_tab_moved(self, from_idx: int, to_idx: int):
        if 0 <= from_idx < len(self._tabs) and 0 <= to_idx < len(self._tabs):
            moved = self._tabs.pop(from_idx)
            self._tabs.insert(to_idx, moved)
            self._active_tab_idx = self.folder_tab_bar.currentIndex()
            self._save_tabs_to_settings()

    def close_tab(self, idx: int):
        if idx < 0 or idx >= len(self._tabs):
            return
        if self._loupe_in_fullscreen or self.center_stack.currentIndex() in (1, 2):
            self.close_loupe_or_compare()
        if idx == self._active_tab_idx:
            self._save_current_tab_snapshot()

        self._switching_tabs = True
        self._tabs.pop(idx)
        self.folder_tab_bar.removeTab(idx)
        self._switching_tabs = False

        if not self._tabs:
            if self._thumb_worker and self._thumb_worker.isRunning():
                self._thumb_worker.cancel()
                self._thumb_worker.wait(80)
            self._active_tab_idx = -1
            self.current_folder = ""
            self.items = []
            self.visible_indices = []
            self.current_index = -1
            self.ai_metrics_cache.clear()
            self.grid_list.clear()
            self.setWindowTitle(f"CNT Pick v{reng.APP_VERSION_STR} — Duyệt RAW Siêu Nét & Lọc Ảnh AI")
            self.center_stack.setCurrentIndex(3)
            self._refresh_sidebar_tree()
            self._update_nav_buttons_and_address()
            self._update_status_bar()
            self._save_tabs_to_settings()
            return

        new_idx = min(idx, len(self._tabs) - 1)
        self._active_tab_idx = -1
        self.switch_to_tab(new_idx)

    def _shortcut_close_current_tab(self):
        if self._is_typing_in_text_input() or self._viewer_mode or self._is_in_ai_studio():
            return
        if 0 <= self._active_tab_idx < len(self._tabs):
            self.close_tab(self._active_tab_idx)

    def cycle_tab(self, delta: int):
        if self._viewer_mode or self._is_in_ai_studio() or len(self._tabs) < 2:
            return
        nxt = (self._active_tab_idx + delta) % len(self._tabs)
        self.switch_to_tab(nxt)

    def _focus_address_bar(self):
        if self._viewer_mode or self._is_in_ai_studio():
            return
        if self.center_stack.currentIndex() in (1, 2):
            self.close_loupe_or_compare()
        self.txt_address.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.txt_address.selectAll()

    def _revert_address_and_focus(self):
        self.txt_address.setText(self.current_folder or "")
        self._restore_workspace_focus()

    def _select_file_in_current_folder(self, file_path: str):
        norm_p = os.path.normcase(os.path.abspath(file_path))
        stem_p = os.path.splitext(os.path.basename(file_path))[0].lower()
        for row, idx in enumerate(self.visible_indices):
            it = self.items[idx]
            if norm_p in (os.path.normcase(it.primary_path), os.path.normcase(it.raw_path), os.path.normcase(it.jpg_path)) or it.stem.lower() == stem_p:
                self.grid_list.setCurrentRow(row)
                cur_it = self.grid_list.item(row)
                if cur_it is not None:
                    self.grid_list.scrollToItem(cur_it, QAbstractItemView.ScrollHint.PositionAtCenter)
                break

    def _on_address_submitted(self, raw_text: str, new_tab: bool = False):
        cleaned = (raw_text or "").strip().strip('"').strip("'").strip()
        if not cleaned:
            self._revert_address_and_focus()
            return
        cleaned = os.path.expandvars(os.path.expanduser(cleaned))
        target_file = ""
        if os.path.isfile(cleaned):
            target_file = os.path.abspath(cleaned)
            target_dir = os.path.dirname(target_file)
        elif os.path.isdir(cleaned):
            target_dir = os.path.abspath(cleaned)
        else:
            QMessageBox.warning(self, "Không tìm thấy thư mục", f"Đường dẫn không tồn tại:\n{cleaned}")
            self.txt_address.setFocus()
            self.txt_address.selectAll()
            return

        if new_tab or not self._tabs:
            self.open_folder_in_new_tab(target_dir, select_file=target_file)
        else:
            self.load_folder(target_dir)
            if target_file:
                self._select_file_in_current_folder(target_file)
        self._restore_workspace_focus()

    def _navigate_history(self, delta: int):
        if self._viewer_mode or self._is_in_ai_studio():
            return
        if not (0 <= self._active_tab_idx < len(self._tabs)):
            return
        st = self._tabs[self._active_tab_idx]
        if delta < 0:
            while st.back_history:
                prev_dir = st.back_history.pop()
                if os.path.isdir(prev_dir):
                    if self.current_folder:
                        st.forward_history.append(self.current_folder)
                    self.load_folder(prev_dir, _record_history=False)
                    return
        else:
            while st.forward_history:
                nxt_dir = st.forward_history.pop()
                if os.path.isdir(nxt_dir):
                    if self.current_folder:
                        st.back_history.append(self.current_folder)
                    self.load_folder(nxt_dir, _record_history=False)
                    return
        self._update_nav_buttons_and_address()

    def _restore_saved_tabs(self):
        if self._viewer_mode or self._tabs:
            return
        saved = [p for p in (self.settings.get("open_tabs") or []) if isinstance(p, str) and os.path.isdir(p)]
        if not saved:
            self.center_stack.setCurrentIndex(3)
            self._update_nav_buttons_and_address()
            return
        act_idx = int(self.settings.get("active_tab_index", 0))
        act_idx = max(0, min(len(saved) - 1, act_idx))

        self._switching_tabs = True
        for i, fp in enumerate(saved):
            abs_p = os.path.abspath(fp)
            self._tabs.append(FolderTabState(folder=abs_p))
            self._add_styled_tab(abs_p)
        self._active_tab_idx = -1
        self._switching_tabs = False
        self.switch_to_tab(act_idx)

    # ------------------------------------------------------------------
    # Multi-Select Star & Color Filter Helpers (Photo Mechanic / Bridge Style)
    # ------------------------------------------------------------------

    def _on_star_filter_toggled(self):
        if self.chk_star_filter.isChecked() and not self._selected_stars:
            self._selected_stars = {1, 2, 3, 4, 5}
            for v, b in self._star_btns.items():
                b.blockSignals(True)
                b.setChecked(v in self._selected_stars)
                b.blockSignals(False)
        self._apply_filters()
        self._restore_workspace_focus()

    def _toggle_star_level(self, val: int, checked: bool):
        if checked:
            self._selected_stars.add(val)
            if not self.chk_star_filter.isChecked():
                self.chk_star_filter.blockSignals(True)
                self.chk_star_filter.setChecked(True)
                self.chk_star_filter.blockSignals(False)
        else:
            self._selected_stars.discard(val)
            if not self._selected_stars and self.chk_star_filter.isChecked():
                self.chk_star_filter.blockSignals(True)
                self.chk_star_filter.setChecked(False)
                self.chk_star_filter.blockSignals(False)
        self._apply_filters()
        self._restore_workspace_focus()

    def _on_color_filter_toggled(self):
        if self.chk_color_filter.isChecked() and not self._selected_colors:
            self._selected_colors = set(reng.COLOR_LABELS.keys())
            for k, b in self._color_btns.items():
                b.blockSignals(True)
                b.setChecked(k in self._selected_colors)
                b.blockSignals(False)
        self._apply_filters()
        self._restore_workspace_focus()

    def _toggle_color_level(self, key: str, checked: bool):
        if checked:
            self._selected_colors.add(key)
            if not self.chk_color_filter.isChecked():
                self.chk_color_filter.blockSignals(True)
                self.chk_color_filter.setChecked(True)
                self.chk_color_filter.blockSignals(False)
        else:
            self._selected_colors.discard(key)
            if not self._selected_colors and self.chk_color_filter.isChecked():
                self.chk_color_filter.blockSignals(True)
                self.chk_color_filter.setChecked(False)
                self.chk_color_filter.blockSignals(False)
        self._apply_filters()
        self._restore_workspace_focus()

    # ------------------------------------------------------------------
    # Folder Loading, Filtering & Sorting
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            p = url.toLocalFile()
            if os.path.isdir(p):
                if self._viewer_mode:
                    self.exit_viewer_to_studio(load_folder_override=p)
                else:
                    self.load_folder(p)
                return
            if os.path.isfile(p):
                if self._viewer_mode:
                    self.open_photo_in_viewer(p)
                else:
                    self.load_folder(os.path.dirname(p))
                return

    def open_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục ảnh RAW / JPG", self.current_folder)
        if d:
            self.load_folder(d)
        self._restore_workspace_focus()

    def reload_current_folder(self):
        if self.current_folder and os.path.isdir(self.current_folder):
            self.load_folder(self.current_folder)
        self._restore_workspace_focus()

    def load_folder(self, folder: str, _record_history: bool = True, _from_tab_create: bool = False):
        if not folder or not os.path.isdir(folder):
            return
        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.cancel()
            self._thumb_worker.wait(120)

        abs_f = os.path.abspath(folder)
        prev_folder = self.current_folder

        if not self._tabs:
            self._switching_tabs = True
            self._tabs.append(FolderTabState(folder=abs_f))
            self._add_styled_tab(abs_f)
            self.folder_tab_bar.setCurrentIndex(0)
            self._active_tab_idx = 0
            self._switching_tabs = False
        elif 0 <= self._active_tab_idx < len(self._tabs):
            st = self._tabs[self._active_tab_idx]
            if _record_history and (not _from_tab_create) and prev_folder and os.path.normcase(prev_folder) != os.path.normcase(abs_f):
                st.back_history.append(prev_folder)
                if len(st.back_history) > 40:
                    st.back_history = st.back_history[-40:]
                st.forward_history.clear()
            st.folder = abs_f
            self.folder_tab_bar.setTabText(self._active_tab_idx, self._tab_display_label(abs_f))
            self.folder_tab_bar.setTabToolTip(self._active_tab_idx, abs_f)

        self._viewer_fast_loaded = False
        self.current_folder = abs_f
        self.setWindowTitle(f"CNT Pick v{reng.APP_VERSION_STR} — {self.current_folder}")
        self.settings["recent_folders"] = self.cfg_mgr.push_recent_folder(self.current_folder)
        self.raw_decoder.clear_cache()
        if len(self._thumb_cache) > 1800:
            self._thumb_cache.clear()
        self.ai_metrics_cache.clear()

        fmode = str(self.cmb_ftype.currentData() or "paired")
        self.items = reng.scan_folder_photos(self.current_folder, file_view_mode=fmode)
        if 0 <= self._active_tab_idx < len(self._tabs):
            self._tabs[self._active_tab_idx].items = list(self.items)
            self._tabs[self._active_tab_idx].ai_metrics_cache = {}
        self.center_stack.setCurrentIndex(0)

        self._refresh_sidebar_tree()
        self._refresh_sidebar_recent_and_drives()
        self._update_nav_buttons_and_address()
        self._apply_filters(select_first=True)
        self._start_thumb_worker()
        if self.ai_cull_workspace is not None:
            self.ai_cull_workspace.sync_folder_from_main()
        if not _from_tab_create:
            self._save_tabs_to_settings()
        self._restore_workspace_focus()

    def _on_file_view_mode_changed(self):
        self.settings["file_view_mode"] = str(self.cmb_ftype.currentData() or "paired")
        self.cfg_mgr.save(self.settings)
        if self.current_folder:
            self.reload_current_folder()

    def _start_thumb_worker(self):
        if not self.items:
            return
        self._thumb_worker = ThumbAndExifWorker(self.items, max_edge=360, max_workers=6)
        self._thumb_worker.thumb_ready.connect(self._on_thumb_ready)
        self._thumb_worker.exif_progress.connect(self._on_exif_prog)
        self._thumb_worker.start()

    def _on_thumb_ready(self, path: str, qimg: QImage):
        self._thumb_cache[path] = QPixmap.fromImage(qimg)
        self.grid_list.viewport().update()
        if self.ai_cull_workspace is not None:
            self.ai_cull_workspace.on_thumb_updated()

    def _on_exif_prog(self, done: int, total: int):
        if done < total:
            self._update_status_bar(extra=f"Đang đọc EXIF {done}/{total}...")
        else:
            self._update_status_bar()

    def get_thumb(self, path: str) -> Optional[QPixmap]:
        return self._thumb_cache.get(path)

    def _on_thumb_size_changed(self, val: int):
        self.settings["thumb_size"] = val
        self.grid_list.doItemsLayout()

    def _set_tag_filter(self, key: str):
        self._tag_filter = key
        self._apply_filters()
        self._restore_workspace_focus()

    def apply_ai_filter(self, ai_key: str):
        idx = self.cmb_ai.findData(ai_key)
        if idx >= 0:
            self.cmb_ai.setCurrentIndex(idx)
        self._apply_filters(select_first=True)
        self._restore_workspace_focus()

    def _apply_filters(self, select_first: bool = False, target_row: Optional[int] = None, preserve_scroll: bool = False):
        prev = self.current_index
        ai_f = str(self.cmb_ai.currentData() or "all")
        star_on = bool(self.chk_star_filter.isChecked() and self._selected_stars)
        color_on = bool(self.chk_color_filter.isChecked() and self._selected_colors)
        q = self.txt_search.text().strip().lower()
        sort_k = str(self.cmb_sort.currentData() or "date_asc")

        matched = []
        for i, it in enumerate(self.items):
            if self._tag_filter == "tagged" and not it.tagged:
                continue
            if self._tag_filter == "untagged" and it.tagged:
                continue
            if ai_f == "ai_pass" and (not it.ai_analyzed or it.is_ai_reject):
                continue
            if ai_f == "ai_reject" and not it.is_ai_reject:
                continue
            if ai_f == "ai_best" and not it.is_best_in_group:
                continue
            if ai_f == "ai_dup" and it.dup_group_id < 0:
                continue
            if ai_f == "ai_blur" and not it.is_blurry:
                continue
            if ai_f == "ai_exp" and not it.exposure_issue:
                continue
            if ai_f == "ai_blink" and not it.is_blink:
                continue
            if star_on and (it.rating not in self._selected_stars):
                continue
            if color_on:
                c_key = it.color_label if it.color_label else "none"
                if c_key not in self._selected_colors:
                    continue
            if q and q not in it.display_name.lower():
                continue
            matched.append(i)

        if sort_k == "date_asc":
            matched.sort(key=lambda i: (self.items[i].capture_ts, self.items[i].display_name))
        elif sort_k == "date_desc":
            matched.sort(key=lambda i: (-self.items[i].capture_ts, self.items[i].display_name))
        elif sort_k == "name_asc":
            matched.sort(key=lambda i: self.items[i].display_name.lower())
        elif sort_k == "name_desc":
            matched.sort(key=lambda i: self.items[i].display_name.lower(), reverse=True)
        elif sort_k == "sharp_desc":
            matched.sort(key=lambda i: -self.items[i].sharpness_score)

        vscroll = self.grid_list.verticalScrollBar().value() if preserve_scroll else 0
        self.grid_list.blockSignals(True)
        self.grid_list.clear()
        self.visible_indices = matched
        for idx in matched:
            li = QListWidgetItem()
            li.setData(ROLE_ITEM_IDX, idx)
            self.grid_list.addItem(li)
        self.grid_list.blockSignals(False)

        if matched:
            if target_row is not None:
                row = max(0, min(len(matched) - 1, int(target_row)))
            elif not select_first and prev in matched:
                row = matched.index(prev)
            else:
                row = 0
            self.grid_list.setCurrentRow(row)
            if preserve_scroll:
                self.grid_list.verticalScrollBar().setValue(vscroll)
                cur_it = self.grid_list.item(row)
                if cur_it is not None:
                    self.grid_list.scrollToItem(cur_it, QAbstractItemView.ScrollHint.EnsureVisible)
            self._on_grid_row_changed(row)
        else:
            self.current_index = -1
            if not self._tabs and not self.current_folder:
                self.center_stack.setCurrentIndex(3)
            elif self.center_stack.currentIndex() in (1, 2):
                self.close_loupe_or_compare()
        self._update_status_bar()

    def refresh_all_views(self):
        self.grid_list.viewport().update()
        self.loupe_canvas.update()
        self._update_status_bar()

    def get_selected_indices(self) -> List[int]:
        rows = sorted({idx.row() for idx in self.grid_list.selectedIndexes()})
        res = [self.visible_indices[r] for r in rows if 0 <= r < len(self.visible_indices)]
        if not res and 0 <= self.current_index < len(self.items):
            res = [self.current_index]
        return res

    def select_item_indices(self, target_indices: List[int]):
        tset = set(target_indices)
        self.grid_list.clearSelection()
        first_row = -1
        for row, idx in enumerate(self.visible_indices):
            if idx in tset:
                self.grid_list.item(row).setSelected(True)
                if first_row < 0:
                    first_row = row
        if first_row >= 0:
            self.grid_list.scrollToItem(self.grid_list.item(first_row))
        self._update_status_bar()
        self._restore_workspace_focus()

    def select_all_tagged(self):
        self.select_item_indices([i for i, x in enumerate(self.items) if x.tagged])

    def _on_grid_row_changed(self, row: int):
        if row < 0 or row >= len(self.visible_indices):
            return
        self.current_index = self.visible_indices[row]
        it = self.items[self.current_index]
        if self.right_drawer.isVisible():
            self._update_exif_drawer(it)
        if self.center_stack.currentIndex() == 1:
            self._load_loupe_for_index(self.current_index, reset_view=True)
        self._update_status_bar()

    def _update_exif_drawer(self, it: reng.PhotoItem):
        info = reng.inspect_photo_details(it)
        if it.ai_analyzed:
            dec_lbl = "✕ LOẠI" if it.is_ai_reject else "✓ GIỮ"
            rs_tail = f" ({it.ai_reason_vi})" if it.ai_reason_vi else ""
            ai_s = f"• AI: <b>{dec_lbl}</b>{rs_tail}<br>• Độ nét mắt/mặt: {it.sharpness_score:.1f}"
        else:
            ai_s = "• AI: Chưa phân tích (Ctrl+J)"
        col_nm = reng.COLOR_LABELS[it.color_label][0] if it.color_label in reng.COLOR_LABELS else "Không"
        self.lbl_exif_drawer.setText(
            f"<b>{info['filename']}</b><br>"
            f"• Dung lượng: {info['size_mb']}<br>"
            f"• Máy ảnh: {info['camera']}<br>"
            f"• Ống kính: {info['lens']}<br>"
            f"• Thông số: {info['settings']}<br>"
            f"• Ngày chụp: {info['date']}<br>"
            f"• Tag: {'Có' if it.tagged else 'Không'} · Sao: {it.rating}★ · Nhãn: {col_nm}<br>"
            f"{ai_s}"
        )

    def _update_status_bar(self, extra: str = ""):
        tot = len(self.items)
        n_vis = len(self.visible_indices)
        n_sel = len(self.get_selected_indices()) if self.items else 0
        n_tag = sum(1 for x in self.items if x.tagged)
        cur_pos = (self.visible_indices.index(self.current_index) + 1) if (self.current_index in self.visible_indices) else 0
        pos_txt = f"{cur_pos}/{n_vis}" if n_vis == tot else f"{cur_pos}/{n_vis} (tổng {tot})"
        tail = f"  ·  {extra}" if extra else ""
        self.lbl_status_left.setText(f"{pos_txt} ảnh  ·  {n_sel} đã chọn  ·  {n_tag} đã tag{tail}")

    # ------------------------------------------------------------------
    # Ultra-Sharp 3-Tier Loupe & Synchronized 2–4 Photo Compare View
    # ------------------------------------------------------------------

    def _cur_raw_decode_params(self) -> Tuple[str, str, float, float, bool]:
        m = self.settings.get("raw_quality_mode", "smart")
        cm = str(self.settings.get("raw_color_mode", "camera_match"))
        manual_hq = bool(hasattr(self, "btn_loupe_hq") and self.btn_loupe_hq.isChecked())
        if manual_hq:
            tier = "full_raw"
            if cm == "embedded":
                cm = "camera_match"
        elif cm == "embedded" or m == "embedded_only":
            tier = "embedded"
        elif m == "always_full":
            tier = "full_raw"
        else:
            tier = "half_raw"
        sharp = float(self.settings.get("raw_sharpen_pct", 34)) / 100.0
        contrast = 0.08 if self.settings.get("raw_contrast_polish", True) else 0.0
        prefer_jpg = bool(self.settings.get("prefer_paired_jpg", True))
        return tier, cm, sharp, contrast, prefer_jpg

    def _on_loupe_hq_toggled(self, on: bool):
        if self.center_stack.currentIndex() == 1 and 0 <= self.current_index < len(self.items):
            if on:
                self._request_full_res_current(auto_triggered=False)
            else:
                self._load_loupe_for_index(self.current_index, reset_view=False)
        self._restore_workspace_focus()

    def _on_loupe_color_mode_changed(self):
        cm = str(self.cmb_loupe_color.currentData() or "camera_match")
        self.settings["raw_color_mode"] = cm
        self.cfg_mgr.save(self.settings)
        if self.center_stack.currentIndex() == 1 and 0 <= self.current_index < len(self.items):
            self._load_loupe_for_index(self.current_index, reset_view=False)
        self._restore_workspace_focus()

    def toggle_loupe_color_mode(self):
        if self._is_typing_in_text_input() or self.center_stack.currentIndex() != 1:
            return
        cur = str(self.cmb_loupe_color.currentData() or "camera_match")
        nxt = "embedded" if cur != "embedded" else "camera_match"
        idx = self.cmb_loupe_color.findData(nxt)
        if idx >= 0:
            self.cmb_loupe_color.setCurrentIndex(idx)

    def toggle_loupe_view(self):
        if self._viewer_mode:
            self.exit_viewer_to_studio()
            return
        if self.center_stack.currentIndex() == 1:
            self.close_loupe_or_compare()
        else:
            self.open_loupe_view()

    def _enter_loupe_fullscreen(self):
        if self._loupe_in_fullscreen:
            return
        self._pre_loupe_was_maximized = self.isMaximized()
        self._loupe_in_fullscreen = True
        if not self._viewer_mode:
            self.top_toolbar.setVisible(False)
            self.tab_bar_frame.setVisible(False)
            self.address_bar_frame.setVisible(False)
            self.filter_bar.setVisible(False)
            self.left_sidebar.setVisible(False)
            self.status_bar_widget.setVisible(False)
        self.btn_loupe_fs.blockSignals(True)
        self.btn_loupe_fs.setChecked(True)
        self.btn_loupe_fs.blockSignals(False)
        self.showFullScreen()

    def _exit_loupe_fullscreen(self):
        if not self._loupe_in_fullscreen:
            return
        self._loupe_in_fullscreen = False
        self.btn_loupe_fs.blockSignals(True)
        self.btn_loupe_fs.setChecked(False)
        self.btn_loupe_fs.blockSignals(False)
        if self._pre_loupe_was_maximized:
            self.showMaximized()
        else:
            self.showNormal()
        if not self._viewer_mode:
            self.top_toolbar.setVisible(True)
            self.tab_bar_frame.setVisible(True)
            self.address_bar_frame.setVisible(True)
            self.filter_bar.setVisible(True)
            self.left_sidebar.setVisible(True)
            self.status_bar_widget.setVisible(True)
            self._apply_saved_splitter_sizes()

    def toggle_loupe_fullscreen(self):
        if self.center_stack.currentIndex() != 1:
            return
        if self._loupe_in_fullscreen:
            self._exit_loupe_fullscreen()
        else:
            self._enter_loupe_fullscreen()
        self._restore_workspace_focus()

    def _apply_saved_splitter_sizes(self):
        sizes = self.splitter.sizes()
        if len(sizes) >= 4:
            lw = self._left_sidebar_width if self.left_sidebar.isVisible() else 0
            rw = self._right_drawer_width if self.right_drawer.isVisible() else 0
            dw = sizes[3] if self.develop_panel.isVisible() else 0
            cw = max(320, self.width() - lw - rw - dw - 16)
            self.splitter.setSizes([lw, cw, rw, dw])

    def open_loupe_view(self):
        if self.current_index < 0 or self.current_index >= len(self.items):
            return
        self.center_stack.setCurrentIndex(1)
        if (not self._viewer_mode) and bool(self.settings.get("loupe_fullscreen", True)):
            self._enter_loupe_fullscreen()
        self._load_loupe_for_index(self.current_index, reset_view=True)
        self._restore_workspace_focus()

    def close_loupe_or_compare(self):
        if self._loupe_in_fullscreen:
            self._exit_loupe_fullscreen()
        if self.center_stack.currentIndex() in (1, 2):
            if self.loupe_canvas.is_crop_mode():
                self.loupe_canvas.set_crop_mode(False)
                self.btn_loupe_crop.setChecked(False)
            if self.develop_panel.isVisible():
                self.develop_panel.setVisible(False)
                self.btn_loupe_dev.setChecked(False)
            self.center_stack.setCurrentIndex(0 if (self._tabs or self.current_folder) else 3)
            self._restore_workspace_focus()

    def _shortcut_zoom_1to1(self):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_Z)
            return
        if self.center_stack.currentIndex() == 1:
            self.loupe_canvas.toggle_1to1()
        elif self.center_stack.currentIndex() == 2 and self._compare_canvases:
            self._compare_canvases[0].toggle_1to1()

    def _sync_viewer_toolbar_for_item(self, it: reng.PhotoItem):
        if self._viewer_mode:
            pos_i = (self.visible_indices.index(self.current_index) + 1) if self.current_index in self.visible_indices else 1
            tot_n = max(1, len(self.visible_indices))
            self.lbl_loupe_title.setText(f"{pos_i}/{tot_n}  ·  {it.display_name}  ({it.badge_type} · {it.file_size_mb:.1f} MB)")
            self.setWindowTitle(f"{it.display_name} ({pos_i}/{tot_n}) — CNT Pick Viewer")
            self.cmb_loupe_color.setVisible(bool(it.is_raw))
            self.btn_loupe_hq.setVisible(bool(it.is_raw))
            self.btn_v_prev.setEnabled(pos_i > 1)
            self.btn_v_next.setEnabled(pos_i < tot_n)
        else:
            self.lbl_loupe_title.setText(f"{it.display_name}  ({it.badge_type} · {it.file_size_mb:.1f} MB)")
            self.cmb_loupe_color.setVisible(True)
            self.btn_loupe_hq.setVisible(True)

    def _load_loupe_for_index(self, idx: int, reset_view: bool = True):
        it = self.items[idx]
        reng.ensure_item_xmp_loaded(it)
        self._sync_viewer_toolbar_for_item(it)
        if self.develop_panel.isVisible():
            self._sync_develop_panel_for_item(it)
        tier, cm, sharp, contrast, prefer_jpg = self._cur_raw_decode_params()

        is_std_fast = (not it.is_raw) or (prefer_jpg and bool(it.jpg_path) and os.path.isfile(it.jpg_path))
        eff_tier = ("half_raw" if tier == "embedded" else tier) if is_std_fast else tier
        eff_cm = ("embedded" if is_std_fast else cm)

        cached_full = self.raw_decoder.get_cached(it.primary_path, "full_raw", eff_cm)
        cached_best = cached_full if (cached_full and eff_tier != "embedded") else self.raw_decoder.get_cached(it.primary_path, eff_tier, eff_cm)
        if cached_best is not None:
            qi, lbl, _, _ = cached_best
            self.loupe_canvas.set_photo(it, qi, lbl, upgrading=False, reset_view=reset_view)
        elif is_std_fast:
            # Single-pass ultra-fast QImageReader decode (~30-60ms, zero double-decoding!)
            pm_th = self.get_thumb(it.primary_path)
            if pm_th is not None and not pm_th.isNull():
                self.loupe_canvas.set_photo(it, pm_th.toImage(), "Đang đọc ảnh...", upgrading=True, reset_view=reset_view)
            self.raw_decoder.request(it, eff_tier, eff_cm, priority=0, sharpen=sharp, contrast=contrast, prefer_jpg=prefer_jpg)
        else:
            cached_emb = self.raw_decoder.get_cached(it.primary_path, "embedded", "embedded")
            if cached_emb is not None:
                qi, lbl, _, _ = cached_emb
                self.loupe_canvas.set_photo(it, qi, lbl, upgrading=(tier != "embedded"), reset_view=reset_view)
            else:
                pm_th = self.get_thumb(it.primary_path)
                if pm_th is not None and not pm_th.isNull():
                    self.loupe_canvas.set_photo(it, pm_th.toImage(), "Đang đọc ảnh...", upgrading=True, reset_view=reset_view)
                self.raw_decoder.request(it, "embedded", "embedded", priority=0, sharpen=sharp, contrast=contrast, prefer_jpg=prefer_jpg)
            if tier != "embedded":
                self.raw_decoder.request(it, tier, cm, priority=1, sharpen=sharp, contrast=contrast, prefer_jpg=prefer_jpg)

        # Bidirectional prefetch (+1, -1, +2, -2, +3) so Left/Right stepping is ~0ms!
        if idx in self.visible_indices:
            row = self.visible_indices.index(idx)
            for prio, off in enumerate((1, -1, 2, -2, 3), start=2):
                r2 = row + off
                if 0 <= r2 < len(self.visible_indices):
                    it2 = self.items[self.visible_indices[r2]]
                    is_std2 = (not it2.is_raw) or (prefer_jpg and bool(it2.jpg_path) and os.path.isfile(it2.jpg_path))
                    pf_tier = "half_raw" if is_std2 else ("embedded" if tier == "embedded" else "half_raw")
                    pf_cm = "embedded" if (is_std2 or tier == "embedded") else cm
                    self.raw_decoder.request(it2, pf_tier, pf_cm, priority=prio, sharpen=sharp, contrast=contrast, prefer_jpg=prefer_jpg)

    def _request_full_res_current(self, auto_triggered: bool = True):
        """Auto-HQ RAW / Full-Res JPG on Zoom (works even when HQ toggle is OFF or embedded_only is selected!)."""
        if 0 <= self.current_index < len(self.items):
            _, cm, sharp, contrast, prefer_jpg = self._cur_raw_decode_params()
            it = self.items[self.current_index]
            is_std_only = (not it.is_raw)
            hq_cm = "embedded" if is_std_only else ("camera_match" if cm == "embedded" else cm)
            cached_f = self.raw_decoder.get_cached(it.primary_path, "full_raw", hq_cm)
            if cached_f is not None:
                prefix = "JPG Gốc" if is_std_only else ("★ Tự động HQ RAW" if (auto_triggered and not self.btn_loupe_hq.isChecked()) else "★ HQ RAW")
                self.loupe_canvas.set_photo(it, cached_f[0], f"{prefix} ({cached_f[2]}×{cached_f[3]})", upgrading=False, reset_view=False)
                return
            self.loupe_canvas._upgrading = True
            self.loupe_canvas.update()
            self.raw_decoder.request(it, "full_raw", hq_cm, priority=0, sharpen=sharp, contrast=contrast, prefer_jpg=is_std_only)

    def _on_raw_decode_failed(self, path: str, tier: str, cm: str):
        if self.center_stack.currentIndex() == 1 and 0 <= self.current_index < len(self.items):
            if self.items[self.current_index].primary_path == path:
                self.loupe_canvas._upgrading = False
                self.loupe_canvas.update()

    def _on_raw_decoded(self, path: str, tier: str, cm: str, qi: QImage, label: str, w: int, h: int, ms: float):
        if self._is_in_ai_studio():
            self.ai_cull_workspace.on_hq_raw_ready(path, tier, cm, qi, label, ms)
        if self.center_stack.currentIndex() == 1 and 0 <= self.current_index < len(self.items):
            it = self.items[self.current_index]
            if it.primary_path == path:
                target_t, target_cm, _, _, prefer_jpg = self._cur_raw_decode_params()
                is_std_fast = (not it.is_raw) or (prefer_jpg and bool(it.jpg_path) and os.path.isfile(it.jpg_path))
                eff_cm = "embedded" if is_std_fast else target_cm
                hq_cm = "embedded" if (not it.is_raw) else ("camera_match" if target_cm == "embedded" else target_cm)
                if tier == "full_raw" and cm == hq_cm:
                    if not it.is_raw:
                        tag_hq = f"{label} · {ms:.0f}ms"
                    else:
                        auto_z = (self.loupe_canvas._zoom >= 1.30 and not self.btn_loupe_hq.isChecked())
                        tag_hq = f"★ Tự động HQ RAW ({w}×{h}) · {ms:.0f}ms" if auto_z else f"★ HQ RAW ({w}×{h}) · {ms:.0f}ms"
                    self.loupe_canvas.set_photo(it, qi, tag_hq, upgrading=False, reset_view=False)
                    return
                if tier != "embedded" and cm != eff_cm:
                    return
                if tier == "embedded" and target_t != "embedded" and not is_std_fast:
                    if self.raw_decoder.get_cached(path, "half_raw", eff_cm) or self.raw_decoder.get_cached(path, "full_raw", hq_cm):
                        return
                if tier == "half_raw" and self.raw_decoder.get_cached(path, "full_raw", hq_cm):
                    return
                still_up = (tier == "embedded" and target_t != "embedded" and not is_std_fast)
                self.loupe_canvas.set_photo(it, qi, f"{label} · {ms:.0f}ms", upgrading=still_up, reset_view=False)

        if self.center_stack.currentIndex() == 2:
            _, target_cm, _, _, _ = self._cur_raw_decode_params()
            for c_idx, cv_w in zip(self._compare_indices, self._compare_canvases):
                if self.items[c_idx].primary_path == path and (cm == target_cm or tier == "embedded"):
                    if tier == "embedded" and (self.raw_decoder.get_cached(path, "half_raw", target_cm) or self.raw_decoder.get_cached(path, "full_raw", target_cm)):
                        continue
                    cv_w.set_photo(self.items[c_idx], qi, f"{self.items[c_idx].stem} · {label}", upgrading=False, reset_view=False)

    def toggle_compare_view(self):
        if self._is_typing_in_text_input() or self._is_in_ai_studio():
            return
        if self.center_stack.currentIndex() == 2:
            self.close_loupe_or_compare()
            return
        sel = self.get_selected_indices()[:4]
        if len(sel) < 2 and self.current_index in self.visible_indices:
            r = self.visible_indices.index(self.current_index)
            if r + 1 < len(self.visible_indices):
                sel = [self.visible_indices[r], self.visible_indices[r + 1]]
        if len(sel) < 2:
            QMessageBox.information(self, "So sánh ảnh", "Giữ Ctrl / Shift chọn 2 đến 4 ảnh rồi bấm phím C để so sánh.")
            self._restore_workspace_focus()
            return

        self._clear_layout(self.cmp_grid)
        self._compare_indices = sel
        self._compare_canvases = []
        tier, cm, sharp, contrast, prefer_jpg = self._cur_raw_decode_params()
        cmp_tier = "embedded" if tier == "embedded" else "half_raw"
        cmp_cm = "embedded" if tier == "embedded" else cm

        cols = 2
        for pos_i, rec_idx in enumerate(sel):
            it = self.items[rec_idx]
            cv_w = LoupeCanvas(self, sync_peer=True)
            cv_w.sync_transform.connect(lambda z, px, py, src=cv_w: self._sync_compare_canvases(src, z, px, py))
            cv_w.need_full_res.connect(lambda item_i=it: self.raw_decoder.request(item_i, "full_raw", cmp_cm, priority=0, sharpen=sharp, contrast=contrast, prefer_jpg=prefer_jpg))
            self._compare_canvases.append(cv_w)
            self.cmp_grid.addWidget(cv_w, pos_i // cols, pos_i % cols)

            cached = self.raw_decoder.get_cached(it.primary_path, "full_raw", cmp_cm) or self.raw_decoder.get_cached(it.primary_path, cmp_tier, cmp_cm)
            if cached:
                cv_w.set_photo(it, cached[0], f"{it.stem} · {cached[1]}", upgrading=False, reset_view=True)
            else:
                pm_th = self.get_thumb(it.primary_path)
                if pm_th and not pm_th.isNull():
                    cv_w.set_photo(it, pm_th.toImage(), f"{it.stem} · Đang đọc RAW...", upgrading=True, reset_view=True)
                self.raw_decoder.request(it, cmp_tier, cmp_cm, priority=1, sharpen=sharp, contrast=contrast, prefer_jpg=prefer_jpg)

        self.center_stack.setCurrentIndex(2)
        self._restore_workspace_focus()

    def _sync_compare_canvases(self, sender: LoupeCanvas, zoom: float, pan_xn: float, pan_yn: float):
        for cv_w in self._compare_canvases:
            if cv_w is not sender:
                cv_w.apply_synced_view(zoom, pan_xn, pan_yn)

    def step_photo(self, delta: int):
        if not self.visible_indices:
            return
        if self._viewer_mode or self._viewer_fast_loaded:
            pos = self.visible_indices.index(self.current_index) if self.current_index in self.visible_indices else 0
            npos = max(0, min(len(self.visible_indices) - 1, pos + delta))
            if npos == pos and self.current_index == self.visible_indices[npos]:
                return
            self.current_index = self.visible_indices[npos]
            it = self.items[self.current_index]
            reng.ensure_item_xmp_loaded(it)
            if self.right_drawer.isVisible():
                self._update_exif_drawer(it)
            self._load_loupe_for_index(self.current_index, reset_view=True)
            return
        row = self.grid_list.currentRow()
        if row < 0:
            row = 0
        nr = max(0, min(len(self.visible_indices) - 1, row + delta))
        self.grid_list.clearSelection()
        self.grid_list.setCurrentRow(nr)

    # ------------------------------------------------------------------
    # Rating, Tagging, Color Labels, Context Menu & External Editors
    # ------------------------------------------------------------------

    def toggle_tag_selected(self):
        if self._is_typing_in_text_input() or self._is_in_ai_studio():
            return
        sel = self.get_selected_indices()
        if not sel:
            return
        new_val = not self.items[sel[0]].tagged
        for idx in sel:
            self.items[idx].tagged = new_val
            reng.write_xmp_metadata(self.items[idx])
        self.refresh_all_views()
        if len(sel) == 1 and self.settings.get("auto_advance", False):
            self.step_photo(1)

    def set_rating_selected(self, stars: int):
        if self._is_typing_in_text_input():
            return
        if self._is_in_ai_studio():
            if stars == 1:
                self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_1)
            elif stars == 0:
                self.ai_cull_workspace.handle_key_shortcut(Qt.Key.Key_0)
            return
        sel = self.get_selected_indices()
        if not sel:
            return
        for idx in sel:
            self.items[idx].rating = max(0, min(5, stars))
            reng.write_xmp_metadata(self.items[idx])
        self.refresh_all_views()
        if len(sel) == 1 and self.settings.get("auto_advance", False):
            self.step_photo(1)

    def toggle_color_selected(self, color_key: str):
        if self._is_typing_in_text_input() or self._is_in_ai_studio():
            return
        sel = self.get_selected_indices()
        if not sel:
            return
        cur = self.items[sel[0]].color_label
        new_c = "" if cur == color_key else color_key
        for idx in sel:
            self.items[idx].color_label = new_c
            reng.write_xmp_metadata(self.items[idx])
        self.refresh_all_views()

    def write_xmp_selected(self):
        sel = self.get_selected_indices()
        cnt = sum(1 for i in sel if reng.write_xmp_metadata(self.items[i], always_for_jpg=True))
        self._update_status_bar(extra=f"✓ Đã ghi {cnt} file .XMP")
        self._restore_workspace_focus()

    def open_in_external_editor(self, photoshop: bool = False, item_indices: Optional[List[int]] = None):
        if item_indices is not None:
            sel = [i for i in item_indices if 0 <= i < len(self.items)]
        elif self._is_in_ai_studio():
            sel = self.ai_cull_workspace.get_selected_item_indices()
        else:
            sel = self.get_selected_indices()

        if not sel:
            QMessageBox.information(self, "Chưa chọn ảnh", "Hãy chọn ít nhất 1 ảnh (hoặc bấm Ctrl+A) rồi mở bằng Lightroom / Photoshop.")
            self._restore_workspace_focus()
            return

        exe = self.settings.get("photoshop_path" if photoshop else "editor_path", "").strip()
        if not exe or not os.path.isfile(exe):
            app_label = "Photoshop.exe" if photoshop else "Lightroom.exe / CaptureOne.exe"
            ans = QMessageBox.question(
                self,
                f"Chưa chọn đường dẫn {app_label}",
                f"Chưa tìm thấy {app_label}. Bạn có muốn chọn file .exe của phần mềm ngay bây giờ không?",
            )
            if ans == QMessageBox.StandardButton.Yes:
                picked, _ = QFileDialog.getOpenFileName(
                    self, f"Chọn file {app_label}", r"C:\Program Files\Adobe", "Ứng dụng (*.exe)"
                )
                if picked and os.path.isfile(picked):
                    exe = picked
                    self.settings["photoshop_path" if photoshop else "editor_path"] = exe
                    self.cfg_mgr.save(self.settings)
                else:
                    self._restore_workspace_focus()
                    return
            else:
                self._restore_workspace_focus()
                return

        paths = [self.items[i].raw_path or self.items[i].primary_path for i in sel if os.path.isfile(self.items[i].raw_path or self.items[i].primary_path)]
        if not paths:
            self._restore_workspace_focus()
            return

        # Respect Windows CreateProcessW 32,767-char command line limit cleanly by batching ~22,000 chars per call
        batches: List[List[str]] = []
        cur_batch: List[str] = []
        cur_len = len(exe) + 16
        for p_item in paths:
            add_len = len(p_item) + 4
            if cur_batch and (cur_len + add_len > 22000):
                batches.append(cur_batch)
                cur_batch = [p_item]
                cur_len = len(exe) + 16 + add_len
            else:
                cur_batch.append(p_item)
                cur_len += add_len
        if cur_batch:
            batches.append(cur_batch)

        try:
            for b_paths in batches:
                subprocess.Popen([exe] + b_paths)
            app_nm = "Photoshop" if photoshop else os.path.splitext(os.path.basename(exe))[0]
            self._update_status_bar(extra=f"✓ Đã gửi {len(paths)} ảnh sang {app_nm}")
        except Exception as exc:
            QMessageBox.warning(self, "Không mở được ứng dụng", str(exc))
        self._restore_workspace_focus()

    def _remove_items_in_place(self, removed_indices: List[int], status_note: str = ""):
        """
        Removes deleted/moved photos IN-PLACE without reloading the folder or losing scroll/Loupe position!
        - Keeps all remaining cached thumbnails & decoded RAW buffers in RAM (0ms instant!)
        - Stays right at the next photo in Grid OR Loupe view (never jumps back to photo #1!)
        """
        rm_set = set(removed_indices)
        if not rm_set:
            return

        cur_mode = self.center_stack.currentIndex()
        sel_rows = sorted({idx.row() for idx in self.grid_list.selectedIndexes()})
        anchor_row = sel_rows[0] if sel_rows else max(0, self.grid_list.currentRow())

        # Remove ONLY deleted paths from thumbnail cache & rebuild surviving items + AI metrics map
        new_items: List[reng.PhotoItem] = []
        old_to_new: Dict[int, int] = {}
        for old_i, it in enumerate(self.items):
            if old_i in rm_set:
                self._thumb_cache.pop(it.primary_path, None)
            else:
                old_to_new[old_i] = len(new_items)
                new_items.append(it)

        self.items = new_items
        if self.ai_metrics_cache:
            self.ai_metrics_cache = {
                old_to_new[k]: v for k, v in self.ai_metrics_cache.items() if k in old_to_new
            }

        # Update Compare view if active
        if cur_mode == 2:
            self._compare_indices = [old_to_new[i] for i in self._compare_indices if i in old_to_new]
            if len(self._compare_indices) < 2:
                self.center_stack.setCurrentIndex(0)

        if self._viewer_mode or self._viewer_fast_loaded:
            self.visible_indices = list(range(len(self.items)))
            if self.items:
                cur_pos = min(len(self.items) - 1, max(0, min(rm_set)))
                self.current_index = cur_pos
                self._load_loupe_for_index(cur_pos, reset_view=True)
            else:
                self.current_index = -1
                self.loupe_canvas.set_photo(None, QImage(), "Thư mục không còn ảnh nào", upgrading=False, reset_view=True)
            return

        self._refresh_sidebar_tree()
        self._apply_filters(select_first=False, target_row=anchor_row, preserve_scroll=(cur_mode == 0))
        if cur_mode == 2 and len(self._compare_indices) >= 2:
            self.select_item_indices(self._compare_indices)
            self.center_stack.setCurrentIndex(0)
            self.toggle_compare_view()
        if status_note:
            self._update_status_bar(extra=status_note)

    def transfer_selected(self, move: bool = False):
        sel = self.get_selected_indices()
        if not sel:
            return
        items = [self.items[i] for i in sel]
        title = f"Chọn thư mục đích để {'DI CHUYỂN' if move else 'COPY'} {len(items)} ảnh"
        dst = QFileDialog.getExistingDirectory(self, title, self.current_folder)
        if not dst:
            self._restore_workspace_focus()
            return
        ok_c, fail_c = reng.transfer_photo_items(items, dst, move=move, include_xmp=True)
        QMessageBox.information(self, "Hoàn tất", f"Đã {'di chuyển' if move else 'copy'} {ok_c} ảnh (kèm RAW+JPG+XMP). Lỗi: {fail_c}.")
        if move and ok_c > 0:
            actually_gone = [i for i in sel if not os.path.exists(self.items[i].primary_path)]
            self._remove_items_in_place(actually_gone or sel, status_note=f"Đã di chuyển {ok_c} ảnh.")
        self._restore_workspace_focus()

    def delete_selected_to_trash(self):
        if self._is_typing_in_text_input() or self._is_in_ai_studio():
            return
        sel = self.get_selected_indices()
        if not sel:
            return
        ans = QMessageBox.question(
            self,
            "Chuyển vào Thùng rác",
            f"Bạn có chắc muốn chuyển {len(sel)} ảnh đang chọn (gồm cả cặp RAW+JPG) vào Thùng rác?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            targets = [self.items[i] for i in sel]
            ok_c, _ = reng.move_items_to_recycle_or_trash(targets, self.current_folder)
            actually_gone = [i for i in sel if not os.path.exists(self.items[i].primary_path)]
            self._remove_items_in_place(actually_gone or sel, status_note=f"Đã chuyển {ok_c} ảnh vào Thùng rác.")
        self._restore_workspace_focus()

    def _show_context_menu(self, pos: QPoint):
        sel = self.get_selected_indices()
        if not sel:
            return
        n = len(sel)
        m = QMenu(self)
        m.addAction("Xem lớn siêu nét — Loupe (Space)", self.open_loupe_view)
        m.addAction("So sánh 2–4 ảnh đang chọn (C)", self.toggle_compare_view)
        m.addSeparator()
        if any(self.items[i].ai_analyzed for i in sel):
            m.addAction(f"✓ Đánh dấu AI Giữ ({n} ảnh)   [G]", lambda: self.set_ai_keep_for_indices(sel, True))
            m.addAction(f"✕ Đánh dấu AI Loại ({n} ảnh)   [X]", lambda: self.set_ai_keep_for_indices(sel, False))
            m.addSeparator()
        m.addAction(f"Tag / Bỏ tag ({n} ảnh)   [T]", self.toggle_tag_selected)

        m_st = m.addMenu("Chấm sao (0–5★)")
        for k in range(5, -1, -1):
            m_st.addAction(("★" * k if k else "Xóa sao (0)"), lambda v=k: self.set_rating_selected(v))

        m_co = m.addMenu("Gắn nhãn màu (6, 7, 8, 9, P)")
        for ck, (cn, _, _) in reng.COLOR_LABELS.items():
            m_co.addAction(f"● Nhãn {cn}", lambda k=ck: self.toggle_color_selected(k))
        m_co.addAction("Bỏ nhãn màu", lambda: self.toggle_color_selected(""))

        m.addSeparator()
        m.addAction("Xuất JPG Siêu Nét từ RAW...   [Ctrl+Shift+S]", lambda: self._run_modal_dialog(dlgs.ExportJpgDialog(self, default_scope="selected", parent=self)))
        m.addAction("Mở bằng Lightroom / Capture One   [Ctrl+E]", lambda: self.open_in_external_editor(photoshop=False))
        m.addAction("Mở bằng Photoshop Camera Raw   [Ctrl+R]", lambda: self.open_in_external_editor(photoshop=True))
        m.addAction("Chỉnh ánh sáng nhanh (Loupe)   [D]", lambda: self.open_loupe_with_develop(crop=False))
        m.addAction("Crop & Xoay thẳng ảnh   [R]", lambda: self.open_loupe_with_develop(crop=True))
        m.addAction("Copy ảnh vào Clipboard (dán Zalo/Messenger)   [Ctrl+C]", self.copy_current_image_to_clipboard)
        m.addAction("Copy thông số chỉnh sáng   [Ctrl+Shift+C]", self.copy_develop_settings)
        if self._develop_clipboard is not None:
            m.addAction(f"Dán thông số chỉnh sáng cho {n} ảnh   [Ctrl+Shift+V]", self.paste_develop_settings)
        m.addAction("Ghi metadata ra file .XMP", self.write_xmp_selected)
        m.addSeparator()
        m.addAction(f"Copy {n} ảnh tới...   [Ctrl+Shift+Y]", lambda: self.transfer_selected(move=False))
        m.addAction(f"Di chuyển {n} ảnh tới...   [Ctrl+Shift+M]", lambda: self.transfer_selected(move=True))
        m.addAction(f"Đổi tên hàng loạt ({n} ảnh)...   [Ctrl+Shift+R]", self.open_batch_rename_dialog)
        m.addAction("Mở thư mục chứa file trong Explorer", lambda: dlgs.open_in_explorer(os.path.dirname(self.items[sel[0]].primary_path)))
        m.addSeparator()
        m.addAction(f"Chuyển {n} ảnh vào Thùng rác   [Del]", self.delete_selected_to_trash)
        m.exec(self.grid_list.viewport().mapToGlobal(pos))
        self._restore_workspace_focus()

    # ------------------------------------------------------------------
    # Dialog Launchers (All guaranteed to restore workspace keyboard focus!)
    # ------------------------------------------------------------------

    def open_ai_models_dialog(self):
        self._run_modal_dialog(dlgs.AIModelsDialog(self, self))
        self.refresh_ai_models_pill()

    def get_update_url(self) -> str:
        saved = str(self.settings.get("update_url", "")).strip()
        return saved or reng.DEFAULT_UPDATE_URL.strip()

    def _check_update_silently(self):
        if not bool(self.settings.get("auto_check_update", True)):
            return
        url = self.get_update_url()
        if not url:
            return
        if self._update_check_worker and self._update_check_worker.isRunning():
            return
        self._update_check_worker = dlgs.UpdateCheckThread(url)
        self._update_check_worker.checked.connect(self.on_update_info_received)
        self._update_check_worker.start()

    def on_update_info_received(self, info: Dict[str, Any]):
        self._update_info = info
        if not hasattr(self, "btn_update_pill"):
            return
        if info.get("ok") and info.get("has_update"):
            ver = str(info.get("latest_version", ""))
            self.btn_update_pill.setText(f" ● Bản mới v{ver}")
            self.btn_update_pill.setIcon(make_icon("update", "#4ade80", 14))
            self.btn_update_pill.setStyleSheet(
                "background-color: rgba(16, 185, 129, 0.16); border: 1.5px solid #22c55e; "
                "border-radius: 14px; color: #86efac; padding: 3px 11px; font-size: 11px; font-weight: 800;"
            )
            self.btn_update_pill.setToolTip(f"Đã có CNT Pick v{ver}! Bấm để cập nhật tự động 1 chạm.")
        else:
            self.btn_update_pill.setText(" Cập nhật")
            self.btn_update_pill.setIcon(make_icon("update", "#cbd5e1", 14))
            self.btn_update_pill.setStyleSheet("border-radius: 14px; font-weight: 700; font-size: 11px; padding: 3px 11px;")

    def open_update_dialog(self):
        self._run_modal_dialog(dlgs.UpdateDialog(self, initial_info=self._update_info, parent=self))

    def switch_main_workspace(self, idx: int):
        if idx == 1:
            if self._viewer_mode:
                self.exit_viewer_to_studio()
            ws = self._ensure_ai_cull_workspace()
            self.main_workspace_stack.setCurrentIndex(1)
            self.btn_ai_studio.setChecked(True)
            ws.sync_folder_from_main()
        else:
            self.main_workspace_stack.setCurrentIndex(0)
            self.btn_ai_studio.setChecked(False)
            self.refresh_all_views()
            QTimer.singleShot(0, self._restore_workspace_focus)

    def toggle_ai_studio_workspace(self):
        cur = self.main_workspace_stack.currentIndex()
        self.switch_main_workspace(0 if cur == 1 else 1)

    def open_analyze_dialog(self):
        self.switch_main_workspace(1)

    def open_client_number_dialog(self):
        self._run_modal_dialog(dlgs.ClientNumberFilterDialog(self, self))

    def open_multicam_dialog(self):
        self._run_modal_dialog(dlgs.MultiCamSortDialog(self, self))

    def open_import_dialog(self):
        self._run_modal_dialog(dlgs.ImportCardDialog(self, self))

    def open_export_jpg_dialog(self):
        if not self.items:
            QMessageBox.information(self, "Chưa có ảnh", "Hãy mở thư mục ảnh trước khi xuất JPG.")
            self._restore_workspace_focus()
            return
        self._run_modal_dialog(dlgs.ExportJpgDialog(self, default_scope="tagged", parent=self))

    def open_batch_rename_dialog(self):
        sel = self.get_selected_indices()
        if sel:
            self._run_modal_dialog(dlgs.BatchRenameDialog(self, [self.items[i] for i in sel], self))

    def open_settings_dialog(self):
        self._run_modal_dialog(dlgs.SettingsDialog(self, self))

    def open_bug_report_dialog(self):
        self._run_modal_dialog(dlgs.BugReportDialog(self, parent=self))

    # ------------------------------------------------------------------
    # Lightroom-Style Quick Develop (Tone, Presence & Crop/Straighten)
    # ------------------------------------------------------------------

    def _ensure_item_dev_params(self, it: reng.PhotoItem) -> qdev.DevelopParams:
        if it.dev_params is None:
            it.dev_params = qdev.DevelopParams()
        return it.dev_params

    def _sync_develop_panel_for_item(self, it: reng.PhotoItem):
        dp = self._ensure_item_dev_params(it)
        self.develop_panel.load_params(dp)
        self.develop_panel.set_before_after_checked(self.loupe_canvas._before_after_peek)
        self.develop_panel.set_paste_enabled(self._develop_clipboard is not None)

    def open_loupe_with_develop(self, crop: bool = False):
        if self.current_index < 0 or self.current_index >= len(self.items):
            return
        if self.center_stack.currentIndex() != 1:
            self.open_loupe_view()
        self.right_drawer.setVisible(False)
        self.btn_info.setChecked(False)
        self._sync_develop_panel_for_item(self.items[self.current_index])
        self.develop_panel.setVisible(True)
        self.btn_loupe_dev.setChecked(True)
        self.develop_panel.set_active_tab(1 if crop else 0)
        self.btn_loupe_crop.setChecked(crop)
        self._restore_workspace_focus()

    def toggle_develop_panel(self):
        if self.current_index < 0 or self.current_index >= len(self.items):
            return
        if self.center_stack.currentIndex() != 1:
            self.open_loupe_with_develop(crop=False)
            return
        if self.develop_panel.isVisible() and not self.develop_panel.is_crop_tab_active():
            self._close_develop_panel()
        else:
            self.open_loupe_with_develop(crop=False)

    def toggle_crop_mode(self):
        if self.current_index < 0 or self.current_index >= len(self.items):
            return
        if self.center_stack.currentIndex() != 1:
            self.open_loupe_with_develop(crop=True)
            return
        if self.develop_panel.isVisible() and self.develop_panel.is_crop_tab_active():
            self.develop_panel.set_active_tab(0)
            self._on_develop_committed()
        else:
            self.open_loupe_with_develop(crop=True)

    def _on_info_drawer_toggled(self, checked: bool):
        if checked and hasattr(self, "develop_panel") and self.develop_panel.isVisible():
            self._close_develop_panel()
        self.right_drawer.setVisible(checked)
        self._apply_saved_splitter_sizes()
        if checked and 0 <= self.current_index < len(self.items):
            self._update_exif_drawer(self.items[self.current_index])

    def _close_develop_panel(self):
        if self.loupe_canvas.is_crop_mode():
            self.loupe_canvas.set_crop_mode(False)
            self._on_develop_committed()
        self.develop_panel.setVisible(False)
        self.btn_loupe_dev.setChecked(False)
        self.btn_loupe_crop.setChecked(False)
        self._restore_workspace_focus()

    def _on_develop_crop_tab_toggled(self, is_crop: bool):
        self.btn_loupe_crop.setChecked(is_crop)
        if 0 <= self.current_index < len(self.items):
            self._ensure_item_dev_params(self.items[self.current_index])
        self.loupe_canvas.set_crop_mode(is_crop)
        self._restore_workspace_focus()

    def _on_develop_live_changed(self):
        if not (0 <= self.current_index < len(self.items)):
            return
        it = self.items[self.current_index]
        dp = self._ensure_item_dev_params(it)
        if dp.crop_constrain and abs(dp.crop_angle) >= 0.01 and not self.loupe_canvas._pm.isNull():
            l_n, t_n, r_n, b_n = qdev.constrain_crop_to_inscribed(dp, self.loupe_canvas._pm.width(), self.loupe_canvas._pm.height())
            dp.crop_left, dp.crop_top, dp.crop_right, dp.crop_bottom = l_n, t_n, r_n, b_n
        self.loupe_canvas.rebuild_display_pixmap(fast_preview=True)
        self._dev_hq_timer.start()

    def _render_develop_hq_preview(self):
        if self.center_stack.currentIndex() == 1:
            self.loupe_canvas.rebuild_display_pixmap(fast_preview=False)

    def _on_develop_committed(self):
        if not (0 <= self.current_index < len(self.items)):
            return
        it = self.items[self.current_index]
        self.loupe_canvas.rebuild_display_pixmap(fast_preview=False)
        reng.write_xmp_metadata(it, always_for_jpg=True)
        self.grid_list.viewport().update()
        self._update_status_bar(extra="✓ Đã lưu chỉnh sáng / Crop vào .XMP")

    def _on_canvas_crop_changed(self, committed: bool):
        if committed:
            self._on_develop_committed()

    def _on_before_after_toggled(self, show_orig: bool):
        self.loupe_canvas.set_before_after_peek(show_orig)
        self._restore_workspace_focus()

    def _apply_aspect_ratio_to_crop_box(self, target_ar: float):
        if not (0 <= self.current_index < len(self.items)) or self.loupe_canvas._pm.isNull():
            return
        it = self.items[self.current_index]
        dp = self._ensure_item_dev_params(it)
        pw, ph = float(self.loupe_canvas._pm.width()), float(self.loupe_canvas._pm.height())
        img_ar = pw / max(1.0, ph)
        if dp.crop_constrain and abs(dp.crop_angle) >= 0.01:
            bl, bt, br, bb = qdev.compute_inscribed_box_norm(int(pw), int(ph), dp.crop_angle)
        else:
            bl, bt, br, bb = 0.0, 0.0, 1.0, 1.0
        bw, bh = br - bl, bb - bt
        k_norm = target_ar / max(1e-4, img_ar)
        if bw / max(1e-4, bh) > k_norm:
            ch = bh
            cw = ch * k_norm
        else:
            cw = bw
            ch = cw / k_norm
        cx, cy = 0.5 * (bl + br), 0.5 * (bt + bb)
        dp.crop_left = cx - cw * 0.5
        dp.crop_right = cx + cw * 0.5
        dp.crop_top = cy - ch * 0.5
        dp.crop_bottom = cy + ch * 0.5
        self.loupe_canvas.update()
        self._on_develop_committed()

    def _on_crop_aspect_changed(self, aspect_key: str, locked: bool):
        if not (0 <= self.current_index < len(self.items)) or self.loupe_canvas._pm.isNull():
            return
        if not locked or aspect_key == "free":
            return
        if aspect_key == "original":
            ar = float(self.loupe_canvas._pm.width()) / max(1.0, float(self.loupe_canvas._pm.height()))
            self._apply_aspect_ratio_to_crop_box(ar)
            return
        for k, _, val in qdev.ASPECT_PRESETS:
            if k == aspect_key and val is not None:
                self._apply_aspect_ratio_to_crop_box(float(val))
                return

    def _swap_crop_orientation(self):
        if not (0 <= self.current_index < len(self.items)) or self.loupe_canvas._pm.isNull():
            return
        dp = self._ensure_item_dev_params(self.items[self.current_index])
        pw, ph = float(self.loupe_canvas._pm.width()), float(self.loupe_canvas._pm.height())
        cur_w_px = (dp.crop_right - dp.crop_left) * pw
        cur_h_px = (dp.crop_bottom - dp.crop_top) * ph
        if cur_w_px < 10 or cur_h_px < 10:
            return
        inv_ar = cur_h_px / cur_w_px
        self._apply_aspect_ratio_to_crop_box(inv_ar)

    def _on_crop_constrain_toggled(self, constrain: bool):
        if not (0 <= self.current_index < len(self.items)):
            return
        dp = self._ensure_item_dev_params(self.items[self.current_index])
        dp.crop_constrain = bool(constrain)
        if constrain and abs(dp.crop_angle) >= 0.01 and not self.loupe_canvas._pm.isNull():
            l_n, t_n, r_n, b_n = qdev.constrain_crop_to_inscribed(dp, self.loupe_canvas._pm.width(), self.loupe_canvas._pm.height())
            dp.crop_left, dp.crop_top, dp.crop_right, dp.crop_bottom = l_n, t_n, r_n, b_n
        self.loupe_canvas.update()
        self._on_develop_committed()

    def _auto_straighten_current(self):
        if not (0 <= self.current_index < len(self.items)):
            return
        src = self.loupe_canvas.get_source_rgb()
        if src is None:
            return
        est_angle = qdev.auto_detect_straighten_angle(src)
        dp = self._ensure_item_dev_params(self.items[self.current_index])
        dp.crop_angle = est_angle
        if dp.crop_constrain and abs(est_angle) >= 0.01:
            l_n, t_n, r_n, b_n = qdev.constrain_crop_to_inscribed(dp, src.shape[1], src.shape[0])
            dp.crop_left, dp.crop_top, dp.crop_right, dp.crop_bottom = l_n, t_n, r_n, b_n
        self.develop_panel.load_params(dp)
        self.loupe_canvas.rebuild_display_pixmap(fast_preview=False)
        self._on_develop_committed()
        self._update_status_bar(extra=f"Auto Straighten: {est_angle:+.2f}°")

    def copy_develop_settings(self):
        if not (0 <= self.current_index < len(self.items)):
            return
        it = self.items[self.current_index]
        if it.dev_params is None or not it.dev_params.has_tone_edits():
            self._update_status_bar(extra="Ảnh hiện tại chưa có chỉnh sáng để Copy")
            return
        self._develop_clipboard = it.dev_params.clone()
        self.develop_panel.set_paste_enabled(True)
        self._update_status_bar(extra=f"✓ Đã Copy thông số chỉnh sáng từ {it.display_name}")

    def paste_develop_settings(self):
        if self._develop_clipboard is None:
            return
        targets = [self.current_index] if self.center_stack.currentIndex() == 1 else self.get_selected_indices()
        targets = [i for i in targets if 0 <= i < len(self.items)]
        if not targets:
            return
        for idx in targets:
            it = self.items[idx]
            dp = self._ensure_item_dev_params(it)
            dp.copy_tone_from(self._develop_clipboard)
            reng.write_xmp_metadata(it, always_for_jpg=True)
        if self.center_stack.currentIndex() == 1 and 0 <= self.current_index < len(self.items):
            self._sync_develop_panel_for_item(self.items[self.current_index])
            self.loupe_canvas.rebuild_display_pixmap(fast_preview=False)
        self.grid_list.viewport().update()
        self._update_status_bar(extra=f"✓ Đã dán thông số chỉnh sáng cho {len(targets)} ảnh")

    def copy_current_image_to_clipboard(self):
        """Copies the current photo (including RAW color match + Tone/Crop edits) directly to Windows Clipboard for Zalo/Messenger!"""
        cb = QApplication.clipboard()
        if cb is None:
            return
        qimg = QImage()
        fname = ""

        # Case 1: In Loupe / Viewer Mode -> use the already-rendered display pixmap directly (0ms!)
        if (not self._is_in_ai_studio()) and self.center_stack.currentIndex() == 1 and not self.loupe_canvas._pm.isNull():
            qimg = self.loupe_canvas._pm.toImage()
            if 0 <= self.current_index < len(self.items):
                fname = self.items[self.current_index].display_name
        else:
            # Case 2: In Grid / AI Studio -> decode the currently selected photo cleanly
            if self._is_in_ai_studio() and self.ai_cull_workspace is not None:
                sel = self.ai_cull_workspace.get_selected_item_indices()
            else:
                sel = self.get_selected_indices()
            if not sel:
                return
            it = self.items[sel[0]]
            reng.ensure_item_xmp_loaded(it)
            fname = it.display_name
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                if (not it.is_raw) and (not it.has_develop_edits):
                    res_qt = RawDecodeManager._fast_qt_decode_std(it.primary_path, "half_raw")
                    if res_qt is not None:
                        qimg = res_qt[0]
                if qimg.isNull():
                    rgb, _, _ = reng.decode_photo_rgb(
                        it,
                        tier="half_raw",
                        sharpen_amount=float(self.settings.get("raw_sharpen_pct", 34)) / 100.0,
                        contrast_boost=0.08 if self.settings.get("raw_contrast_polish", True) else 0.0,
                        prefer_paired_jpg=bool(self.settings.get("prefer_paired_jpg", True)),
                        color_mode=str(self.settings.get("raw_color_mode", "camera_match")),
                    )
                    if it.has_develop_edits:
                        rgb = qdev.apply_develop_rgb(rgb, it.dev_params, apply_crop=True, fast_preview=False)
                    qimg = rgb_to_qpixmap(rgb).toImage()
            except Exception as exc:
                self._update_status_bar(extra=f"Lỗi copy ảnh: {exc}")
                return
            finally:
                QApplication.restoreOverrideCursor()

        if qimg.isNull():
            return

        # Cap at 2560px long edge so Zalo / Messenger paste is razor-sharp AND instantaneous!
        if max(qimg.width(), qimg.height()) > 2560:
            qimg = qimg.scaled(2560, 2560, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

        cb.setImage(qimg)
        msg = f"✓ Đã Copy ảnh ({qimg.width()}×{qimg.height()}) — Ctrl+V để dán vào Zalo / Messenger"
        if self.center_stack.currentIndex() == 1:
            self.loupe_canvas.show_toast(msg, 2000)
        self._update_status_bar(extra=f"✓ Đã Copy {fname} vào Clipboard (Ctrl+V dán Zalo/Messenger)")

    def _on_explorer_quicklook(self, file_path: str, fg_hwnd: int):
        """Triggered when user presses Space on a photo in Windows Explorer or Desktop."""
        if not file_path or not os.path.isfile(file_path):
            return
        self._quicklook_source_hwnd = int(fg_hwnd or 0)
        self.open_photo_in_viewer(file_path)

    def _toggle_tray_quicklook(self, checked: bool):
        self.settings["quicklook_space_explorer"] = bool(checked)
        self.cfg_mgr.save(self.settings)
        if hasattr(self, "_quicklook_watcher"):
            self._quicklook_watcher.set_enabled(bool(checked))

    def quick_save_current_edited_jpg(self):
        if not (0 <= self.current_index < len(self.items)):
            return
        it = self.items[self.current_index]
        out_dir = os.path.join(os.path.dirname(it.primary_path), "_CNTPick_ChinhNhanh")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            out_p, ok, msg = reng.export_single_sharp_jpg(
                it,
                out_dir=out_dir,
                quality=96,
                subsampling=0,
                max_long_edge=0,
                sharpen_amount=float(self.settings.get("raw_sharpen_pct", 34)) / 100.0,
                contrast_boost=0.08 if self.settings.get("raw_contrast_polish", True) else 0.0,
                use_paired_jpg_if_exists=False,
                color_mode=str(self.settings.get("raw_color_mode", "camera_match")),
            )
        finally:
            QApplication.restoreOverrideCursor()
        if ok:
            self._update_status_bar(extra=f"✓ Đã lưu JPG nhanh: {os.path.basename(out_p)} ({msg})")
            ans = QMessageBox.information(
                self,
                "Đã lưu ảnh JPG siêu nét",
                f"Đã xuất ảnh đã chỉnh sáng / Crop tại:\n{out_p}\n({msg})",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Open,
            )
            if ans == QMessageBox.StandardButton.Open:
                dlgs.open_in_explorer(out_dir)
        else:
            QMessageBox.warning(self, "Lỗi lưu JPG", msg)
        self._restore_workspace_focus()

    # ------------------------------------------------------------------
    # Windows Default Image Viewer: Instant OS Open + Single-Instance + Tray
    # ------------------------------------------------------------------

    def _apply_viewer_chrome(self, viewer_on: bool):
        if viewer_on and self._loupe_in_fullscreen:
            self._exit_loupe_fullscreen()
        self._viewer_mode = bool(viewer_on)
        self.top_toolbar.setVisible(not viewer_on)
        self.tab_bar_frame.setVisible(not viewer_on)
        self.address_bar_frame.setVisible(not viewer_on)
        self.filter_bar.setVisible(not viewer_on)
        self.left_sidebar.setVisible(not viewer_on)
        self.status_bar_widget.setVisible(not viewer_on)
        self.btn_loupe_back.setVisible(not viewer_on)
        self.btn_v_prev.setVisible(viewer_on)
        self.btn_v_next.setVisible(viewer_on)
        self.btn_v_open_studio.setVisible(viewer_on)
        self.btn_loupe_peak.setVisible(not viewer_on)
        if viewer_on:
            self.right_drawer.setVisible(False)
            self.btn_info.setChecked(False)

    def open_photo_in_viewer(self, file_path: str):
        """
        Ultra-Fast Light Viewer Mode (--viewer):
        Hides Studio chrome, skips AI workspace/drive scan/thumbnails/bulk-XMP, and opens the photo immediately!
        """
        if not file_path:
            self.bring_to_front()
            return
        p = os.path.abspath(file_path.strip().strip('"'))
        if not os.path.isfile(p):
            if os.path.isdir(p):
                self.open_path_from_os(p, force_studio=True)
            return
        ext = os.path.splitext(p)[1].lower()
        if ext not in reng.ALL_PHOTO_EXTENSIONS:
            return

        folder = os.path.dirname(p)
        self._apply_viewer_chrome(True)
        self.main_workspace_stack.setCurrentIndex(0)

        same_folder = bool(
            self.current_folder
            and os.path.normcase(self.current_folder) == os.path.normcase(folder)
            and self.items
        )
        if not same_folder:
            if self._thumb_worker and self._thumb_worker.isRunning():
                self._thumb_worker.cancel()
                self._thumb_worker.wait(80)
            self.current_folder = os.path.abspath(folder)
            self.raw_decoder.clear_cache()
            self._thumb_cache.clear()
            self.ai_metrics_cache.clear()
            fmode = str(self.cmb_ftype.currentData() or "paired")
            self.items = reng.scan_folder_photos(self.current_folder, file_view_mode=fmode, fast_scan=True)
            self.visible_indices = list(range(len(self.items)))
            self._viewer_fast_loaded = True

        norm_p = os.path.normcase(p)
        stem_p = os.path.splitext(os.path.basename(p))[0].lower()

        def _find_hit() -> int:
            for i, it in enumerate(self.items):
                if norm_p in (os.path.normcase(it.primary_path), os.path.normcase(it.raw_path), os.path.normcase(it.jpg_path)):
                    return i
            for i, it in enumerate(self.items):
                if it.stem.lower() == stem_p:
                    return i
            return -1

        hit_idx = _find_hit()
        if hit_idx < 0:
            # Fallback if file_view_mode filtered out the clicked format (e.g., raw_only while clicking JPG)
            self.items = reng.scan_folder_photos(self.current_folder, file_view_mode="all", fast_scan=True)
            self.visible_indices = list(range(len(self.items)))
            self._viewer_fast_loaded = True
            hit_idx = _find_hit()

        if hit_idx >= 0:
            if hit_idx not in self.visible_indices:
                self.visible_indices = list(range(len(self.items)))
            self.current_index = hit_idx
            reng.ensure_item_xmp_loaded(self.items[hit_idx])
            self.center_stack.setCurrentIndex(1)
            self._load_loupe_for_index(hit_idx, reset_view=True)
        self.bring_to_front()

    def exit_viewer_to_studio(self, load_folder_override: str = ""):
        """Seamlessly expands Light Viewer Mode into the full CNT Pick Studio interface on the current folder."""
        if self.loupe_canvas.is_crop_mode():
            self.loupe_canvas.set_crop_mode(False)
            self.btn_loupe_crop.setChecked(False)
        if self.develop_panel.isVisible():
            self.develop_panel.setVisible(False)
            self.btn_loupe_dev.setChecked(False)

        self._apply_viewer_chrome(False)
        if not self._studio_hydrated:
            self._studio_hydrated = True
            self._ensure_ai_cull_workspace()
            self.refresh_ai_models_pill()
            self._refresh_sidebar_recent_and_drives()

        if load_folder_override and os.path.isdir(load_folder_override):
            self.load_folder(load_folder_override)
            return

        if self._viewer_fast_loaded and self.current_folder and os.path.isdir(self.current_folder):
            keep_idx = self.current_index
            self._viewer_fast_loaded = False
            for it in self.items:
                reng.ensure_item_xmp_loaded(it)
            self.setWindowTitle(f"CNT Pick v{reng.APP_VERSION_STR} — {self.current_folder}")
            self.settings["recent_folders"] = self.cfg_mgr.push_recent_folder(self.current_folder)
            if not self._tabs:
                self._switching_tabs = True
                self._tabs.append(FolderTabState(folder=self.current_folder, items=list(self.items)))
                self._add_styled_tab(self.current_folder)
                self.folder_tab_bar.setCurrentIndex(0)
                self._active_tab_idx = 0
                self._switching_tabs = False
                self._save_tabs_to_settings()
            self._refresh_sidebar_tree()
            self._refresh_sidebar_recent_and_drives()
            self._update_nav_buttons_and_address()
            self.center_stack.setCurrentIndex(0)
            self._apply_filters(select_first=False)
            if 0 <= keep_idx < len(self.items) and keep_idx in self.visible_indices:
                row = self.visible_indices.index(keep_idx)
                self.grid_list.setCurrentRow(row)
                cur_it = self.grid_list.item(row)
                if cur_it is not None:
                    self.grid_list.scrollToItem(cur_it, QAbstractItemView.ScrollHint.PositionAtCenter)
            self._start_thumb_worker()
            if self.ai_cull_workspace is not None:
                self.ai_cull_workspace.sync_folder_from_main()
        else:
            if self.current_folder:
                self.setWindowTitle(f"CNT Pick v{reng.APP_VERSION_STR} — {self.current_folder}")
            else:
                self.setWindowTitle(f"CNT Pick v{reng.APP_VERSION_STR} — Duyệt RAW Siêu Nét & Lọc Ảnh AI")
            self.center_stack.setCurrentIndex(0 if (self._tabs or self.current_folder) else 3)
            self._update_nav_buttons_and_address()
        self._restore_workspace_focus()

    def open_path_from_os(self, target_path: str, force_studio: bool = False):
        """
        Called when opening a photo/folder from Windows Explorer or Single-Instance IPC.
        Uses Light Viewer Mode for individual photo files unless force_studio=True or disabled in Settings.
        """
        if not target_path:
            if force_studio and self._viewer_mode:
                self.exit_viewer_to_studio()
            self.bring_to_front()
            return
        p = os.path.abspath(target_path.strip().strip('"'))

        if os.path.isdir(p):
            if self._viewer_mode:
                self.exit_viewer_to_studio(load_folder_override=p)
            else:
                self.switch_main_workspace(0)
                self.load_folder(p)
            self.bring_to_front()
            return

        if os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            if ext not in reng.ALL_PHOTO_EXTENSIONS:
                return
            if (not force_studio) and bool(self.settings.get("open_files_in_viewer_mode", True)):
                self.open_photo_in_viewer(p)
                return

            if self._viewer_mode:
                self.exit_viewer_to_studio()
            self.bring_to_front()
            folder = os.path.dirname(p)
            self.switch_main_workspace(0)
            same_folder = bool(self.current_folder and os.path.normcase(self.current_folder) == os.path.normcase(folder) and self.items)
            if not same_folder:
                self.load_folder(folder)

            norm_p = os.path.normcase(p)
            stem_p = os.path.splitext(os.path.basename(p))[0].lower()
            hit_idx = -1
            for i, it in enumerate(self.items):
                if norm_p in (os.path.normcase(it.primary_path), os.path.normcase(it.raw_path), os.path.normcase(it.jpg_path)):
                    hit_idx = i
                    break
            if hit_idx < 0:
                for i, it in enumerate(self.items):
                    if it.stem.lower() == stem_p:
                        hit_idx = i
                        break

            if hit_idx >= 0:
                if hit_idx in self.visible_indices:
                    row = self.visible_indices.index(hit_idx)
                    self.grid_list.blockSignals(True)
                    self.grid_list.setCurrentRow(row)
                    self.grid_list.blockSignals(False)
                self.current_index = hit_idx
                self.open_loupe_view()

    def _sync_app_quit_policy(self):
        app_inst = QApplication.instance()
        if app_inst is not None:
            keep_bg = bool(self.settings.get("minimize_to_tray", False) or self.settings.get("autostart_tray", False))
            app_inst.setQuitOnLastWindowClosed(not keep_bg)

    def _sync_windows_integration_paths(self):
        """Silently keeps Registry Run (--tray) & Viewer command synced to current CNT Pick.exe path."""
        if not sys.platform.startswith("win") or not getattr(sys, "frozen", False):
            return
        try:
            if bool(self.settings.get("autostart_tray", False)):
                qdev.set_windows_autostart(True)
            if qdev.is_registered_windows_viewer():
                qdev.register_windows_image_viewer()
        except Exception:
            pass

    def _on_bg_watchdog_tick(self):
        if self._tray_icon is None and QSystemTrayIcon.isSystemTrayAvailable():
            self._setup_system_tray()
        elif self._tray_icon is not None and (not self._tray_icon.isVisible()) and QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_icon.show()
        if hasattr(self, "_quicklook_watcher") and self._quicklook_watcher is not None:
            if bool(self.settings.get("quicklook_space_explorer", True)):
                self._quicklook_watcher.ensure_alive()

    def bring_to_front(self):
        if self.isHidden():
            self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        try:
            eql.force_window_to_foreground(int(self.winId()))
        except Exception:
            pass
        QTimer.singleShot(35, self._restore_workspace_focus)

    def _retry_system_tray(self):
        if self._tray_icon is not None and self._tray_icon.isVisible():
            self._tray_retry_timer.stop()
            return
        self._tray_retry_count += 1
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._setup_system_tray()
            if self._tray_icon is not None:
                self._tray_retry_timer.stop()
        elif self._tray_retry_count >= 40:
            self._tray_retry_timer.stop()

    def _setup_system_tray(self):
        if self._tray_icon is not None:
            if not self._tray_icon.isVisible() and QSystemTrayIcon.isSystemTrayAvailable():
                self._tray_icon.show()
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            if not self._tray_retry_timer.isActive():
                self._tray_retry_timer.start()
            return
        tray = QSystemTrayIcon(make_icon("logo", "#ffffff", 32), self)
        tray.setToolTip(f"CNT Pick v{reng.APP_VERSION_STR} — Nháy đúp ảnh hoặc nhấn Space để xem tức thì")
        menu = QMenu()
        menu.addAction("Mở CNT Pick Studio", lambda: (self.exit_viewer_to_studio() if self._viewer_mode else None, self.bring_to_front()))
        act_ql = menu.addAction("Nhấn Space xem nhanh ngoài Windows")
        act_ql.setCheckable(True)
        act_ql.setChecked(bool(self.settings.get("quicklook_space_explorer", True)))
        act_ql.toggled.connect(self._toggle_tray_quicklook)
        self._tray_act_quicklook = act_ql
        menu.addSeparator()
        menu.addAction("Thoát hoàn toàn (Ctrl+Q)", self.force_quit_app)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: (self.exit_viewer_to_studio() if self._viewer_mode else None, self.bring_to_front())
            if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
            else None
        )
        tray.show()
        self._tray_icon = tray

    def setup_ipc_server(self, server_name: str):
        QLocalServer.removeServer(server_name)
        srv = QLocalServer(self)
        if srv.listen(server_name):
            srv.newConnection.connect(self._on_ipc_connection)
            self._ipc_server = srv

    def _on_ipc_connection(self):
        if self._ipc_server is None:
            return
        sock = self._ipc_server.nextPendingConnection()
        if sock is None:
            return
        if sock.waitForReadyRead(600):
            raw = bytes(sock.readAll()).decode("utf-8", errors="ignore").strip()
            if raw.startswith("VIEWER|"):
                self.open_photo_in_viewer(raw[7:])
            elif raw.startswith("STUDIO|"):
                self.open_path_from_os(raw[7:], force_studio=True)
            elif raw == "__NOOP__":
                pass
            elif raw in ("__SHOW_STUDIO__", "__SHOW__", ""):
                if self._viewer_mode:
                    self.exit_viewer_to_studio()
                self.bring_to_front()
            else:
                self.open_path_from_os(raw)
        sock.disconnectFromServer()
        sock.deleteLater()

    def force_quit_app(self):
        self._force_quit_flag = True
        self.close()
        QApplication.instance().quit()

    def shutdown_for_update(self):
        """Immediately releases IPC, tray, hook, workers & exits process cleanly so the new EXE swaps in <0.5s."""
        self._force_quit_flag = True
        try:
            self._save_tabs_to_settings()
        except Exception:
            pass
        try:
            if self._tray_icon is not None:
                self._tray_icon.hide()
            if hasattr(self, "_quicklook_watcher") and self._quicklook_watcher is not None:
                self._quicklook_watcher.stop()
            if self._ipc_server is not None:
                self._ipc_server.close()
            if self.ai_cull_workspace is not None:
                self.ai_cull_workspace.cancel_ai_scan()
            if self._thumb_worker and self._thumb_worker.isRunning():
                self._thumb_worker.cancel()
            self.raw_decoder.stop_manager()
        except Exception:
            pass
        self.hide()
        QApplication.instance().quit()

    def closeEvent(self, event):
        if (
            (not self._force_quit_flag)
            and bool(self.settings.get("minimize_to_tray", False) or self.settings.get("autostart_tray", False))
        ):
            if self._tray_icon is None:
                self._setup_system_tray()
            if self._loupe_in_fullscreen:
                self._exit_loupe_fullscreen()
            self._save_tabs_to_settings()
            event.ignore()
            self.hide()
            self.raw_decoder.clear_cache()
            if (not self._tray_notified_once) and self._tray_icon is not None and self._tray_icon.isVisible():
                self._tray_notified_once = True
                self._tray_icon.showMessage(
                    "CNT Pick đang chạy nền sẵn sàng",
                    "Nháy đúp bất kỳ ảnh JPG/RAW nào ngoài Windows để mở xem tức thì (< 0.05s). Nhấn Ctrl+Q để thoát hẳn.",
                    QSystemTrayIcon.MessageIcon.Information,
                    3000,
                )
            return

        if self._tray_icon is not None:
            self._tray_icon.hide()
        if hasattr(self, "_quicklook_watcher") and self._quicklook_watcher is not None:
            self._quicklook_watcher.stop()
        if self._ipc_server is not None:
            self._ipc_server.close()
        if self.ai_cull_workspace is not None:
            self.ai_cull_workspace.cancel_ai_scan()
        if self._thumb_worker and self._thumb_worker.isRunning():
            self._thumb_worker.cancel()
        self.raw_decoder.stop_manager()
        self.raw_decoder.wait(500)
        self._save_tabs_to_settings()
        super().closeEvent(event)


IPC_SERVER_NAME = "ChuToanFoto_CNTPick_SingleInstance_v6"


def _send_to_running_instance(payload_str: str) -> bool:
    sock = QLocalSocket()
    sock.connectToServer(IPC_SERVER_NAME)
    if not sock.waitForConnected(380):
        return False
    eql.allow_any_foreground()
    payload = (payload_str or "__SHOW_STUDIO__").encode("utf-8")
    sock.write(payload)
    sock.flush()
    sock.waitForBytesWritten(450)
    sock.disconnectFromServer()
    return True


def main():
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ChuToanFoto.CNTPick.6")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("CNT Pick")
    app.setOrganizationName("Chu Toan Foto")
    app.setWindowIcon(make_icon("logo", "#ffffff", 32))

    # Clean up temporary .new update binary asynchronously if launched right after self-update
    raw_args = list(sys.argv[1:])
    if "--cleanup-update" in raw_args:
        c_i = raw_args.index("--cleanup-update")
        cleanup_path = raw_args[c_i + 1] if (c_i + 1 < len(raw_args)) else ""
        raw_args = raw_args[:c_i] + raw_args[c_i + 2:]
        if cleanup_path:
            def _bg_cleanup(p_del: str):
                bak_p = (os.path.abspath(sys.executable) + ".bak") if getattr(sys, "frozen", False) else ""
                for _ in range(60):
                    time.sleep(0.5)
                    try:
                        if os.path.isfile(p_del):
                            os.remove(p_del)
                        if bak_p and os.path.isfile(bak_p):
                            os.remove(bak_p)
                        if (not os.path.exists(p_del)) and (not bak_p or not os.path.exists(bak_p)):
                            break
                    except Exception:
                        pass
            threading.Thread(target=_bg_cleanup, args=(cleanup_path,), daemon=True).start()

    # Parse CLI arguments: --tray | --viewer <img_path> | --studio <dir_or_file> | <path>
    start_in_tray = "--tray" in raw_args
    explicit_viewer = "--viewer" in raw_args
    explicit_studio = "--studio" in raw_args
    launch_target = ""
    for arg in raw_args:
        if arg and not arg.startswith("-") and os.path.exists(arg):
            launch_target = os.path.abspath(arg)
            break

    if start_in_tray and not launch_target:
        # Silent Windows startup mode: if an instance is already running, simply exit quietly!
        if _send_to_running_instance("__NOOP__"):
            sys.exit(0)
        app.setQuitOnLastWindowClosed(False)
        w = MainWindow(viewer_startup=True)
        w.settings["minimize_to_tray"] = True
        w.setup_ipc_server(IPC_SERVER_NAME)
        # Keep hidden in system tray; IPC & Space Quick Look are already listening!
        sys.exit(app.exec())

    is_file_target = bool(launch_target and os.path.isfile(launch_target))
    if explicit_viewer and is_file_target:
        want_viewer = True
    elif explicit_studio or not is_file_target:
        want_viewer = False
    else:
        want_viewer = bool(reng.ConfigManager().load().get("open_files_in_viewer_mode", True))

    if launch_target:
        ipc_payload = ("VIEWER|" if want_viewer else "STUDIO|") + launch_target
    else:
        ipc_payload = "__SHOW_STUDIO__"

    # Single-Instance Instant Handoff (<0.05s when parked in tray or already open!)
    if _send_to_running_instance(ipc_payload):
        sys.exit(0)

    w = MainWindow(viewer_startup=want_viewer)
    w._sync_app_quit_policy()
    w.setup_ipc_server(IPC_SERVER_NAME)
    if want_viewer and launch_target:
        w.open_photo_in_viewer(launch_target)
    else:
        w.show()
        if launch_target:
            QTimer.singleShot(15, lambda p=launch_target: w.open_path_from_os(p, force_studio=True))
        else:
            QTimer.singleShot(25, w._restore_saved_tabs)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
