# -*- coding: utf-8 -*-
"""
CNT Pick v6.5 — Automated Windows .EXE Builder (Pure Obsidian Photo-Cards + Gold Loupe Icon + Auto-Updater)
Usage:
  1) Default (Single standalone file dist\CNT Pick.exe):
     .venv\Scripts\python.exe build_cnt_pick.py
  2) Fast-start Portable Folder + ZIP (dist\CNT_Pick_v6_5_Portable.zip):
     .venv\Scripts\python.exe build_cnt_pick.py --portable
"""

from __future__ import annotations

import os
import subprocess
import sys
import zipfile

from PIL import Image, ImageDraw

APP_NAME = "CNT Pick"
APP_VERSION = (6, 5, 1, 0)
COMPANY_NAME = "Chu Toan Foto"
FILE_DESC = "CNT Pick v6.5 Studio Pro - Duyet RAW Sieu Net, Loc Anh AI & Auto-Update"


def ensure_cnt_pick_icon(out_ico: str, out_png: str = "") -> str:
    """Uses the bundled finalized CNT Pick icon (cnt_pick.ico / cnt_pick_512.png)."""
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    if os.path.isfile(out_ico):
        if out_png and not os.path.isfile(out_png):
            try:
                Image.open(out_ico).resize((512, 512), Image.Resampling.LANCZOS).save(out_png, format="PNG")
            except Exception:
                pass
        return out_ico

    if out_png and os.path.isfile(out_png):
        im = Image.open(out_png).convert("RGBA")
        im.resize((256, 256), Image.Resampling.LANCZOS).save(out_ico, format="ICO", sizes=sizes)
        return out_ico

    S = 1024
    pad = int(S * 0.056)
    box = (pad, pad, S - pad, S - pad)
    rad = int((S - 2 * pad) * 0.225)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box, radius=rad, fill=(9, 11, 15, 255), outline=(120, 128, 142, 120), width=8)
    d.rounded_rectangle((280, 320, 700, 650), radius=26, outline=(242, 246, 252, 245), width=16)
    d.ellipse((520, 480, 770, 730), fill=(9, 11, 15, 235), outline=(252, 211, 45, 255), width=18)
    d.line((735, 695, 840, 800), fill=(252, 211, 45, 255), width=26)
    if out_png:
        img.resize((512, 512), Image.Resampling.LANCZOS).save(out_png, format="PNG")
    img.resize((256, 256), Image.Resampling.LANCZOS).save(out_ico, format="ICO", sizes=sizes)
    return out_ico


def generate_version_info(out_txt: str) -> str:
    v_str = ".".join(str(x) for x in APP_VERSION)
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={APP_VERSION},
    prodvers={APP_VERSION},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
      StringTable(
        '040904B0',
        [StringStruct('CompanyName', '{COMPANY_NAME}'),
        StringStruct('FileDescription', '{FILE_DESC}'),
        StringStruct('FileVersion', '{v_str}'),
        StringStruct('InternalName', '{APP_NAME}'),
        StringStruct('LegalCopyright', 'Copyright (c) 2026 {COMPANY_NAME}'),
        StringStruct('OriginalFilename', '{APP_NAME}.exe'),
        StringStruct('ProductName', '{APP_NAME}'),
        StringStruct('ProductVersion', '{v_str}')])
      ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    with open(out_txt, "w", encoding="utf-8") as f:
        f.write(content)
    return out_txt


def ensure_pyinstaller():
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", "pyinstaller"])


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    portable = "--portable" in sys.argv
    ensure_pyinstaller()

    png_path = os.path.join(here, "cnt_pick_512.png")
    ico_path = ensure_cnt_pick_icon(os.path.join(here, "cnt_pick.ico"), png_path)
    ver_path = generate_version_info(os.path.join(here, "version_info.txt"))
    sep = ";" if sys.platform.startswith("win") else ":"

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--windowed",
        "--onedir" if portable else "--onefile",
        "--name", APP_NAME,
        "--icon", ico_path,
        "--add-data", f"{ico_path}{sep}.",
        "--add-data", f"{png_path}{sep}.",
        "--collect-binaries", "rawpy",
        "--hidden-import", "rawpy",
        "--collect-binaries", "onnxruntime",
        "--hidden-import", "onnxruntime",
        "--hidden-import", "PIL.ImageCms",
        "--hidden-import", "PIL.ImageOps",
        "--hidden-import", "PIL.ImageFilter",
        "--hidden-import", "PySide6.QtNetwork",
        "--hidden-import", "quick_develop",
        "--hidden-import", "ai_cull_workspace",
        "--hidden-import", "ai_studio_engine",
        "--hidden-import", "explorer_quicklook",
    ]
    if sys.platform.startswith("win") and os.path.isfile(ver_path):
        cmd.extend(["--version-file", ver_path])

    try:
        import cv2
        if hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
            haar = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_alt2.xml")
            if os.path.isfile(haar):
                cmd.extend(["--add-data", f"{haar}{sep}."])
    except Exception:
        pass

    for ex in ("matplotlib", "scipy", "pandas", "tkinter", "unittest", "pytest", "IPython"):
        cmd.extend(["--exclude-module", ex])

    cmd.append("app.py")
    rc = subprocess.call(cmd)
    if rc == 0:
        dist_dir = os.path.join(here, "dist")
        if portable and os.path.isdir(os.path.join(dist_dir, APP_NAME)):
            zip_out = os.path.join(dist_dir, "CNT_Pick_v6_5_Portable.zip")
            with zipfile.ZipFile(zip_out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for rd, _, files in os.walk(os.path.join(dist_dir, APP_NAME)):
                    for f in files:
                        fp = os.path.join(rd, f)
                        zf.write(fp, os.path.relpath(fp, dist_dir))
            print(f"[THANH CONG] File Portable: {zip_out}")
        if sys.platform.startswith("win") and os.path.isdir(dist_dir):
            os.makedirs(os.path.join(dist_dir, "CNT_Pick_AI_Memory", "backups"), exist_ok=True)
            if "--no-open" not in sys.argv:
                try:
                    os.startfile(dist_dir)
                except Exception:
                    pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
