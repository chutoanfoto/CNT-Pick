# -*- coding: utf-8 -*-
"""
CNT Pick v3.0 — Pro Commercial Dialogs Suite (HiDPI Vector Icons + 4-Model Local AI Manager)
Includes:
  - AIModelsDialog: 1-Click Downloader for 4 Local ONNX AI Models (~8.9 MB total)
  - AutoAnalyzeDialog (Ctrl+J): YuNet + FaceMesh 478 + EyeGuard CNN + MobileNetV3 Semantic Culling
  - ClientNumberFilterDialog (Ctrl+Shift+L): Parse Zalo/Messenger messages & ranges (200-205)
  - MultiCamSortDialog (Ctrl+Shift+O): Sync multi-camera offsets, group by date, separate Bride folder
  - ImportCardDialog (Ctrl+G): Import from SD card / drive
  - ExportJpgDialog (Ctrl+Shift+S): Full-Res Ultra-Sharp JPG from real RAW + Camera Color Match + XMP
  - BatchRenameDialog (Ctrl+Shift+R): Collision-safe batch rename
  - SettingsDialog: 5-tab Pro Studio settings (6 Themes + 8 Accents + RAW Color/Sharpness + Editors + AI/Cache)
  - ShortcutsDialog (?): Full keyboard shortcuts cheat sheet
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import platform
import time
import zipfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QSize, Qt, QThread, Signal, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import ai_culling as aic
import raw_engine as reng
from ui_icons import make_icon


def open_in_explorer(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    try:
        if sys.platform.startswith("win"):
            os.startfile(os.path.abspath(path))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def _dialog_header(icon_name: str, title: str, icon_color: str = "#60a5fa") -> QHBoxLayout:
    h = QHBoxLayout()
    h.setSpacing(10)
    ic = QLabel()
    ic.setPixmap(make_icon(icon_name, icon_color, 20).pixmap(20, 20))
    lbl = QLabel(title)
    lbl.setStyleSheet(
        'font-family: "Segoe UI Variable Display", "Segoe UI", Arial, sans-serif; '
        'font-size: 15.5px; font-weight: 800; letter-spacing: 0.2px; background: transparent;'
    )
    h.addWidget(ic)
    h.addWidget(lbl, 1)
    return h


# ---------------------------------------------------------------------------
# Background Workers for Dialogs
# ---------------------------------------------------------------------------

class _ModelDownloadThread(QThread):
    prog = Signal(str, int, int)
    done_one = Signal(str, bool, str)
    done_all = Signal()

    def __init__(self, keys: List[str]):
        super().__init__()
        self.keys = list(keys)
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        for k in self.keys:
            if self._cancel.is_set():
                break
            ok, msg = aic.download_model(
                k,
                progress_cb=lambda d, t, kk=k: self.prog.emit(kk, d, t),
                cancel_event=self._cancel,
            )
            self.done_one.emit(k, ok, msg)
        aic.reload_all_ai_models()
        self.done_all.emit()


class AIAnalyzeWorker(QThread):
    progress = Signal(int, int, str)
    finished_scan = Signal(bool, dict)

    def __init__(self, items: List[reng.PhotoItem], existing_metrics: Dict[int, Dict[str, Any]], max_workers: int = 4):
        super().__init__()
        self.items = items
        self.metrics = dict(existing_metrics)
        self.max_workers = max(2, min(8, max_workers))
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def _one(self, idx: int) -> Tuple[int, Optional[Dict[str, Any]]]:
        if self._cancel.is_set():
            return idx, None
        return idx, reng.analyze_single_photo_metrics(self.items[idx])

    def run(self):
        todo = [i for i in range(len(self.items)) if i not in self.metrics]
        total = len(self.items)
        done = total - len(todo)
        if not todo:
            self.finished_scan.emit(False, self.metrics)
            return

        ex = ThreadPoolExecutor(max_workers=self.max_workers)
        in_flight = set()
        it = iter(todo)
        exhausted = False
        window = self.max_workers * 2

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
                done_futs, in_flight = wait(in_flight, timeout=0.07, return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    if self._cancel.is_set():
                        break
                    try:
                        idx, m = fut.result()
                        if m is not None:
                            self.metrics[idx] = m
                        done += 1
                        self.progress.emit(done, total, self.items[idx].display_name)
                    except Exception:
                        done += 1
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

        self.finished_scan.emit(self._cancel.is_set(), self.metrics)


class SharpJpgExportWorker(QThread):
    progress = Signal(int, int, str, bool, str)
    finished_all = Signal(dict)

    def __init__(
        self,
        items: List[reng.PhotoItem],
        out_dir: str,
        quality: int,
        subsampling: int,
        max_long_edge: int,
        sharpen_amount: float,
        contrast_boost: float,
        use_paired_jpg: bool,
        color_mode: str,
        max_workers: int,
    ):
        super().__init__()
        self.items = items
        self.out_dir = out_dir
        self.quality = quality
        self.subsampling = subsampling
        self.max_long_edge = max_long_edge
        self.sharpen_amount = sharpen_amount
        self.contrast_boost = contrast_boost
        self.use_paired_jpg = use_paired_jpg
        self.color_mode = color_mode
        self.max_workers = max_workers
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        res = reng.batch_export_sharp_jpgs(
            self.items,
            out_dir=self.out_dir,
            quality=self.quality,
            subsampling=self.subsampling,
            max_long_edge=self.max_long_edge,
            sharpen_amount=self.sharpen_amount,
            contrast_boost=self.contrast_boost,
            use_paired_jpg_if_exists=self.use_paired_jpg,
            color_mode=self.color_mode,
            max_workers=self.max_workers,
            progress_cb=lambda d, t, nm, ok, msg: self.progress.emit(d, t, nm, ok, msg),
            cancel_event=self._cancel,
        )
        self.finished_all.emit(res)


class CardImportWorker(QThread):
    progress = Signal(int, int, str)
    finished_imp = Signal(int, int, str)

    def __init__(self, src_dir: str, dst_dir: str, by_date: bool, raw_only: bool, jpg_only: bool, skip_existing: bool):
        super().__init__()
        self.src_dir = src_dir
        self.dst_dir = dst_dir
        self.by_date = by_date
        self.raw_only = raw_only
        self.jpg_only = jpg_only
        self.skip_existing = skip_existing
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        files = []
        for root_d, _, fnames in os.walk(self.src_dir):
            for nm in sorted(fnames):
                ext = os.path.splitext(nm)[1].lower()
                if self.raw_only and ext not in reng.RAW_EXTENSIONS:
                    continue
                if self.jpg_only and ext not in reng.STD_EXTENSIONS:
                    continue
                if not self.raw_only and not self.jpg_only and ext not in (reng.ALL_PHOTO_EXTENSIONS | reng.VIDEO_EXTENSIONS):
                    continue
                files.append(os.path.join(root_d, nm))

        total = len(files)
        ok_c, skip_c = 0, 0
        os.makedirs(self.dst_dir, exist_ok=True)
        for idx, src in enumerate(files, 1):
            if self._cancel.is_set():
                break
            nm = os.path.basename(src)
            target_dir = self.dst_dir
            if self.by_date:
                try:
                    ts = os.path.getmtime(src)
                    target_dir = os.path.join(self.dst_dir, datetime.fromtimestamp(ts).strftime("%Y-%m-%d"))
                except Exception:
                    pass
            os.makedirs(target_dir, exist_ok=True)
            dst = os.path.join(target_dir, nm)
            if self.skip_existing and os.path.isfile(dst):
                skip_c += 1
            else:
                try:
                    shutil.copy2(src, dst)
                    ok_c += 1
                except Exception:
                    pass
            self.progress.emit(idx, total, nm)
        self.finished_imp.emit(ok_c, skip_c, self.dst_dir)


# ---------------------------------------------------------------------------
# 0. Pro Local AI Models Manager Dialog (4 Verified ONNX Models ~8.9 MB)
# ---------------------------------------------------------------------------

class AIModelsDialog(QDialog):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._dl: Optional[_ModelDownloadThread] = None
        self.setWindowTitle(f"Quản lý Gói AI Local Offline — CNT Pick v{reng.APP_VERSION_STR}")
        self.resize(690, 500)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        lay.addLayout(_dialog_header("ai_chip", "Bộ 4 Model AI Lọc Ảnh Offline (Tổng ~8.9 MB)", "#a3e635"))

        sub = QLabel(
            "Tải 1 lần duy nhất và chạy 100% offline trên máy tính, không cần mạng hay đăng nhập. "
            "Kết hợp đồng thời nhận diện khuôn mặt YuNet, 478 điểm mí mắt MediaPipe, CNN phân loại nhắm mắt "
            "(độ chính xác 98.6%) và vector ngữ nghĩa MobileNetV3 để gom cụm ảnh trùng cực chuẩn."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94a3b8; font-size: 11.5px; line-height: 1.4;")
        lay.addWidget(sub)

        ort_ok = aic.is_onnxruntime_available()
        ort_lbl = QLabel(
            "✓ ONNXRuntime đã sẵn sàng — hỗ trợ tăng tốc đầy đủ cả 4 Model AI Local."
            if ort_ok else
            "⚠ Chưa phát hiện onnxruntime — chạy lệnh: .venv\\Scripts\\pip.exe install onnxruntime"
        )
        ort_lbl.setStyleSheet(f"color: {'#4ade80' if ort_ok else '#fbbf24'}; font-weight: 700; font-size: 11.5px;")
        lay.addWidget(ort_lbl)

        self.cards_box = QVBoxLayout()
        self.cards_box.setSpacing(7)
        lay.addLayout(self.cards_box, 1)

        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        self.lbl_st = QLabel("")
        self.lbl_st.setStyleSheet("color: #fde047; font-size: 11px; font-weight: 600;")
        lay.addWidget(self.lbl_st)

        foot = QHBoxLayout()
        b_dir = QPushButton(" Mở thư mục Model")
        b_dir.setIcon(make_icon("folder", "#7dd3fc", 14))
        b_dir.clicked.connect(lambda: open_in_explorer(aic.get_models_dir()))
        foot.addWidget(b_dir)
        foot.addStretch()

        self.btn_cancel = QPushButton("Hủy tải")
        self.btn_cancel.setObjectName("DangerBtn")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(lambda: self._dl.cancel() if self._dl else None)

        self.btn_dl_all = QPushButton(" Tải tất cả Model AI")
        self.btn_dl_all.setIcon(make_icon("download", "#ffffff", 14))
        self.btn_dl_all.setObjectName("AccentBtn")
        self.btn_dl_all.clicked.connect(self._dl_missing)

        b_close = QPushButton("Đóng")
        b_close.clicked.connect(self.accept)

        foot.addWidget(self.btn_cancel)
        foot.addWidget(self.btn_dl_all)
        foot.addWidget(b_close)
        lay.addLayout(foot)

        self._refresh_cards()

    def _refresh_cards(self):
        while self.cards_box.count():
            it = self.cards_box.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

        sts = aic.get_all_models_status()
        miss = [k for k, v in sts.items() if not v["ready"]]
        self.btn_dl_all.setEnabled(len(miss) > 0)
        self.btn_dl_all.setText("✓ Đã đủ 4/4 Model AI Pro" if not miss else f" Tải {len(miss)} Model còn thiếu")

        for key, info in sts.items():
            c = QFrame()
            c.setObjectName("PanelCard")
            hl = QHBoxLayout(c)
            hl.setContentsMargins(12, 9, 12, 9)
            hl.setSpacing(10)

            vc = QVBoxLayout()
            vc.setSpacing(2)
            t1 = QLabel(info["title"])
            t1.setStyleSheet("font-weight: 700; font-size: 12px; border: none; background: transparent;")
            t2 = QLabel(info["desc"])
            t2.setWordWrap(True)
            t2.setStyleSheet("color: #94a3b8; font-size: 10.5px; border: none; background: transparent;")
            t3 = QLabel(f"Tệp: {info['filename']}  ·  ~{info['expected_mb']} MB")
            t3.setStyleSheet("color: #64748b; font-size: 10px; border: none; background: transparent;")
            vc.addWidget(t1)
            vc.addWidget(t2)
            vc.addWidget(t3)
            hl.addLayout(vc, 1)

            if info["ready"]:
                bg = QLabel(f"✓ Sẵn sàng\n({info['actual_mb']} MB)")
                bg.setAlignment(Qt.AlignmentFlag.AlignCenter)
                bg.setStyleSheet("color: #4ade80; font-weight: 800; font-size: 11px; border: none; background: transparent;")
                hl.addWidget(bg)
            else:
                b = QPushButton("Tải ngay")
                b.clicked.connect(lambda checked=False, kk=key: self._start_dl([kk]))
                hl.addWidget(b)
            self.cards_box.addWidget(c)

    def _dl_missing(self):
        sts = aic.get_all_models_status()
        miss = [k for k, v in sts.items() if not v["ready"]]
        if miss:
            self._start_dl(miss)

    def _start_dl(self, keys: List[str]):
        if self._dl and self._dl.isRunning():
            return
        self.pbar.setVisible(True)
        self.pbar.setMaximum(100)
        self.pbar.setValue(0)
        self.btn_dl_all.setEnabled(False)
        self.btn_cancel.setVisible(True)

        self._dl = _ModelDownloadThread(keys)
        self._dl.prog.connect(self._on_prog)
        self._dl.done_one.connect(self._on_one)
        self._dl.done_all.connect(self._on_done)
        self._dl.start()

    def _on_prog(self, key: str, done_b: int, tot_b: int):
        fn = aic.AI_MODEL_SPECS.get(key, {}).get("filename", key)
        if tot_b > 0:
            self.pbar.setValue(int(done_b * 100 / tot_b))
            self.pbar.setFormat(f"Đang tải {fn}: {done_b/(1024*1024):.2f} / {tot_b/(1024*1024):.2f} MB (%p%)")
        else:
            self.pbar.setFormat(f"Đang tải {fn}: {done_b/(1024*1024):.2f} MB")

    def _on_one(self, key: str, ok: bool, msg: str):
        self.lbl_st.setText(("✓ " if ok else "⚠ ") + msg)
        self._refresh_cards()

    def _on_done(self):
        self.pbar.setVisible(False)
        self.btn_cancel.setVisible(False)
        self._refresh_cards()
        self.main_win.refresh_ai_models_pill()


# ---------------------------------------------------------------------------
# 1. Auto-Analysis Dialog ("Phân tích ảnh tự động" — Ctrl+J)
# ---------------------------------------------------------------------------

class AutoAnalyzeDialog(QDialog):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._worker: Optional[AIAnalyzeWorker] = None
        self.setWindowTitle("Phân tích ảnh tự động (AI Local Pro) — CNT Pick")
        self.resize(590, 560)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        lay.addLayout(_dialog_header("sparkle", "Phân tích ảnh tự động (AI Local Pro)", "#a78bfa"))

        # AI Model Readiness Banner
        self.ai_banner = QFrame()
        self.ai_banner.setObjectName("PanelCard")
        abl = QHBoxLayout(self.ai_banner)
        abl.setContentsMargins(12, 8, 12, 8)
        self.lbl_ai_state = QLabel("")
        self.lbl_ai_state.setWordWrap(True)
        self.lbl_ai_state.setStyleSheet("font-size: 11px; font-weight: 700; border: none; background: transparent;")
        self.btn_manage_ai = QPushButton(" Gói AI (~8.9 MB)")
        self.btn_manage_ai.setIcon(make_icon("download", "#fde047", 13))
        self.btn_manage_ai.clicked.connect(self._open_models)
        abl.addWidget(self.lbl_ai_state, 1)
        abl.addWidget(self.btn_manage_ai)
        lay.addWidget(self.ai_banner)
        self._refresh_ai_banner()

        n_tot = len(main_win.items)
        n_done = len(main_win.ai_metrics_cache)
        self.lbl_sub = QLabel(f"{n_tot} ảnh trong thư mục, đã phân tích {n_done}.")
        self.lbl_sub.setStyleSheet("color: #94a3b8; font-size: 12px;")
        lay.addWidget(self.lbl_sub)

        self.chk_dup = QCheckBox("Ảnh trùng & chụp liên tiếp (MobileNetV3 1024-D Cosine — giữ tấm đẹp nhất)")
        self.chk_dup.setChecked(True)
        self.chk_blur = QCheckBox("Ảnh mờ, rung, lệch nét (đo nét khu trú đúng vùng mắt/mặt)")
        self.chk_blur.setChecked(True)
        self.chk_exp = QCheckBox("Ảnh quá tối / cháy sáng (chống báo nhầm váy cưới trắng)")
        self.chk_exp.setChecked(False)
        self.chk_blink = QCheckBox("Nhắm mắt (AI kép MediaPipe FaceMesh 478 + EyeGuard CNN 98.6%)")
        self.chk_blink.setChecked(True)
        for c in (self.chk_dup, self.chk_blur, self.chk_exp, self.chk_blink):
            lay.addWidget(c)

        r_sens = QHBoxLayout()
        l_s = QLabel("Độ nhạy lọc:")
        l_s.setStyleSheet("color: #94a3b8; font-size: 11.5px; font-weight: 700;")
        self.cmb_sens = QComboBox()
        self.cmb_sens.addItem("Thấp (chặt — ít báo nhầm)", "low")
        self.cmb_sens.addItem("Vừa (khuyên dùng cho cưới / sự kiện)", "medium")
        self.cmb_sens.addItem("Cao (nhạy hơn)", "high")
        self.cmb_sens.setCurrentIndex(1)
        r_sens.addWidget(l_s)
        r_sens.addWidget(self.cmb_sens, 1)
        lay.addLayout(r_sens)

        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        self.res_card = QFrame()
        self.res_card.setObjectName("PanelCard")
        rc = QVBoxLayout(self.res_card)
        rc.setContentsMargins(14, 12, 14, 12)
        rc.setSpacing(6)

        self._row_labels: Dict[str, QLabel] = {}
        row_defs = [
            ("reject", "0   Ảnh nên bỏ (tổng)", "ai_reject"),
            ("dup",    "0   Ảnh trùng / giống nhau (0 nhóm, đã giữ tấm đẹp nhất)", "ai_dup"),
            ("blur",   "0   Ảnh mờ / rung / lệch nét mắt", "ai_blur"),
            ("exp",    "0   Quá tối / cháy sáng", "ai_exp"),
            ("blink",  "0   Nhắm mắt (chủ thể chính)", "ai_blink"),
            ("pass",   "0   Ảnh đạt yêu cầu", "ai_pass"),
        ]
        for key, init_txt, filter_key in row_defs:
            hr = QHBoxLayout()
            lbl = QLabel(init_txt)
            lbl.setStyleSheet("font-weight: 700; font-size: 12px; background: transparent; border: none;")
            btn_v = QPushButton("Xem")
            btn_v.setFixedWidth(58)
            btn_v.clicked.connect(lambda checked=False, fk=filter_key: self._view_filter(fk))
            hr.addWidget(lbl, 1)
            hr.addWidget(btn_v)
            rc.addLayout(hr)
            self._row_labels[key] = lbl

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        b_sel_rej = QPushButton("Chọn ảnh nên bỏ")
        b_sel_rej.clicked.connect(self._select_rejects)
        b_red_rej = QPushButton("Gắn nhãn Đỏ ảnh nên bỏ")
        b_red_rej.clicked.connect(self._label_red_rejects)
        b_tag_ok = QPushButton("Tag ảnh đạt")
        b_tag_ok.clicked.connect(self._tag_passed)
        act_row.addWidget(b_sel_rej)
        act_row.addWidget(b_red_rej)
        act_row.addWidget(b_tag_ok)
        rc.addSpacing(4)
        rc.addLayout(act_row)
        lay.addWidget(self.res_card)

        foot = QHBoxLayout()
        self.btn_rescan = QPushButton("Quét mới lại từ đầu")
        self.btn_rescan.setVisible(n_done > 0)
        self.btn_rescan.clicked.connect(self._force_rescan)
        foot.addWidget(self.btn_rescan)
        foot.addStretch()

        self.btn_cancel = QPushButton("Hủy quét")
        self.btn_cancel.setObjectName("DangerBtn")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(lambda: self._worker.cancel() if self._worker else None)

        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(self.accept)

        self.btn_run = QPushButton("Áp dụng lại" if n_done == n_tot and n_tot > 0 else "Bắt đầu phân tích")
        self.btn_run.setObjectName("AccentBtn")
        self.btn_run.clicked.connect(self._run_or_reapply)

        foot.addWidget(self.btn_cancel)
        foot.addWidget(btn_close)
        foot.addWidget(self.btn_run)
        lay.addLayout(foot)

        if n_done > 0:
            self._reapply_thresholds()

    def _refresh_ai_banner(self):
        rdy, tot = aic.count_ready_models()
        ort_ok = aic.is_onnxruntime_available()
        if rdy == tot and ort_ok:
            self.lbl_ai_state.setText("✓ AI Local Pro 4/4 sẵn sàng: YuNet + FaceMesh 478 + EyeGuard CNN + MobileNetV3")
            self.lbl_ai_state.setStyleSheet("color: #4ade80; font-size: 11px; font-weight: 700; border: none; background: transparent;")
            self.btn_manage_ai.setText(" Đủ 4/4 AI")
        elif rdy > 0 and ort_ok:
            self.lbl_ai_state.setText(f"Đã có {rdy}/{tot} Model AI Local — nên tải đủ để bắt nhắm mắt & ảnh trùng chuẩn nhất.")
            self.lbl_ai_state.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 700; border: none; background: transparent;")
            self.btn_manage_ai.setText(f" Tải thêm ({tot - rdy})")
        else:
            self.lbl_ai_state.setText("Đang dùng chế độ cơ bản (Haar + dHash) — bấm tải 4 Model AI Local (~8.9 MB) để nâng cấp Pro!")
            self.lbl_ai_state.setStyleSheet("color: #fde047; font-size: 11px; font-weight: 700; border: none; background: transparent;")
            self.btn_manage_ai.setText(" Tải AI Pro (~8.9 MB)")

    def _open_models(self):
        AIModelsDialog(self.main_win, self).exec()
        self._refresh_ai_banner()

    def _force_rescan(self):
        self.main_win.ai_metrics_cache.clear()
        self._run_or_reapply()

    def _reapply_thresholds(self):
        st = reng.apply_ai_analysis_thresholds(
            self.main_win.items,
            self.main_win.ai_metrics_cache,
            check_dup=self.chk_dup.isChecked(),
            check_blur=self.chk_blur.isChecked(),
            check_exposure=self.chk_exp.isChecked(),
            check_blink=self.chk_blink.isChecked(),
            sensitivity=str(self.cmb_sens.currentData() or "medium"),
        )
        self.lbl_sub.setText(f"{len(self.main_win.items)} ảnh trong thư mục, đã phân tích {st['analyzed']}.")
        self._row_labels["reject"].setText(f"{st['reject_total']}   Ảnh nên bỏ (tổng)")
        self._row_labels["dup"].setText(f"{st['dup_discard']}   Ảnh trùng / giống nhau ({st['dup_groups']} nhóm, đã giữ tấm đẹp nhất)")
        self._row_labels["blur"].setText(f"{st['blur']}   Ảnh mờ / rung / lệch nét mắt")
        self._row_labels["exp"].setText(f"{st['exposure']}   Quá tối / cháy sáng")
        self._row_labels["blink"].setText(f"{st['blink']}   Nhắm mắt (chủ thể chính)")
        self._row_labels["pass"].setText(f"{st['pass']}   Ảnh đạt yêu cầu")
        self.btn_rescan.setVisible(st["analyzed"] > 0)
        self.main_win.refresh_all_views()

    def _run_or_reapply(self):
        if not self.main_win.items:
            return
        if len(self.main_win.ai_metrics_cache) >= len(self.main_win.items):
            self._reapply_thresholds()
            return
        if self._worker and self._worker.isRunning():
            return
        self.pbar.setVisible(True)
        self.pbar.setMaximum(len(self.main_win.items))
        self.pbar.setValue(len(self.main_win.ai_metrics_cache))
        self.btn_run.setEnabled(False)
        self.btn_rescan.setEnabled(False)
        self.btn_cancel.setVisible(True)

        self._worker = AIAnalyzeWorker(
            self.main_win.items,
            self.main_win.ai_metrics_cache,
            max_workers=max(2, min(6, (os.cpu_count() or 4) // 2)),
        )
        self._worker.progress.connect(lambda d, t, nm: (self.pbar.setValue(d), self.pbar.setFormat(f"AI phân tích {d}/{t} — {nm}")))
        self._worker.finished_scan.connect(self._on_finished)
        self._worker.start()

    def _on_finished(self, cancelled: bool, metrics: dict):
        self.main_win.ai_metrics_cache = metrics
        self.pbar.setVisible(False)
        self.btn_cancel.setVisible(False)
        self.btn_run.setEnabled(True)
        self.btn_rescan.setEnabled(True)
        self.btn_run.setText("Áp dụng lại")
        self._reapply_thresholds()

    def _view_filter(self, filter_key: str):
        self.main_win.apply_ai_filter(filter_key)
        self.accept()

    def _select_rejects(self):
        idxs = [i for i, x in enumerate(self.main_win.items) if x.is_ai_reject]
        self.main_win.select_item_indices(idxs)
        self.accept()

    def _label_red_rejects(self):
        cnt = 0
        for it in self.main_win.items:
            if it.is_ai_reject:
                it.color_label = "red"
                reng.write_xmp_metadata(it)
                cnt += 1
        self.main_win.refresh_all_views()
        QMessageBox.information(self, "Đã gắn nhãn Đỏ", f"Đã gắn nhãn Đỏ (Red) cho {cnt} ảnh nên bỏ.")

    def _tag_passed(self):
        cnt = 0
        for it in self.main_win.items:
            if it.ai_analyzed and not it.is_ai_reject:
                it.tagged = True
                reng.write_xmp_metadata(it)
                cnt += 1
        self.main_win.refresh_all_views()
        QMessageBox.information(self, "Đã Tag ảnh đạt", f"Đã đánh dấu Tag cho {cnt} ảnh đạt yêu cầu.")


# ---------------------------------------------------------------------------
# 2. Client Number Filter Dialog ("Lọc ảnh theo số khách chọn" — Ctrl+Shift+L)
# ---------------------------------------------------------------------------

class ClientNumberFilterDialog(QDialog):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._matched_items: List[reng.PhotoItem] = []
        self._matched_indices: List[int] = []
        self.setWindowTitle("Lọc ảnh theo số khách chọn — CNT Pick")
        self.resize(780, 450)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        root.addLayout(_dialog_header("hash_num", "Lọc ảnh theo số khách chọn", "#38bdf8"))

        cols = QHBoxLayout()
        cols.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(6)
        l1 = QLabel("Dán số ảnh khách chọn\n(dán nguyên tin nhắn Zalo/Messenger cũng được; 200-205 = từ 200 đến 205)")
        l1.setStyleSheet("color: #94a3b8; font-size: 11px;")
        left.addWidget(l1)

        self.txt_nums = QTextEdit()
        self.txt_nums.setPlaceholderText("Ví dụ: 12, 45, 0123\n200-205")
        left.addWidget(self.txt_nums, 1)

        l_dir = QLabel("Thư mục ảnh")
        l_dir.setStyleSheet("color: #94a3b8; font-size: 11px;")
        left.addWidget(l_dir)

        r_dir = QHBoxLayout()
        self.txt_dir = QLineEdit(main_win.current_folder)
        b_dir = QPushButton("Chọn...")
        b_dir.clicked.connect(self._browse_dir)
        r_dir.addWidget(self.txt_dir, 1)
        r_dir.addWidget(b_dir)
        left.addLayout(r_dir)
        cols.addLayout(left, 5)

        right = QVBoxLayout()
        right.setSpacing(6)
        l2 = QLabel("Kết quả kiểm tra")
        l2.setStyleSheet("font-weight: 700; font-size: 12px;")
        right.addWidget(l2)

        self.txt_res = QTextEdit()
        self.txt_res.setReadOnly(True)
        self.txt_res.setPlainText("Dán số rồi bấm Kiểm tra.")
        right.addWidget(self.txt_res, 1)
        cols.addLayout(right, 6)
        root.addLayout(cols, 1)

        foot = QHBoxLayout()
        btn_check = QPushButton("Kiểm tra")
        btn_check.clicked.connect(self._do_check)
        foot.addWidget(btn_check)
        foot.addStretch()

        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(self.reject)

        self.btn_sel_grid = QPushButton("Chọn trong lưới")
        self.btn_sel_grid.setEnabled(False)
        self.btn_sel_grid.clicked.connect(self._select_in_grid)

        self.btn_copy = QPushButton("Copy tới...")
        self.btn_copy.setEnabled(False)
        self.btn_copy.clicked.connect(lambda: self._transfer(move=False))

        self.btn_move = QPushButton("Di chuyển tới...")
        self.btn_move.setObjectName("AccentBtn")
        self.btn_move.setEnabled(False)
        self.btn_move.clicked.connect(lambda: self._transfer(move=True))

        foot.addWidget(btn_close)
        foot.addWidget(self.btn_sel_grid)
        foot.addWidget(self.btn_copy)
        foot.addWidget(self.btn_move)
        root.addLayout(foot)

    def _browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục ảnh cần lọc", self.txt_dir.text().strip())
        if d:
            self.txt_dir.setText(d)

    def _do_check(self):
        raw = self.txt_nums.toPlainText()
        nums = reng.parse_client_photo_numbers(raw)
        if not nums:
            self.txt_res.setPlainText("Không tìm thấy số ảnh hợp lệ nào trong nội dung bạn dán.")
            return

        folder = self.txt_dir.text().strip()
        same_as_open = bool(folder and self.main_win.current_folder and os.path.normcase(os.path.abspath(folder)) == os.path.normcase(os.path.abspath(self.main_win.current_folder)))
        pool_items = self.main_win.items if same_as_open else reng.scan_folder_photos(folder, "paired")

        idxs, missing = reng.match_items_by_client_numbers(pool_items, nums)
        self._matched_indices = idxs if same_as_open else []
        self._matched_items = [pool_items[i] for i in idxs]

        lines = [
            f"✓ Đã tách được {len(nums)} số từ tin nhắn.",
            f"✓ Tìm thấy {len(self._matched_items)} ảnh khớp trong thư mục.",
        ]
        if missing:
            lines.append(f"⚠ Không tìm thấy ({len(missing)} số): {', '.join(missing[:40])}" + ("..." if len(missing) > 40 else ""))
        lines.append("\nDanh sách ảnh khớp:")
        for it in self._matched_items[:120]:
            lines.append(f"  • {it.display_name} ({it.badge_type})")
        if len(self._matched_items) > 120:
            lines.append(f"  ... và {len(self._matched_items) - 120} ảnh nữa.")

        self.txt_res.setPlainText("\n".join(lines))
        has_hit = len(self._matched_items) > 0
        self.btn_sel_grid.setEnabled(has_hit and same_as_open)
        self.btn_copy.setEnabled(has_hit)
        self.btn_move.setEnabled(has_hit)

    def _select_in_grid(self):
        if self._matched_indices:
            self.main_win.select_item_indices(self._matched_indices)
            self.accept()

    def _transfer(self, move: bool):
        if not self._matched_items:
            return
        title = "Chọn thư mục đích để DI CHUYỂN ảnh" if move else "Chọn thư mục đích để COPY ảnh"
        default_dst = os.path.join(self.txt_dir.text().strip() or os.path.expanduser("~"), "_KhachChon")
        dst = QFileDialog.getExistingDirectory(self, title, default_dst)
        if not dst:
            return
        ok_c, fail_c = reng.transfer_photo_items(self._matched_items, dst, move=move, include_xmp=True)
        verb = "di chuyển" if move else "copy"
        QMessageBox.information(self, "Hoàn tất", f"Đã {verb} {ok_c} ảnh (kèm RAW+JPG+XMP nếu có). Lỗi: {fail_c}.")
        if move:
            self.main_win.reload_current_folder()
        open_in_explorer(dst)


# ---------------------------------------------------------------------------
# 3. Multi-Camera Sort & Rename Dialog (Ctrl+Shift+O)
# ---------------------------------------------------------------------------

class MultiCamSortDialog(QDialog):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._cam_rows: List[Dict[str, Any]] = []
        self.setWindowTitle("Sắp xếp & đổi tên bộ ảnh nhiều máy — CNT Pick")
        self.resize(780, 520)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        lay.addLayout(_dialog_header("multicam", "Sắp xếp & đổi tên bộ ảnh nhiều máy", "#fbbf24"))

        sub = QLabel("Thư mục tổng (mỗi thư mục con là ảnh của 1 máy, JPG và RAW để cạnh nhau)")
        sub.setStyleSheet("color: #94a3b8; font-size: 11px;")
        lay.addWidget(sub)

        r_root = QHBoxLayout()
        self.txt_root = QLineEdit(main_win.current_folder)
        b_root = QPushButton("Chọn...")
        b_root.clicked.connect(self._browse_root)
        r_root.addWidget(self.txt_root, 1)
        r_root.addWidget(b_root)
        lay.addLayout(r_root)

        r_cfg = QHBoxLayout()
        r_cfg.setSpacing(10)
        v1 = QVBoxLayout()
        v1.addWidget(QLabel("Tên ảnh (tiền tố)"))
        self.txt_prefix = QLineEdit("CNT")
        self.txt_prefix.textChanged.connect(self._update_example)
        v1.addWidget(self.txt_prefix)

        v2 = QVBoxLayout()
        v2.addWidget(QLabel("Số bắt đầu"))
        self.spin_start = QSpinBox()
        self.spin_start.setRange(1, 99999)
        self.spin_start.setValue(1)
        self.spin_start.valueChanged.connect(self._update_example)
        v2.addWidget(self.spin_start)

        v3 = QVBoxLayout()
        v3.addWidget(QLabel("Số chữ số"))
        self.cmb_digits = QComboBox()
        self.cmb_digits.addItem("3 (001)", 3)
        self.cmb_digits.addItem("4 (0001)", 4)
        self.cmb_digits.addItem("5 (00001)", 5)
        self.cmb_digits.setCurrentIndex(1)
        self.cmb_digits.currentIndexChanged.connect(self._update_example)
        v3.addWidget(self.cmb_digits)

        r_cfg.addLayout(v1, 3)
        r_cfg.addLayout(v2, 2)
        r_cfg.addLayout(v3, 2)
        lay.addLayout(r_cfg)

        self.lbl_ex = QLabel("Ảnh sẽ có tên: CNT_0001, CNT_0002...")
        self.lbl_ex.setStyleSheet("color: #94a3b8; font-size: 11px;")
        lay.addWidget(self.lbl_ex)

        l_cam = QLabel("Các máy ảnh (thư mục con) · máy chạy nhanh 30 phút nhập -30, chậm 1 tiếng nhập 60")
        l_cam.setStyleSheet("font-weight: 700; font-size: 11.5px; margin-top: 4px;")
        lay.addWidget(l_cam)

        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(["Thư mục", "JPG", "RAW", "Video", "Lệch giờ (phút)", "Nhà Gái tách riêng"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c_i in (1, 2, 3, 4, 5):
            self.tbl.horizontalHeader().setSectionResizeMode(c_i, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.setMinimumHeight(135)
        lay.addWidget(self.tbl, 1)

        self.chk_by_date = QCheckBox("Gom ảnh mọi máy vào thư mục theo ngày chụp (vd. 2026-12-11)")
        self.chk_by_date.setChecked(True)
        self.chk_pair_only = QCheckBox("Chỉ đặt tên ảnh có đủ cặp JPG + RAW; ảnh thiếu cặp chuyển vào File_Lẻ")
        self.chk_pair_only.setChecked(False)
        self.chk_move_vid = QCheckBox("Chuyển video vào File_Video, file không phải ảnh vào File_Rác")
        self.chk_move_vid.setChecked(True)
        for c in (self.chk_by_date, self.chk_pair_only, self.chk_move_vid):
            lay.addWidget(c)

        r_br = QHBoxLayout()
        r_br.addWidget(QLabel("Đuôi tên thư mục Nhà Gái:"))
        self.txt_bride = QLineEdit("Nhà Gái")
        self.txt_bride.setFixedWidth(180)
        r_br.addWidget(self.txt_bride)
        r_br.addStretch()
        lay.addLayout(r_br)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_cancel = QPushButton("Huỷ")
        btn_cancel.clicked.connect(self.reject)
        btn_preview = QPushButton("Xem trước & Thực hiện ›")
        btn_preview.setObjectName("AccentBtn")
        btn_preview.clicked.connect(self._preview_and_execute)
        foot.addWidget(btn_cancel)
        foot.addWidget(btn_preview)
        lay.addLayout(foot)

        self._scan_root()
        self._update_example()

    def _browse_root(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục tổng chứa các máy ảnh", self.txt_root.text().strip())
        if d:
            self.txt_root.setText(d)
            self._scan_root()

    def _update_example(self):
        pre = self.txt_prefix.text().strip() or "CNT"
        st = self.spin_start.value()
        dg = int(self.cmb_digits.currentData() or 4)
        self.lbl_ex.setText(f"Ảnh sẽ có tên: {pre}_{st:0{dg}d}, {pre}_{st+1:0{dg}d}...")

    def _scan_root(self):
        self._cam_rows = reng.inspect_multicam_root(self.txt_root.text().strip())
        self.tbl.setRowCount(len(self._cam_rows))
        for r, info in enumerate(self._cam_rows):
            it_nm = QTableWidgetItem(info["name"])
            it_nm.setIcon(make_icon("folder", "#fbbf24", 14))
            it_nm.setFlags(it_nm.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl.setItem(r, 0, it_nm)
            for col_i, k in ((1, "jpg"), (2, "raw"), (3, "video")):
                it_v = QTableWidgetItem(str(info[k]))
                it_v.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it_v.setFlags(it_v.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl.setItem(r, col_i, it_v)

            sp_off = QSpinBox()
            sp_off.setRange(-1440, 1440)
            sp_off.setValue(int(info.get("offset_min", 0)))
            self.tbl.setCellWidget(r, 4, sp_off)

            cb_w = QWidget()
            cbl = QHBoxLayout(cb_w)
            cbl.setContentsMargins(6, 0, 6, 0)
            cb = QCheckBox("Nhà Gái")
            cb.setChecked(bool(info.get("is_bride", False)))
            cbl.addWidget(cb)
            self.tbl.setCellWidget(r, 5, cb_w)

    def _preview_and_execute(self):
        if not self._cam_rows:
            QMessageBox.information(self, "Trống", "Không tìm thấy ảnh nào trong thư mục tổng.")
            return
        for r, info in enumerate(self._cam_rows):
            sp = self.tbl.cellWidget(r, 4)
            if isinstance(sp, QSpinBox):
                info["offset_min"] = sp.value()
            cb_w = self.tbl.cellWidget(r, 5)
            cb = cb_w.findChild(QCheckBox) if cb_w else None
            if cb:
                info["is_bride"] = cb.isChecked()

        plan = reng.plan_multicam_sort_rename(
            root_dir=self.txt_root.text().strip(),
            cam_configs=self._cam_rows,
            prefix=self.txt_prefix.text().strip() or "CNT",
            start_num=self.spin_start.value(),
            digits=int(self.cmb_digits.currentData() or 4),
            group_by_date=self.chk_by_date.isChecked(),
            require_pair_jpg_raw=self.chk_pair_only.isChecked(),
            move_video_and_junk=self.chk_move_vid.isChecked(),
            bride_suffix=self.txt_bride.text().strip(),
        )
        if not plan:
            QMessageBox.information(self, "Không có thay đổi", "Không có tệp nào cần sắp xếp/đổi tên.")
            return

        sample = "\n".join(f"• {os.path.basename(s)}  →  {os.path.relpath(d, self.txt_root.text().strip())}" for s, d, _ in plan[:18])
        if len(plan) > 18:
            sample += f"\n... và {len(plan) - 18} tệp nữa."
        ans = QMessageBox.question(
            self,
            f"Xác nhận đổi tên & sắp xếp ({len(plan)} tệp)",
            f"Hệ thống sẽ sắp xếp & đổi tên an toàn {len(plan)} tệp:\n\n{sample}\n\nBạn muốn thực hiện ngay?",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        ok_c, fail_c = reng.execute_multicam_plan(plan)
        QMessageBox.information(self, "Hoàn tất", f"Đã sắp xếp & đổi tên thành công {ok_c} tệp (lỗi: {fail_c}).")
        self.main_win.reload_current_folder()
        self.accept()


# ---------------------------------------------------------------------------
# 4. SD Card / Folder Importer (Ctrl+G)
# ---------------------------------------------------------------------------

class ImportCardDialog(QDialog):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._worker: Optional[CardImportWorker] = None
        self.setWindowTitle("Nhập ảnh từ thẻ nhớ / thư mục — CNT Pick")
        self.resize(560, 320)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        lay.addLayout(_dialog_header("import", "Nhập ảnh từ thẻ nhớ / ổ đĩa", "#60a5fa"))

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Nguồn (thẻ nhớ):"))
        self.txt_src = QLineEdit()
        self.txt_src.setPlaceholderText("Chọn thẻ nhớ hoặc thư mục DCIM...")
        b_src = QPushButton("Chọn...")
        b_src.clicked.connect(self._browse_src)
        r1.addWidget(self.txt_src, 1)
        r1.addWidget(b_src)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Thư mục lưu đích:"))
        self.txt_dst = QLineEdit(main_win.current_folder)
        b_dst = QPushButton("Chọn...")
        b_dst.clicked.connect(self._browse_dst)
        r2.addWidget(self.txt_dst, 1)
        r2.addWidget(b_dst)
        lay.addLayout(r2)

        r3 = QHBoxLayout()
        r3.addWidget(QLabel("Loại file nhập:"))
        self.cmb_kind = QComboBox()
        self.cmb_kind.addItem("Tất cả (RAW + JPG + Video)", "all")
        self.cmb_kind.addItem("Chỉ file RAW (.ARW, .CR3, .NEF...)", "raw")
        self.cmb_kind.addItem("Chỉ file JPG / PNG", "jpg")
        r3.addWidget(self.cmb_kind, 1)
        lay.addLayout(r3)

        self.chk_date = QCheckBox("Tự chia thư mục con theo ngày chụp (YYYY-MM-DD)")
        self.chk_date.setChecked(True)
        self.chk_skip = QCheckBox("Bỏ qua file đã tồn tại ở thư mục đích")
        self.chk_skip.setChecked(True)
        lay.addWidget(self.chk_date)
        lay.addWidget(self.chk_skip)

        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        self.lbl_st = QLabel("")
        self.lbl_st.setStyleSheet("color: #4ade80; font-weight: 700;")
        lay.addWidget(self.lbl_st)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(self.accept)
        self.btn_go = QPushButton("Bắt đầu nhập ảnh")
        self.btn_go.setObjectName("AccentBtn")
        self.btn_go.clicked.connect(self._start_import)
        foot.addWidget(btn_close)
        foot.addWidget(self.btn_go)
        lay.addLayout(foot)

    def _browse_src(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thẻ nhớ / thư mục nguồn")
        if d:
            self.txt_src.setText(d)

    def _browse_dst(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu ảnh trên máy", self.txt_dst.text().strip())
        if d:
            self.txt_dst.setText(d)

    def _start_import(self):
        src = self.txt_src.text().strip()
        dst = self.txt_dst.text().strip()
        if not src or not os.path.isdir(src) or not dst:
            QMessageBox.warning(self, "Thiếu đường dẫn", "Hãy chọn đầy đủ thư mục nguồn và đích.")
            return
        k = self.cmb_kind.currentData()
        self.pbar.setVisible(True)
        self.btn_go.setEnabled(False)
        self._worker = CardImportWorker(src, dst, self.chk_date.isChecked(), k == "raw", k == "jpg", self.chk_skip.isChecked())
        self._worker.progress.connect(lambda d, t, nm: (self.pbar.setMaximum(max(1, t)), self.pbar.setValue(d), self.pbar.setFormat(f"Nhập {d}/{t} — {nm}")))
        self._worker.finished_imp.connect(self._on_done)
        self._worker.start()

    def _on_done(self, ok_c: int, skip_c: int, dst: str):
        self.pbar.setVisible(False)
        self.btn_go.setEnabled(True)
        self.lbl_st.setText(f"✓ Đã nhập {ok_c} tệp (bỏ qua trùng: {skip_c}).")
        ans = QMessageBox.question(self, "Nhập ảnh xong", f"Đã nhập xong {ok_c} tệp vào:\n{dst}\n\nBạn có muốn mở thư mục này ngay không?")
        if ans == QMessageBox.StandardButton.Yes:
            self.main_win.load_folder(dst)
            self.accept()


# ---------------------------------------------------------------------------
# 5. Ultra-Sharp Full-Res JPG Export Dialog (Ctrl+Shift+S)
# ---------------------------------------------------------------------------

class ExportJpgDialog(QDialog):
    def __init__(self, main_win, default_scope: str = "tagged", parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._worker: Optional[SharpJpgExportWorker] = None
        self.setWindowTitle("Xuất JPG Siêu Nét từ RAW thật — CNT Pick")
        self.resize(610, 455)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        lay.addLayout(_dialog_header("export", "Xuất JPG Siêu Nét từ RAW thật (Full-Res & Chuẩn màu máy)", "#facc15"))

        items = main_win.items
        n_tag = sum(1 for x in items if x.tagged)
        n_s1 = sum(1 for x in items if x.rating >= 1)
        n_s3 = sum(1 for x in items if x.rating >= 3)
        n_sel = len(main_win.get_selected_indices())

        r_sc = QHBoxLayout()
        r_sc.addWidget(QLabel("Phạm vi xuất:"))
        self.cmb_scope = QComboBox()
        self.cmb_scope.addItem(f"Ảnh đã Tag [T] ({n_tag} ảnh)", "tagged")
        self.cmb_scope.addItem(f"Ảnh đang chọn trong lưới ({n_sel} ảnh)", "selected")
        self.cmb_scope.addItem(f"Ảnh có từ 1★ trở lên ({n_s1} ảnh)", "star1")
        self.cmb_scope.addItem(f"Ảnh có từ 3★ trở lên ({n_s3} ảnh)", "star3")
        self.cmb_scope.addItem(f"Toàn bộ thư mục ({len(items)} ảnh)", "all")
        if default_scope == "selected" and n_sel > 0:
            self.cmb_scope.setCurrentIndex(1)
        elif n_tag > 0:
            self.cmb_scope.setCurrentIndex(0)
        elif n_sel > 0:
            self.cmb_scope.setCurrentIndex(1)
        else:
            self.cmb_scope.setCurrentIndex(4)
        r_sc.addWidget(self.cmb_scope, 1)
        lay.addLayout(r_sc)

        r_dir = QHBoxLayout()
        r_dir.addWidget(QLabel("Thư mục lưu:"))
        self.txt_out = QLineEdit(os.path.join(main_win.current_folder or os.path.expanduser("~"), "_CNTPick_JPG_Net"))
        b_br = QPushButton("Chọn...")
        b_br.clicked.connect(self._browse)
        r_dir.addWidget(self.txt_out, 1)
        r_dir.addWidget(b_br)
        lay.addLayout(r_dir)

        r_res = QHBoxLayout()
        r_res.addWidget(QLabel("Độ phân giải:"))
        self.cmb_res = QComboBox()
        self.cmb_res.addItem("Full 100% cảm biến RAW gốc (Siêu nét ★)", 0)
        self.cmb_res.addItem("4K Siêu nét (Cạnh dài 4096 px)", 4096)
        self.cmb_res.addItem("Giao khách chọn ảnh / Mạng xã hội (2560 px)", 2560)
        self.cmb_res.addItem("Gửi xem nhanh gọn nhẹ (2048 px)", 2048)
        r_res.addWidget(self.cmb_res, 1)
        lay.addLayout(r_res)

        r_q = QHBoxLayout()
        r_q.addWidget(QLabel("Chất lượng JPG:"))
        self.cmb_q = QComboBox()
        self.cmb_q.addItem("Studio Siêu Nét (Q=96, 4:4:4 không mất màu) ★", (96, 0))
        self.cmb_q.addItem("Nét cao cân bằng dung lượng (Q=94, 4:2:2)", (94, 1))
        self.cmb_q.addItem("Tối đa Q=99 (4:4:4)", (99, 0))
        r_q.addWidget(self.cmb_q, 1)
        lay.addLayout(r_q)

        r_sh = QHBoxLayout()
        r_sh.addWidget(QLabel("Vi nét Luma (giữ màu da):"))
        self.sp_sharp = QSpinBox()
        self.sp_sharp.setRange(0, 75)
        self.sp_sharp.setValue(35)
        self.sp_sharp.setSuffix("%")
        r_sh.addWidget(self.sp_sharp)
        r_sh.addSpacing(12)
        r_sh.addWidget(QLabel("Luồng CPU:"))
        self.sp_thr = QSpinBox()
        self.sp_thr.setRange(1, 8)
        self.sp_thr.setValue(max(2, min(6, (os.cpu_count() or 4) // 2)))
        r_sh.addWidget(self.sp_thr)
        r_sh.addStretch()
        lay.addLayout(r_sh)

        r_cm = QHBoxLayout()
        r_cm.addWidget(QLabel("Chế độ màu RAW:"))
        self.cmb_exp_color = QComboBox()
        self.cmb_exp_color.addItem("Màu Preview 100% + Nét RAW Full-Res (Ghép nét v5.0 ★)", "camera_match")
        self.cmb_exp_color.addItem("Trích thẳng Preview JPEG trong RAW (100% màu máy, siêu nhanh)", "embedded")
        self.cmb_exp_color.addItem("RAW Phẳng cảm biến (chưa nâng sáng DRO)", "raw_flat")
        r_cm.addWidget(self.cmb_exp_color, 1)
        lay.addLayout(r_cm)

        self.chk_pair = QCheckBox("Nếu có sẵn JPG gốc đi cặp với RAW thì copy thẳng cho nhanh")
        self.chk_pair.setChecked(False)
        lay.addWidget(self.chk_pair)

        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        self.lbl_st = QLabel("")
        self.lbl_st.setStyleSheet("color: #4ade80; font-weight: 700;")
        lay.addWidget(self.lbl_st)

        foot = QHBoxLayout()
        btn_xmp = QPushButton("Chỉ ghi file .XMP (LR/C1)")
        btn_xmp.clicked.connect(self._write_xmp)
        foot.addWidget(btn_xmp)
        foot.addStretch()

        self.btn_cancel = QPushButton("Hủy xuất")
        self.btn_cancel.setObjectName("DangerBtn")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(lambda: self._worker.cancel() if self._worker else None)

        btn_close = QPushButton("Đóng")
        btn_close.clicked.connect(self.accept)

        self.btn_go = QPushButton("Xuất JPG Siêu Nét")
        self.btn_go.setObjectName("GoldBtn")
        self.btn_go.clicked.connect(self._go)

        foot.addWidget(self.btn_cancel)
        foot.addWidget(btn_close)
        foot.addWidget(self.btn_go)
        lay.addLayout(foot)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục xuất JPG", self.txt_out.text().strip())
        if d:
            self.txt_out.setText(d)

    def _resolve(self) -> List[reng.PhotoItem]:
        sc = self.cmb_scope.currentData()
        items = self.main_win.items
        if sc == "tagged":
            return [x for x in items if x.tagged]
        if sc == "selected":
            return [items[i] for i in self.main_win.get_selected_indices()]
        if sc == "star1":
            return [x for x in items if x.rating >= 1]
        if sc == "star3":
            return [x for x in items if x.rating >= 3]
        return list(items)

    def _write_xmp(self):
        targets = self._resolve()
        if not targets:
            QMessageBox.information(self, "Trống", "Không có ảnh nào trong nhóm đang chọn.")
            return
        cnt = sum(1 for it in targets if reng.write_xmp_metadata(it, always_for_jpg=True))
        self.lbl_st.setText(f"✓ Đã ghi {cnt} file .XMP chuẩn Lightroom / Capture One / Bridge!")

    def _go(self):
        targets = self._resolve()
        if not targets:
            QMessageBox.warning(self, "Trống", "Nhóm xuất hiện không có ảnh nào.")
            return
        out_dir = self.txt_out.text().strip()
        if not out_dir:
            return
        q, subs = self.cmb_q.currentData()
        self.pbar.setVisible(True)
        self.pbar.setMaximum(len(targets))
        self.pbar.setValue(0)
        self.btn_go.setEnabled(False)
        self.btn_cancel.setVisible(True)

        self._worker = SharpJpgExportWorker(
            items=targets,
            out_dir=out_dir,
            quality=q,
            subsampling=subs,
            max_long_edge=int(self.cmb_res.currentData()),
            sharpen_amount=self.sp_sharp.value() / 100.0,
            contrast_boost=0.08,
            use_paired_jpg=self.chk_pair.isChecked(),
            color_mode=str(self.cmb_exp_color.currentData() or "camera_match"),
            max_workers=self.sp_thr.value(),
        )
        self._worker.progress.connect(lambda d, t, nm, ok, msg: (self.pbar.setValue(d), self.pbar.setFormat(f"Xuất {d}/{t} — {nm} ({msg})")))
        self._worker.finished_all.connect(self._done)
        self._worker.start()

    def _done(self, res: dict):
        self.pbar.setVisible(False)
        self.btn_cancel.setVisible(False)
        self.btn_go.setEnabled(True)
        if res.get("cancelled"):
            self.lbl_st.setText(f"Đã hủy (đã xong {res.get('ok', 0)}/{res.get('total', 0)}).")
        else:
            self.lbl_st.setText(f"✓ Đã xuất xong {res.get('ok', 0)}/{res.get('total', 0)} ảnh JPG siêu nét trong {res.get('duration_sec', 0)}s!")
            open_in_explorer(self.txt_out.text().strip())


# ---------------------------------------------------------------------------
# 6. Batch Rename Dialog (Ctrl+Shift+R)
# ---------------------------------------------------------------------------

class BatchRenameDialog(QDialog):
    def __init__(self, main_win, items: List[reng.PhotoItem], parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.items = items
        self.setWindowTitle(f"Đổi tên hàng loạt ({len(items)} ảnh) — CNT Pick")
        self.resize(440, 220)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        lay.addWidget(QLabel(f"Đổi tên cho {len(items)} ảnh đang chọn (tự giữ đồng bộ cặp RAW + JPG + XMP):"))

        g = QGridLayout()
        g.addWidget(QLabel("Tiền tố:"), 0, 0)
        self.txt_pre = QLineEdit("CNT")
        self.txt_pre.textChanged.connect(self._upd)
        g.addWidget(self.txt_pre, 0, 1)

        g.addWidget(QLabel("Số bắt đầu:"), 1, 0)
        self.sp_st = QSpinBox()
        self.sp_st.setRange(1, 99999)
        self.sp_st.setValue(1)
        self.sp_st.valueChanged.connect(self._upd)
        g.addWidget(self.sp_st, 1, 1)

        g.addWidget(QLabel("Số chữ số:"), 2, 0)
        self.sp_dg = QSpinBox()
        self.sp_dg.setRange(2, 6)
        self.sp_dg.setValue(4)
        self.sp_dg.valueChanged.connect(self._upd)
        g.addWidget(self.sp_dg, 2, 1)
        lay.addLayout(g)

        self.lbl_pv = QLabel("")
        self.lbl_pv.setStyleSheet("color: #38bdf8; font-weight: 700;")
        lay.addWidget(self.lbl_pv)
        self._upd()

        foot = QHBoxLayout()
        foot.addStretch()
        b_c = QPushButton("Huỷ")
        b_c.clicked.connect(self.reject)
        b_ok = QPushButton("Đổi tên ngay")
        b_ok.setObjectName("AccentBtn")
        b_ok.clicked.connect(self._do_rename)
        foot.addWidget(b_c)
        foot.addWidget(b_ok)
        lay.addLayout(foot)

    def _upd(self):
        p = self.txt_pre.text().strip() or "CNT"
        s = self.sp_st.value()
        d = self.sp_dg.value()
        self.lbl_pv.setText(f"Xem trước: {p}_{s:0{d}d}, {p}_{s+1:0{d}d}...")

    def _do_rename(self):
        p = self.txt_pre.text().strip() or "CNT"
        cur = self.sp_st.value()
        d = self.sp_dg.value()
        plan = []
        for it in self.items:
            new_stem = f"{p}_{cur:0{d}d}"
            cur += 1
            folder = os.path.dirname(it.primary_path)
            for fp in (it.raw_path, it.jpg_path, os.path.splitext(it.primary_path)[0] + ".xmp"):
                if fp and os.path.isfile(fp):
                    ext = os.path.splitext(fp)[1]
                    plan.append((fp, os.path.join(folder, new_stem + ext), "Rename"))
        ok_c, fail_c = reng.execute_multicam_plan(plan)
        QMessageBox.information(self, "Hoàn tất", f"Đã đổi tên {ok_c} tệp (lỗi: {fail_c}).")
        self.main_win.reload_current_folder()
        self.accept()


# ---------------------------------------------------------------------------
# 7. Pro 5-Tab Settings Dialog (Vector Icons, Zero Emojis)
# ---------------------------------------------------------------------------

class SettingsDialog(QDialog):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.cfg = dict(main_win.settings)
        self.setWindowTitle(f"Cài đặt — CNT Pick v{reng.APP_VERSION_STR}")
        self.resize(780, 520)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setSpacing(0)

        nav = QFrame()
        nav.setObjectName("SettingsNav")
        nav.setFixedWidth(218)
        nl = QVBoxLayout(nav)
        nl.setContentsMargins(12, 16, 12, 16)
        nl.setSpacing(4)

        lbl_t = QLabel("Cài đặt")
        lbl_t.setStyleSheet("font-size: 16px; font-weight: 800; padding: 0 8px 10px 8px; background: transparent;")
        nl.addWidget(lbl_t)

        self.nav_grp = QButtonGroup(self)
        tabs = [
            ("palette",  "Giao diện",             "#38bdf8", 0),
            ("sliders",  "Chọn ảnh && RAW nét",    "#facc15", 1),
            ("edit_app", "Ứng dụng chỉnh sửa",    "#a78bfa", 2),
            ("ai_chip",  "Hệ thống, AI && Xem ảnh","#4ade80", 3),
            ("info",     "Giới thiệu && bản quyền", "#94a3b8", 4),
        ]
        for ic_nm, label, ic_col, idx in tabs:
            b = QPushButton("  " + label)
            b.setIcon(make_icon(ic_nm, ic_col, 15))
            b.setIconSize(QSize(15, 15))
            b.setProperty("navTab", True)
            b.setCheckable(True)
            if idx == 0:
                b.setChecked(True)
            self.nav_grp.addButton(b, idx)
            b.clicked.connect(lambda checked=False, i=idx: self.stack.setCurrentIndex(i))
            nl.addWidget(b)
        nl.addStretch()
        body.addWidget(nav)

        right_wrap = QWidget()
        rw = QVBoxLayout(right_wrap)
        rw.setContentsMargins(24, 18, 24, 16)
        rw.setSpacing(10)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_appearance_tab())
        self.stack.addWidget(self._build_culling_raw_tab())
        self.stack.addWidget(self._build_editors_tab())
        self.stack.addWidget(self._build_ai_cache_tab())
        self.stack.addWidget(self._build_about_tab())
        rw.addWidget(self.stack, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        btn_close = QPushButton("Lưu && Đóng")
        btn_close.setObjectName("AccentBtn")
        btn_close.clicked.connect(self._save_and_close)
        foot.addWidget(btn_close)
        rw.addLayout(foot)

        body.addWidget(right_wrap, 1)
        root.addLayout(body, 1)

    def _build_appearance_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        t = QLabel("Giao diện")
        t.setStyleSheet("font-size: 16px; font-weight: 800;")
        lay.addWidget(t)

        lay.addWidget(QLabel("Giao diện màu"))
        grid = QGridLayout()
        grid.setSpacing(8)
        self.theme_grp = QButtonGroup(self)
        themes = [
            ("dark",     "Tối (mặc định)",   "#14161b", "#232732", "#f59e0b", 0, 0),
            ("obsidian", "Đen tuyền",         "#050608", "#16181e", "#f59e0b", 0, 1),
            ("gold",     "Studio Vàng Gold",  "#18140c", "#2d2514", "#facc15", 0, 2),
            ("midnight", "Xanh đêm",          "#0c1422", "#1a2842", "#38bdf8", 1, 0),
            ("neutral",  "Xám trung tính",    "#262626", "#3a3a3a", "#f59e0b", 1, 1),
            ("light",    "Sáng",              "#f1f5f9", "#ffffff", "#2563eb", 1, 2),
        ]
        cur_th = self.cfg.get("theme", "obsidian")
        for key, name, c1, c2, c3, r, c in themes:
            b = QPushButton(f"  {name}")
            b.setCheckable(True)
            b.setFixedHeight(52)
            b.setStyleSheet(
                f"QPushButton {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {c1}, stop:0.65 {c2}, stop:1 {c3}); "
                f"color: {'#0f172a' if key == 'light' else '#f8fafc'}; text-align: left; padding-left: 10px; font-weight: 700; }}"
            )
            if cur_th == key:
                b.setChecked(True)
            self.theme_grp.addButton(b)
            b.clicked.connect(lambda checked=False, k=key: self._set_theme(k))
            grid.addWidget(b, r, c)
        lay.addLayout(grid)

        r_ac = QHBoxLayout()
        r_ac.addWidget(QLabel("Màu nhấn:"))
        accents = ["#f59e0b", "#facc15", "#ef4444", "#22c55e", "#3b82f6", "#a855f7", "#ec4899", "#14b8a6"]
        self.acc_grp = QButtonGroup(self)
        cur_ac = self.cfg.get("accent", "#3b82f6")
        for hex_c in accents:
            bs = QPushButton()
            bs.setCheckable(True)
            bs.setFixedSize(26, 26)
            bs.setStyleSheet(
                f"QPushButton {{ background-color: {hex_c}; border-radius: 13px; border: 2px solid transparent; }} "
                f"QPushButton:checked {{ border: 2.5px solid #ffffff; }}"
            )
            if cur_ac.lower() == hex_c.lower():
                bs.setChecked(True)
            self.acc_grp.addButton(bs)
            bs.clicked.connect(lambda checked=False, h=hex_c: self._set_accent(h))
            r_ac.addWidget(bs)
        r_ac.addStretch()
        lay.addLayout(r_ac)

        r_st = QHBoxLayout()
        r_st.addWidget(QLabel("Tên Studio hiển thị góc phải:"))
        self.txt_studio = QLineEdit(str(self.cfg.get("studio_name", "CHU TOÀN")))
        self.txt_studio.setFixedWidth(220)
        r_st.addWidget(self.txt_studio)
        r_st.addStretch()
        lay.addLayout(r_st)
        lay.addStretch()
        return w

    def _build_culling_raw_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        t = QLabel("Chọn ảnh, Metadata & Chất lượng RAW")
        t.setStyleSheet("font-size: 16px; font-weight: 800;")
        lay.addWidget(t)

        c_raw = QFrame()
        c_raw.setObjectName("PanelCard")
        rl = QVBoxLayout(c_raw)
        rl.setContentsMargins(12, 10, 12, 10)
        rl.setSpacing(6)
        lr = QLabel("CHẤT LƯỢNG GIẢI MÃ RAW TRONG LOUPE")
        lr.setObjectName("SectionTitle")
        rl.addWidget(lr)

        self.cmb_raw_q = QComboBox()
        self.cmb_raw_q.addItem("Thông minh: RAW Nét (~10MP) + tự giải mã Full 1:1 khi zoom ★", "smart")
        self.cmb_raw_q.addItem("Luôn giải mã Full 100% cảm biến RAW (42MP/24MP)", "always_full")
        self.cmb_raw_q.addItem("Chỉ đọc Preview nhúng siêu tốc (kém nét hơn)", "embedded_only")
        idx = self.cmb_raw_q.findData(self.cfg.get("raw_quality_mode", "smart"))
        if idx >= 0:
            self.cmb_raw_q.setCurrentIndex(idx)
        rl.addWidget(self.cmb_raw_q)

        rl.addWidget(QLabel("Màu hiển thị & xuất RAW (phím M đổi nhanh trong Loupe):"))
        self.cmb_raw_col = QComboBox()
        self.cmb_raw_col.addItem("Màu Preview 100% + Nét RAW (Ghép nét v5.0 ★)", "camera_match")
        self.cmb_raw_col.addItem("Preview máy gốc (Màu y hệt hình nhỏ, tải tức thì)", "embedded")
        self.cmb_raw_col.addItem("RAW Phẳng gốc cảm biến (giữ nguyên highlight tối)", "raw_flat")
        ic = self.cmb_raw_col.findData(self.cfg.get("raw_color_mode", "camera_match"))
        if ic >= 0:
            self.cmb_raw_col.setCurrentIndex(ic)
        rl.addWidget(self.cmb_raw_col)

        rs = QHBoxLayout()
        rs.addWidget(QLabel("Độ vi nét Luma (giữ nguyên màu da):"))
        self.sp_raw_sh = QSpinBox()
        self.sp_raw_sh.setRange(0, 75)
        self.sp_raw_sh.setValue(int(self.cfg.get("raw_sharpen_pct", 34)))
        self.sp_raw_sh.setSuffix("%")
        rs.addWidget(self.sp_raw_sh)
        rs.addStretch()
        rl.addLayout(rs)

        self.chk_contrast = QCheckBox("Tăng nhẹ tương phản khi xem RAW Phẳng")
        self.chk_contrast.setChecked(bool(self.cfg.get("raw_contrast_polish", True)))
        self.chk_pref_jpg = QCheckBox("Ưu tiên đọc file JPG cặp (nếu chụp RAW+JPG) khi duyệt")
        self.chk_pref_jpg.setChecked(bool(self.cfg.get("prefer_paired_jpg", True)))
        rl.addWidget(self.chk_contrast)
        rl.addWidget(self.chk_pref_jpg)
        lay.addWidget(c_raw)

        self.chk_loupe_fs = QCheckBox("Xem ảnh lớn toàn màn hình trên Windows (ẩn thanh tiêu đề, tránh bấm nhầm nút X)")
        self.chk_loupe_fs.setChecked(bool(self.cfg.get("loupe_fullscreen", True)))
        lay.addWidget(self.chk_loupe_fs)

        self.chk_auto_adv = QCheckBox("Tự chuyển sang ảnh kế tiếp sau khi chấm sao / tag")
        self.chk_auto_adv.setChecked(bool(self.cfg.get("auto_advance", False)))
        lay.addWidget(self.chk_auto_adv)

        lay.addWidget(QLabel("Con lăn chuột khi xem ảnh lớn (Loupe):"))
        self.cmb_wheel = QComboBox()
        self.cmb_wheel.addItem("Phóng to / thu nhỏ quanh con trỏ (khuyên dùng)", "zoom")
        self.cmb_wheel.addItem("Chuyển ảnh trước / sau", "navigate")
        iw = self.cmb_wheel.findData(self.cfg.get("wheel_mode", "zoom"))
        if iw >= 0:
            self.cmb_wheel.setCurrentIndex(iw)
        lay.addWidget(self.cmb_wheel)

        self.chk_xmp = QCheckBox("Luôn ghi metadata ra file .xmp riêng (tương thích Lightroom, Bridge, Capture One)")
        self.chk_xmp.setChecked(bool(self.cfg.get("always_write_xmp", True)))
        lay.addWidget(self.chk_xmp)
        lay.addStretch()
        return w

    def _build_editors_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        t = QLabel("Ứng dụng chỉnh sửa")
        t.setStyleSheet("font-size: 16px; font-weight: 800;")
        lay.addWidget(t)

        lay.addWidget(QLabel("Ứng dụng chỉnh sửa ảnh (Ctrl+E — Lightroom / Capture One):"))
        r1 = QHBoxLayout()
        self.txt_ed = QLineEdit(str(self.cfg.get("editor_path", "")))
        self.txt_ed.setPlaceholderText("Chọn Lightroom.exe hoặc CaptureOne.exe...")
        b1 = QPushButton("Chọn...")
        b1.clicked.connect(lambda: self._pick_exe(self.txt_ed))
        b1x = QPushButton("✕")
        b1x.setFixedWidth(30)
        b1x.clicked.connect(lambda: self.txt_ed.clear())
        r1.addWidget(self.txt_ed, 1)
        r1.addWidget(b1)
        r1.addWidget(b1x)
        lay.addLayout(r1)

        lay.addWidget(QLabel('Photoshop cho "Mở bằng Camera Raw" (Ctrl+R):'))
        r2 = QHBoxLayout()
        self.txt_ps = QLineEdit(str(self.cfg.get("photoshop_path", "")))
        self.txt_ps.setPlaceholderText("Chọn Photoshop.exe...")
        b2 = QPushButton("Chọn...")
        b2.clicked.connect(lambda: self._pick_exe(self.txt_ps))
        b2x = QPushButton("✕")
        b2x.setFixedWidth(30)
        b2x.clicked.connect(lambda: self.txt_ps.clear())
        r2.addWidget(self.txt_ps, 1)
        r2.addWidget(b2)
        r2.addWidget(b2x)
        lay.addLayout(r2)

        n = QLabel("Ảnh RAW + JPEG đã gộp sẽ ưu tiên mở file RAW gốc.")
        n.setStyleSheet("color: #64748b; font-size: 11px;")
        lay.addWidget(n)
        lay.addStretch()
        return w

    def _build_ai_cache_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        t = QLabel("Hệ thống, AI Local & Trình xem ảnh mặc định")
        t.setStyleSheet("font-size: 16px; font-weight: 800;")
        lay.addWidget(t)

        rdy, tot = aic.count_ready_models()
        c_ai = QFrame()
        c_ai.setObjectName("PanelCard")
        al = QHBoxLayout(c_ai)
        al.setContentsMargins(14, 12, 14, 12)
        lbl_ai = QLabel(
            f"Gói AI Local Offline: {rdy}/{tot} Model sẵn sàng\n"
            f"(YuNet Face + MediaPipe FaceMesh 478 + EyeGuard CNN 98.6% + MobileNetV3)"
        )
        lbl_ai.setStyleSheet("font-size: 11.5px; border: none; background: transparent;")
        b_ai_m = QPushButton(" Quản lý / Tải AI")
        b_ai_m.setIcon(make_icon("download", "#ffffff", 14))
        b_ai_m.setObjectName("AccentBtn")
        b_ai_m.clicked.connect(lambda: AIModelsDialog(self.main_win, self).exec())
        al.addWidget(lbl_ai, 1)
        al.addWidget(b_ai_m)
        lay.addWidget(c_ai)

        c_upd = QFrame()
        c_upd.setObjectName("PanelCard")
        ul = QVBoxLayout(c_upd)
        ul.setContentsMargins(14, 11, 14, 11)
        ul.setSpacing(7)

        r_uh = QHBoxLayout()
        lbl_uh = QLabel(f"Cập nhật phần mềm 1 chạm (Hiện tại: v{reng.APP_VERSION_STR})")
        lbl_uh.setStyleSheet("font-weight: 700; font-size: 12px; border: none; background: transparent;")
        b_chk_upd = QPushButton(" Kiểm tra cập nhật")
        b_chk_upd.setIcon(make_icon("update", "#38bdf8", 14))
        b_chk_upd.clicked.connect(self._open_update_from_settings)
        r_uh.addWidget(lbl_uh, 1)
        r_uh.addWidget(b_chk_upd)
        ul.addLayout(r_uh)

        self.chk_auto_upd = QCheckBox("Tự kiểm tra và thông báo khi có bản cập nhật mới")
        self.chk_auto_upd.setChecked(bool(self.cfg.get("auto_check_update", True)))
        ul.addWidget(self.chk_auto_upd)

        r_uurl = QHBoxLayout()
        l_uurl = QLabel("Nguồn cập nhật:")
        l_uurl.setStyleSheet("color: #94a3b8; font-size: 11px; border: none; background: transparent;")
        self.txt_update_url = QLineEdit(str(self.cfg.get("update_url") or reng.DEFAULT_UPDATE_URL))
        self.txt_update_url.setPlaceholderText("https://api.github.com/repos/chutoanfoto/CNT-Pick/releases/latest")
        r_uurl.addWidget(l_uurl)
        r_uurl.addWidget(self.txt_update_url, 1)
        ul.addLayout(r_uurl)
        lay.addWidget(c_upd)

        import quick_develop as qdev
        c_win = QFrame()
        c_win.setObjectName("PanelCard")
        wl = QVBoxLayout(c_win)
        wl.setContentsMargins(14, 11, 14, 11)
        wl.setSpacing(7)

        r_wh = QHBoxLayout()
        is_reg = qdev.is_registered_windows_viewer()
        self.lbl_win_viewer = QLabel(
            "✓ Đã đăng ký trình xem ảnh Windows (JPG / PNG / RAW + menu chuột phải)"
            if is_reg else
            "Trình xem ảnh mặc định Windows (Thay Windows Photos / FastStone)"
        )
        self.lbl_win_viewer.setStyleSheet(
            f"font-weight: 700; font-size: 11.5px; color: {'#4ade80' if is_reg else '#e2e8f0'}; border: none; background: transparent;"
        )
        r_wh.addWidget(self.lbl_win_viewer, 1)
        wl.addLayout(r_wh)

        self.chk_viewer_mode = QCheckBox("Mở ảnh lẻ từ Windows bằng chế độ Viewer nhẹ (nhanh, gọn, ẩn cây thư mục)")
        self.chk_viewer_mode.setChecked(bool(self.cfg.get("open_files_in_viewer_mode", True)))
        wl.addWidget(self.chk_viewer_mode)

        self.chk_quicklook_space = QCheckBox("Nhấn Space ngoài Windows Explorer / Desktop để xem nhanh ảnh (Quick Look kiểu macOS)")
        self.chk_quicklook_space.setChecked(bool(self.cfg.get("quicklook_space_explorer", True)))
        wl.addWidget(self.chk_quicklook_space)

        self.chk_min_tray = QCheckBox("Thu nhỏ xuống khay hệ thống khi bấm X / Esc / Space (lần mở kế tiếp < 0.05s)")
        self.chk_min_tray.setChecked(bool(self.cfg.get("minimize_to_tray", False)))
        wl.addWidget(self.chk_min_tray)

        self.chk_autostart_tray = QCheckBox("Tự khởi động ẩn dưới khay hệ thống cùng Windows (mở ảnh đầu tiên trong ngày tức thì)")
        self.chk_autostart_tray.setChecked(bool(self.cfg.get("autostart_tray", False) or qdev.is_windows_autostart_enabled()))
        wl.addWidget(self.chk_autostart_tray)

        r_wb = QHBoxLayout()
        b_reg_win = QPushButton(" Đặt làm trình xem ảnh mặc định")
        b_reg_win.setIcon(make_icon("monitor", "#ffffff", 14))
        b_reg_win.setObjectName("AccentBtn")
        b_reg_win.clicked.connect(self._register_win_viewer)

        b_open_def = QPushButton("Mở Default Apps")
        b_open_def.clicked.connect(qdev.open_windows_default_apps_settings)

        b_unreg = QPushButton("Gỡ đăng ký")
        b_unreg.clicked.connect(self._unregister_win_viewer)

        r_wb.addWidget(b_reg_win)
        r_wb.addWidget(b_open_def)
        r_wb.addWidget(b_unreg)
        r_wb.addStretch()
        wl.addLayout(r_wb)
        lay.addWidget(c_win)

        r_clr = QHBoxLayout()
        b_clr = QPushButton("Xoá cache thumbnail && RAM RAW")
        b_clr.clicked.connect(self._clear_cache)
        lbl_v = QLabel(f"Phiên bản {reng.APP_VERSION_STR} · LibRaw: {'✓ Sẵn sàng' if reng.HAS_RAWPY else '⚠ Chưa cài rawpy'}")
        lbl_v.setStyleSheet("color: #94a3b8; font-size: 11px;")
        r_clr.addWidget(b_clr)
        r_clr.addWidget(lbl_v)
        r_clr.addStretch()
        lay.addLayout(r_clr)
        lay.addStretch()
        return w

    def _build_about_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        t = QLabel("Giới thiệu && bản quyền")
        t.setStyleSheet("font-size: 16px; font-weight: 800;")
        lay.addWidget(t)

        card = QFrame()
        card.setObjectName("PanelCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(6)
        l1 = QLabel(f"CNT Pick v{reng.APP_VERSION_STR} — Chu Toàn Foto Studio")
        l1.setStyleSheet("font-size: 15px; font-weight: 800; color: #facc15; background: transparent; border: none;")
        l2 = QLabel(
            "• Trạng thái:  ✓ Bản Studio Vĩnh viễn (100% Offline, không cần đăng nhập Google)\n"
            "• Bộ 4 Model AI Local Offline (~8.9 MB):\n"
            "   – OpenCV YuNet: Nhận diện mặt nghiêng & nhóm đông kỷ yếu\n"
            "   – Google MediaPipe Face Mesh V2 (478 điểm) + EyeGuard CNN (98.6%): Bắt nhắm mắt cực chuẩn\n"
            "   – MobileNetV3-Small (1024-D Cosine): Gom cụm ảnh trùng thông minh gấp 5 lần dHash\n"
            "• Giải mã RAW thật 3 tầng + Khớp màu máy ảnh 16-bit + Xuất JPG Siêu Nét Full-Res"
        )
        l2.setWordWrap(True)
        l2.setStyleSheet("color: #cbd5e1; font-size: 12px; line-height: 1.5; background: transparent; border: none;")
        cl.addWidget(l1)
        cl.addWidget(l2)
        lay.addWidget(card)
        lay.addStretch()
        return w

    def _pick_exe(self, line_edit: QLineEdit):
        p, _ = QFileDialog.getOpenFileName(self, "Chọn file thực thi (.exe)", "", "Ứng dụng (*.exe);;Tất cả (*.*)")
        if p:
            line_edit.setText(p)

    def _set_theme(self, key: str):
        self.cfg["theme"] = key
        self.main_win.apply_theme(key, self.cfg.get("accent", "#3b82f6"))

    def _set_accent(self, hex_c: str):
        self.cfg["accent"] = hex_c
        self.main_win.apply_theme(self.cfg.get("theme", "obsidian"), hex_c)

    def _register_win_viewer(self):
        import quick_develop as qdev
        ok, msg = qdev.register_windows_image_viewer()
        if ok:
            self.chk_min_tray.setChecked(True)
            self.chk_autostart_tray.setChecked(True)
            self.cfg["minimize_to_tray"] = True
            self.cfg["autostart_tray"] = True
            qdev.set_windows_autostart(True)
            self.lbl_win_viewer.setText("✓ Đã đăng ký trình xem ảnh Windows (JPG / PNG / RAW + menu chuột phải)")
            self.lbl_win_viewer.setStyleSheet("font-weight: 700; font-size: 11.5px; color: #4ade80; border: none; background: transparent;")
            QMessageBox.information(self, "Đăng ký trình xem ảnh thành công", msg)
            qdev.open_windows_default_apps_settings()
        else:
            QMessageBox.warning(self, "Không thể đăng ký", msg)

    def _unregister_win_viewer(self):
        import quick_develop as qdev
        ok, msg = qdev.unregister_windows_image_viewer()
        if ok:
            self.lbl_win_viewer.setText("Trình xem ảnh mặc định Windows (Thay Windows Photos / FastStone)")
            self.lbl_win_viewer.setStyleSheet("font-weight: 700; font-size: 11.5px; color: #e2e8f0; border: none; background: transparent;")
            QMessageBox.information(self, "Đã gỡ đăng ký", msg)
        else:
            QMessageBox.warning(self, "Lỗi", msg)

    def _open_update_from_settings(self):
        self.cfg["update_url"] = self.txt_update_url.text().strip() or reng.DEFAULT_UPDATE_URL
        self.cfg["auto_check_update"] = self.chk_auto_upd.isChecked()
        self.main_win.settings["update_url"] = self.cfg["update_url"]
        self.main_win.cfg_mgr.save(self.main_win.settings)
        UpdateDialog(self.main_win, initial_info=None, parent=self).exec()

    def _clear_cache(self):
        self.main_win.clear_all_caches()
        QMessageBox.information(self, "Đã xóa cache", "Đã giải phóng toàn bộ cache thumbnail & bộ nhớ đệm RAW.")

    def _save_and_close(self):
        self.cfg["studio_name"] = self.txt_studio.text().strip() or "CHU TOÀN"
        self.cfg["raw_quality_mode"] = str(self.cmb_raw_q.currentData() or "smart")
        self.cfg["raw_color_mode"] = str(self.cmb_raw_col.currentData() or "camera_match")
        self.cfg["raw_sharpen_pct"] = self.sp_raw_sh.value()
        self.cfg["raw_contrast_polish"] = self.chk_contrast.isChecked()
        self.cfg["prefer_paired_jpg"] = self.chk_pref_jpg.isChecked()
        self.cfg["loupe_fullscreen"] = self.chk_loupe_fs.isChecked()
        self.cfg["auto_advance"] = self.chk_auto_adv.isChecked()
        self.cfg["wheel_mode"] = str(self.cmb_wheel.currentData() or "zoom")
        self.cfg["always_write_xmp"] = self.chk_xmp.isChecked()
        self.cfg["editor_path"] = self.txt_ed.text().strip()
        self.cfg["photoshop_path"] = self.txt_ps.text().strip()
        self.cfg["auto_check_update"] = self.chk_auto_upd.isChecked()
        self.cfg["update_url"] = self.txt_update_url.text().strip() or reng.DEFAULT_UPDATE_URL
        import quick_develop as qdev
        self.cfg["open_files_in_viewer_mode"] = self.chk_viewer_mode.isChecked()
        self.cfg["quicklook_space_explorer"] = self.chk_quicklook_space.isChecked()
        self.cfg["minimize_to_tray"] = self.chk_min_tray.isChecked()
        want_auto = self.chk_autostart_tray.isChecked()
        self.cfg["autostart_tray"] = want_auto
        if want_auto:
            self.cfg["minimize_to_tray"] = True
        qdev.set_windows_autostart(want_auto)

        self.main_win.apply_updated_settings(self.cfg)
        self.accept()


# ---------------------------------------------------------------------------
# 8. Keyboard Shortcuts Cheat-Sheet Dialog (?) — 3-Column Grouped Horizontal Layout
# ---------------------------------------------------------------------------

class ShortcutsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Phím tắt — CNT Pick v{reng.APP_VERSION_STR}")
        self.resize(1020, 560)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 15, 18, 14)
        lay.setSpacing(10)

        lay.addLayout(_dialog_header("help", "Bảng phím tắt nhanh theo nhóm (3 cột — Chuẩn Studio / Lightroom)", "#60a5fa"))

        columns = [
            [
                ("TAB & ĐIỀU HƯỚNG", "#38bdf8", [
                    ("Ctrl + N",        "Mở tab thư mục mới"),
                    ("Ctrl + W",        "Đóng tab hiện tại"),
                    ("Ctrl + Tab",      "Chuyển sang tab kế tiếp"),
                    ("Chuột giữa / Ctrl+Click", "Mở thư mục bên trái ở tab mới"),
                    ("Ctrl + L",        "Nhảy tới thanh địa chỉ"),
                    ("Ctrl + Enter",    "Mở đường dẫn địa chỉ ở tab mới"),
                    ("Alt + ← / → / ↑", "Quay lại / Tới / Lên thư mục cha"),
                    ("←  →  ↑  ↓",      "Di chuyển ảnh (Shift chọn nhiều)"),
                ]),
                ("XEM ẢNH & QUICK LOOK", "#facc15", [
                    ("Space / Enter",   "Mở ảnh lớn (Loupe) / Quay lại"),
                    ("Esc / F11",       "Đóng ảnh lớn / Đổi toàn màn hình"),
                    ("Z / Chuột giữa",  "Soi 1:1 (tự bật HQ RAW) ↔ Vừa khung"),
                    ("H  /  M  /  K",   "Bật HQ RAW / Đổi màu / Báo nét"),
                    ("C",               "So sánh đồng bộ 2–4 ảnh"),
                    ("Ctrl + C",        "Copy ảnh dán Zalo / Messenger"),
                    ("Space (Explorer)","Quick Look ảnh JPG/RAW ngoài Windows"),
                ]),
            ],
            [
                ("CHẤM CHỌN & LỌC ẢNH", "#4ade80", [
                    ("T",               "Tag / bỏ tag ảnh"),
                    ("1 .. 5 , 0",      "Chấm 1–5 sao, xóa sao"),
                    ("6  7  8  9  P",   "Nhãn Đỏ / Vàng / Lá / Dương / Tím"),
                    ("Lọc sao & màu",   "Chọn nhiều mức cùng lúc (như Bridge)"),
                    ("I",               "Bật / tắt ngăn EXIF bên phải"),
                    ("Nháy đúp mép bên","Đưa độ rộng thanh bên về mặc định"),
                    ("Ctrl + A / D",    "Chọn tất cả / Bỏ chọn"),
                    ("Ctrl + Shift + T","Chọn tất cả ảnh đã tag"),
                    ("Delete",          "Chuyển ảnh chọn vào Thùng rác"),
                ]),
                ("CHỈNH NHANH & CROP (LR)", "#fb923c", [
                    ("D",               "Mở / đóng bảng Chỉnh sáng nhanh"),
                    ("R",               "Bật / tắt Crop & Xoay thẳng ảnh"),
                    ("X (khi Crop)",    "Xoay khung Crop Ngang ↔ Đứng"),
                    ("\\",              "So sánh ảnh gốc trước khi chỉnh"),
                    ("Ctrl + Shift + C","Copy thông số chỉnh sáng"),
                    ("Ctrl + Shift + V","Dán thông số sang ảnh khác"),
                ]),
            ],
            [
                ("LỌC ẢNH AI STUDIO", "#a78bfa", [
                    ("Ctrl + J",        "Mở không gian Lọc Ảnh AI Studio"),
                    ("G  /  X",         "Đánh dấu ✓ Giữ (G) hoặc ✕ Loại (X)"),
                    ("F",               "Bật / tắt khung Mặt·Mắt·Miệng"),
                    ("Lăn chuột",       "Zoom mượt quanh con trỏ"),
                ]),
                ("NHẬP, XUẤT & CÔNG CỤ", "#f472b6", [
                    ("Ctrl + O",        "Mở thư mục ảnh"),
                    ("Ctrl + G",        "Nhập ảnh từ thẻ nhớ"),
                    ("Ctrl + E",        "Mở bằng Lightroom / Capture One"),
                    ("Ctrl + R",        "Mở bằng Photoshop Camera Raw"),
                    ("Ctrl + Shift + S","Xuất JPG Siêu Nét Full-Res"),
                    ("Ctrl + Shift + L","Lọc ảnh theo số khách chọn (Zalo)"),
                    ("Ctrl + Shift + O","Sắp xếp & đổi tên nhiều máy"),
                    ("Ctrl + Shift + Y/M/R", "Copy / Di chuyển / Đổi tên loạt"),
                    ("Ctrl + Q",        "Thoát hoàn toàn (khi chạy khay)"),
                ]),
            ],
        ]

        cols_lay = QHBoxLayout()
        cols_lay.setSpacing(10)

        for col_groups in columns:
            col_v = QVBoxLayout()
            col_v.setSpacing(10)
            for grp_title, accent_col, items_list in col_groups:
                card = QFrame()
                card.setObjectName("PanelCard")
                cl = QVBoxLayout(card)
                cl.setContentsMargins(11, 9, 11, 9)
                cl.setSpacing(5)

                lh = QLabel(grp_title)
                lh.setStyleSheet(
                    f"color: {accent_col}; font-size: 10.5px; font-weight: 800; "
                    "letter-spacing: 0.7px; border: none; background: transparent; padding-bottom: 2px;"
                )
                cl.addWidget(lh)

                grid = QGridLayout()
                grid.setContentsMargins(0, 0, 0, 0)
                grid.setHorizontalSpacing(8)
                grid.setVerticalSpacing(4)
                for r_i, (k_str, d_str) in enumerate(items_list):
                    lk = QLabel(k_str)
                    lk.setFont(QFont("Cascadia Mono, Consolas, Courier New", 8, QFont.Weight.Bold))
                    lk.setStyleSheet(
                        "background-color: rgba(148,163,184,0.12); color: #facc15; "
                        "border: 1px solid rgba(148,163,184,0.22); border-radius: 4px; "
                        "padding: 2px 6px;"
                    )
                    lk.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    ld = QLabel(d_str)
                    ld.setWordWrap(True)
                    ld.setStyleSheet("color: #cbd5e1; font-size: 11px; border: none; background: transparent;")
                    grid.addWidget(lk, r_i, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    grid.addWidget(ld, r_i, 1, Qt.AlignmentFlag.AlignVCenter)
                grid.setColumnStretch(1, 1)
                cl.addLayout(grid)
                col_v.addWidget(card)
            col_v.addStretch()
            cols_lay.addLayout(col_v, 1)

        lay.addLayout(cols_lay, 1)

        foot = QHBoxLayout()
        hint_l = QLabel("Mẹo: Mọi phím tắt tự động tạm dừng khi bạn đang gõ trong ô Tìm kiếm hoặc Thanh địa chỉ.")
        hint_l.setStyleSheet("color: #64748b; font-size: 11px;")
        foot.addWidget(hint_l)
        foot.addStretch()
        b = QPushButton("Đóng")
        b.setObjectName("AccentBtn")
        b.clicked.connect(self.accept)
        foot.addWidget(b)
        lay.addLayout(foot)


# ---------------------------------------------------------------------------
# 8B. In-App Bug Report & Screenshot Capture Dialog (Up to 3 Images, Ctrl+V & Drag-Drop)
# ---------------------------------------------------------------------------

class BugReportDialog(QDialog):
    MAX_ATTACHMENTS = 3

    def __init__(self, main_win, initial_shot: Optional[QPixmap] = None, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._attachments: List[Tuple[str, QImage]] = []
        self.setWindowTitle(f"Báo lỗi & Chụp màn hình — CNT Pick v{reng.APP_VERSION_STR}")
        self.resize(620, 520)
        self.setAcceptDrops(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        lay.addLayout(_dialog_header("bug", "Báo lỗi & Góp ý ngay trong app (Chu Toàn Foto)", "#f87171"))

        sub = QLabel(
            "Mô tả ngắn lỗi bạn gặp, chụp nhanh màn hình app bằng 1 nút hoặc đính kèm tối đa 3 ảnh "
            "(hỗ trợ dán Ctrl+V trực tiếp hoặc kéo thả ảnh vào cửa sổ này)."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94a3b8; font-size: 11.5px;")
        lay.addWidget(sub)

        self.txt_desc = QTextEdit()
        self.txt_desc.setPlaceholderText(
            "Ví dụ:\n- Thao tác bạn vừa làm là gì?\n- Lỗi xảy ra ở ảnh RAW hay JPG? Có thông báo gì hiện lên không?"
        )
        self.txt_desc.setMinimumHeight(110)
        lay.addWidget(self.txt_desc, 1)

        att_bar = QHBoxLayout()
        att_bar.setSpacing(7)
        self.lbl_att_cnt = QLabel("Ảnh đính kèm (0/3):")
        self.lbl_att_cnt.setStyleSheet("font-weight: 700; font-size: 11.5px;")

        b_cap = QPushButton(" Chụp màn hình app")
        b_cap.setIcon(make_icon("camera", "#38bdf8", 14))
        b_cap.clicked.connect(self._capture_app_window)

        b_paste = QPushButton(" Dán ảnh (Ctrl+V)")
        b_paste.setIcon(make_icon("paste", "#facc15", 14))
        b_paste.clicked.connect(self._paste_from_clipboard)

        b_add = QPushButton(" Chọn file ảnh...")
        b_add.setIcon(make_icon("folder", "#cbd5e1", 14))
        b_add.clicked.connect(self._browse_images)

        att_bar.addWidget(self.lbl_att_cnt)
        att_bar.addStretch()
        att_bar.addWidget(b_cap)
        att_bar.addWidget(b_paste)
        att_bar.addWidget(b_add)
        lay.addLayout(att_bar)

        self.att_frame = QFrame()
        self.att_frame.setObjectName("PanelCard")
        self.att_frame.setFixedHeight(104)
        self.att_lay = QHBoxLayout(self.att_frame)
        self.att_lay.setContentsMargins(10, 8, 10, 8)
        self.att_lay.setSpacing(10)
        lay.addWidget(self.att_frame)

        self.lbl_diag = QLabel(self._build_diag_summary(compact=True))
        self.lbl_diag.setWordWrap(True)
        self.lbl_diag.setFont(QFont("Cascadia Mono, Consolas, Courier New", 8))
        self.lbl_diag.setStyleSheet("color: #64748b; padding: 2px 4px;")
        lay.addWidget(self.lbl_diag)

        foot = QHBoxLayout()
        b_copy = QPushButton(" Copy nội dung báo lỗi")
        b_copy.setIcon(make_icon("copy", "#cbd5e1", 14))
        b_copy.clicked.connect(self._copy_report_text)

        b_zip = QPushButton(" Lưu gói báo lỗi (.zip)")
        b_zip.setIcon(make_icon("export", "#090c10", 14))
        b_zip.setObjectName("GoldBtn")
        b_zip.clicked.connect(self._export_bug_zip)

        b_close = QPushButton("Đóng")
        b_close.clicked.connect(self.accept)

        foot.addWidget(b_copy)
        foot.addWidget(b_zip)
        foot.addStretch()
        foot.addWidget(b_close)
        lay.addLayout(foot)

        QShortcut(QKeySequence("Ctrl+V"), self, self._on_ctrl_v)

        if initial_shot is not None and not initial_shot.isNull():
            self._add_image("screenshot_app.png", initial_shot.toImage())
        else:
            self._refresh_att_ui()

    def _build_diag_summary(self, compact: bool = False) -> str:
        rdy, tot = aic.count_ready_models()
        tabs_n = len(getattr(self.main_win, "_tabs", []))
        items_n = len(getattr(self.main_win, "items", []))
        cur_dir = getattr(self.main_win, "current_folder", "") or "(Trống)"
        if compact:
            return (
                f"Hệ thống tự đính kèm: CNT Pick v{reng.APP_VERSION_STR} · {platform.system()} {platform.release()} · "
                f"rawpy={'OK' if reng.HAS_RAWPY else 'Thiếu'} · AI={rdy}/{tot} · Tabs={tabs_n} · Ảnh={items_n}"
            )
        return (
            f"=== CNT PICK BUG REPORT ===\n"
            f"Thời gian : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Phiên bản : CNT Pick v{reng.APP_VERSION_STR} (Frozen={getattr(sys, 'frozen', False)})\n"
            f"Hệ điều hành: {platform.platform()}\n"
            f"Python    : {sys.version.split()[0]}\n"
            f"LibRaw    : {'Sẵn sàng' if reng.HAS_RAWPY else 'Chưa cài'}\n"
            f"AI Local  : {rdy}/{tot} model (ONNXRuntime={'OK' if aic.is_onnxruntime_available() else 'Thiếu'})\n"
            f"Thư mục   : {cur_dir} ({items_n} ảnh · {tabs_n} tab đang mở)\n"
            f"Chế độ RAW: {self.main_win.settings.get('raw_quality_mode')} / {self.main_win.settings.get('raw_color_mode')}\n"
            f"===========================\n\n"
            f"Mô tả lỗi:\n{self.txt_desc.toPlainText().strip() or '(Chưa nhập mô tả)'}\n"
        )

    def _add_image(self, name: str, qimg: QImage):
        if qimg.isNull():
            return
        if len(self._attachments) >= self.MAX_ATTACHMENTS:
            QMessageBox.information(self, "Đã đủ 3 ảnh", "Chỉ đính kèm tối đa 3 ảnh — hãy xóa bớt 1 ảnh cũ trước.")
            return
        self._attachments.append((name, qimg))
        self._refresh_att_ui()

    def _remove_image(self, idx: int):
        if 0 <= idx < len(self._attachments):
            self._attachments.pop(idx)
            self._refresh_att_ui()

    def _refresh_att_ui(self):
        while self.att_lay.count():
            it = self.att_lay.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        self.lbl_att_cnt.setText(f"Ảnh đính kèm ({len(self._attachments)}/{self.MAX_ATTACHMENTS}):")
        if not self._attachments:
            lb = QLabel("Chưa có ảnh nào — bấm [Chụp màn hình app], nhấn Ctrl+V để dán hoặc kéo thả ảnh vào đây")
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lb.setStyleSheet("color: #64748b; font-size: 11px; border: none; background: transparent;")
            self.att_lay.addWidget(lb, 1)
            return

        for idx, (nm, qi) in enumerate(self._attachments):
            box = QFrame()
            box.setStyleSheet("QFrame { background-color: #0b0d12; border: 1px solid #2d3548; border-radius: 6px; }")
            bl = QHBoxLayout(box)
            bl.setContentsMargins(6, 5, 6, 5)
            bl.setSpacing(6)

            th = QLabel()
            pm = QPixmap.fromImage(qi).scaled(82, 68, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            th.setPixmap(pm)
            th.setStyleSheet("border: none; background: transparent;")

            vc = QVBoxLayout()
            vc.setSpacing(3)
            short_n = nm if len(nm) <= 14 else nm[:12] + "…"
            ln = QLabel(f"{short_n}\n{qi.width()}×{qi.height()}")
            ln.setStyleSheet("color: #cbd5e1; font-size: 10px; border: none; background: transparent;")
            b_rm = QPushButton("Xóa")
            b_rm.setFixedHeight(22)
            b_rm.setStyleSheet("padding: 1px 6px; font-size: 10px; color: #f87171;")
            b_rm.clicked.connect(lambda checked=False, i=idx: self._remove_image(i))
            vc.addWidget(ln)
            vc.addWidget(b_rm)

            bl.addWidget(th)
            bl.addLayout(vc)
            self.att_lay.addWidget(box)
        self.att_lay.addStretch()

    def _capture_app_window(self):
        if len(self._attachments) >= self.MAX_ATTACHMENTS:
            QMessageBox.information(self, "Đã đủ 3 ảnh", "Chỉ đính kèm tối đa 3 ảnh.")
            return
        self.hide()
        QApplication.processEvents()
        QTimer.singleShot(140, self._finish_capture)

    def _finish_capture(self):
        try:
            pm = self.main_win.grab()
            if not pm.isNull():
                self._add_image(f"app_shot_{len(self._attachments)+1}.png", pm.toImage())
        finally:
            self.show()
            self.raise_()
            self.activateWindow()

    def _on_ctrl_v(self):
        cb = QApplication.clipboard()
        if cb is not None:
            qi = cb.image()
            if not qi.isNull():
                self._add_image(f"clipboard_{len(self._attachments)+1}.png", qi)
                return
        if self.txt_desc.hasFocus():
            self.txt_desc.paste()

    def _paste_from_clipboard(self):
        cb = QApplication.clipboard()
        if cb is None:
            return
        qi = cb.image()
        if not qi.isNull():
            self._add_image(f"clipboard_{len(self._attachments)+1}.png", qi)
        else:
            QMessageBox.information(self, "Clipboard trống", "Clipboard hiện không có ảnh nào để dán.")

    def _browse_images(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Chọn ảnh chụp lỗi (tối đa 3 ảnh)", "", "Ảnh (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        for fp in files:
            if len(self._attachments) >= self.MAX_ATTACHMENTS:
                break
            qi = QImage(fp)
            if not qi.isNull():
                self._add_image(os.path.basename(fp), qi)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()

    def dropEvent(self, event):
        md = event.mimeData()
        if md.hasImage():
            qi = QImage(md.imageData())
            if not qi.isNull():
                self._add_image(f"dropped_{len(self._attachments)+1}.png", qi)
                return
        for url in md.urls():
            fp = url.toLocalFile()
            if fp and os.path.isfile(fp) and len(self._attachments) < self.MAX_ATTACHMENTS:
                qi = QImage(fp)
                if not qi.isNull():
                    self._add_image(os.path.basename(fp), qi)

    def _copy_report_text(self):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._build_diag_summary(compact=False))
            QMessageBox.information(self, "Đã copy", "Đã copy đầy đủ nội dung báo lỗi & thông số máy vào Clipboard!")

    def _export_bug_zip(self):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_dir = os.path.join(reng.get_app_data_dir(), "bug_reports")
        os.makedirs(default_dir, exist_ok=True)
        default_zip = os.path.join(default_dir, f"CNTPick_BugReport_{stamp}.zip")
        out_zip, _ = QFileDialog.getSaveFileName(self, "Lưu gói báo lỗi (.zip)", default_zip, "ZIP Archive (*.zip)")
        if not out_zip:
            return
        try:
            with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("bug_report.txt", self._build_diag_summary(compact=False).encode("utf-8"))
                for idx, (nm, qi) in enumerate(self._attachments, 1):
                    tmp_png = os.path.join(default_dir, f"_tmp_att_{idx}.png")
                    qi.save(tmp_png, "PNG")
                    base = os.path.splitext(nm)[0]
                    zf.write(tmp_png, arcname=f"image_{idx}_{base}.png")
                    try:
                        os.remove(tmp_png)
                    except Exception:
                        pass
            QMessageBox.information(self, "Đã lưu gói báo lỗi", f"Đã lưu báo lỗi & {len(self._attachments)} ảnh tại:\n{out_zip}")
            open_in_explorer(os.path.dirname(out_zip))
        except Exception as exc:
            QMessageBox.warning(self, "Lỗi lưu file", str(exc))


# ---------------------------------------------------------------------------
# 9. 1-Click Silent Zero-CMD Auto-Updater Dialog (TMV-Style Mandatory Restart at 100%)
# ---------------------------------------------------------------------------

class UpdateCheckThread(QThread):
    checked = Signal(dict)

    def __init__(self, update_url: str):
        super().__init__()
        self.update_url = update_url

    def run(self):
        self.checked.emit(reng.check_for_app_update(self.update_url))


class UpdateDownloadThread(QThread):
    prog = Signal(int, int, float)
    finished_dl = Signal(bool, str)

    def __init__(self, url: str, dest_path: str, sha256: str = "", verify_exe: bool = True):
        super().__init__()
        self.url = url
        self.dest_path = dest_path
        self.sha256 = sha256
        self.verify_exe = verify_exe
        self.cancel_ev = threading.Event()

    def cancel(self):
        self.cancel_ev.set()

    def run(self):
        ok, msg = reng.download_update_file(
            self.url,
            self.dest_path,
            expected_sha256=self.sha256,
            verify_pe_exe=self.verify_exe,
            progress_cb=lambda d, t, sp: self.prog.emit(d, t, sp),
            cancel_event=self.cancel_ev,
        )
        self.finished_dl.emit(ok, msg)


class UpdateDialog(QDialog):
    """
    1-Click Silent Zero-CMD Auto-Updater Dialog:
      - Downloads new CNT Pick.exe with live speed & PE/SHA-256 verification.
      - Once download reaches 100%, locks into TMV-style Mandatory Restart mode (no X/Esc bypass!)
        with an immediate [Khởi động lại ngay] button + 3s countdown, then swaps the EXE silently
        with ZERO CMD window and relaunches the updated CNT Pick automatically!
    """

    def __init__(self, main_win, initial_info: Optional[Dict[str, Any]] = None, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self._info: Optional[Dict[str, Any]] = initial_info
        self._chk_thread: Optional[UpdateCheckThread] = None
        self._dl_thread: Optional[UpdateDownloadThread] = None
        self._must_restart: bool = False
        self._pending_exe_path: str = ""
        self._restart_triggered: bool = False
        self._restart_countdown: int = 3
        self._restart_timer = QTimer(self)
        self._restart_timer.setInterval(1000)
        self._restart_timer.timeout.connect(self._on_restart_tick)

        self.setWindowTitle(f"Cập nhật — CNT Pick v{reng.APP_VERSION_STR}")
        self.resize(600, 385)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        # Header Version Banner
        top = QFrame()
        top.setObjectName("PanelCard")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(12)

        ico_l = QLabel()
        ico_l.setPixmap(make_icon("logo", "#ffffff", 38).pixmap(38, 38))
        ico_l.setStyleSheet("border: none; background: transparent;")
        tl.addWidget(ico_l)

        vc = QVBoxLayout()
        vc.setSpacing(2)
        t_main = QLabel(f"CNT Pick  (v{reng.APP_VERSION_STR})")
        t_main.setStyleSheet("color: #f8fafc; font-weight: 800; font-size: 14.5px; border: none; background: transparent;")
        self.lbl_state = QLabel("Bấm [Kiểm tra] để tìm phiên bản mới nhất.")
        self.lbl_state.setWordWrap(True)
        self.lbl_state.setStyleSheet("color: #94a3b8; font-size: 11.5px; border: none; background: transparent;")
        vc.addWidget(t_main)
        vc.addWidget(self.lbl_state)
        tl.addLayout(vc, 1)

        self.btn_recheck = QPushButton(" Kiểm tra")
        self.btn_recheck.setIcon(make_icon("update", "#7dd3fc", 14))
        self.btn_recheck.clicked.connect(self._run_check)
        tl.addWidget(self.btn_recheck)
        lay.addWidget(top)

        # Mandatory Restart Banner (shown at 100% download, TMV-style)
        self.restart_banner = QFrame()
        self.restart_banner.setVisible(False)
        self.restart_banner.setStyleSheet(
            "QFrame { background-color: rgba(16, 185, 129, 0.14); border: 1.5px solid #22c55e; border-radius: 8px; }"
        )
        rbl = QVBoxLayout(self.restart_banner)
        rbl.setContentsMargins(12, 9, 12, 9)
        rbl.setSpacing(3)
        self.lbl_restart_notice = QLabel(
            "✓ Đã tải xong 100%! Bắt buộc khởi động lại để hoàn tất cập nhật (cài ngầm, không bật cửa sổ CMD)."
        )
        self.lbl_restart_notice.setWordWrap(True)
        self.lbl_restart_notice.setStyleSheet("color: #86efac; font-weight: 800; font-size: 12px; border: none; background: transparent;")
        rbl.addWidget(self.lbl_restart_notice)
        lay.addWidget(self.restart_banner)

        # Release Notes / Changelog Box
        lbl_notes = QLabel("NỘI DUNG BẢN CẬP NHẬT:")
        lbl_notes.setObjectName("SectionTitle")
        lay.addWidget(lbl_notes)

        self.txt_notes = QTextEdit()
        self.txt_notes.setReadOnly(True)
        self.txt_notes.setStyleSheet(
            "background-color: #0a0c10; border: 1px solid #202532; border-radius: 8px; "
            "color: #cbd5e1; font-size: 11.5px; padding: 8px;"
        )
        self.txt_notes.setPlainText(
            "• Dữ liệu Bộ Nhớ AI Studio (CNT_Pick_AI_Memory), 4 Model AI Local Offline, "
            "preset, tab đang mở và toàn bộ cài đặt của bạn được giữ nguyên 100% sau khi cập nhật.\n"
            "• Khi tải xong 100%, phần mềm sẽ yêu cầu khởi động lại ngay và tự cập nhật ngầm (không hiện CMD)."
        )
        lay.addWidget(self.txt_notes, 1)

        # Progress bar
        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        lay.addWidget(self.pbar)

        # Footer Buttons
        foot = QHBoxLayout()
        self.btn_open_web = QPushButton("Mở trang phát hành")
        self.btn_open_web.setVisible(False)
        self.btn_open_web.clicked.connect(self._open_release_page)
        foot.addWidget(self.btn_open_web)
        foot.addStretch()

        self.btn_cancel_dl = QPushButton("Hủy tải")
        self.btn_cancel_dl.setStyleSheet("background-color: #991b1b; border: 1px solid #ef4444; color: #ffffff; font-weight: 700;")
        self.btn_cancel_dl.setVisible(False)
        self.btn_cancel_dl.clicked.connect(lambda: self._dl_thread.cancel() if self._dl_thread else None)

        self.btn_apply = QPushButton(" Cập nhật ngay")
        self.btn_apply.setObjectName("GoldBtn")
        self.btn_apply.setIcon(make_icon("update", "#090c10", 15))
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._on_apply_or_restart_clicked)

        self.btn_close = QPushButton("Đóng")
        self.btn_close.clicked.connect(self.accept)

        foot.addWidget(self.btn_cancel_dl)
        foot.addWidget(self.btn_apply)
        foot.addWidget(self.btn_close)
        lay.addLayout(foot)

        if initial_info is not None:
            self._apply_check_result(initial_info)
        elif self.main_win.get_update_url().strip():
            self._run_check()

    def reject(self):
        if self._must_restart:
            return
        super().reject()

    def closeEvent(self, event):
        if self._must_restart and not self._restart_triggered:
            event.ignore()
            return
        super().closeEvent(event)

    def _run_check(self):
        if self._must_restart:
            return
        url = self.main_win.get_update_url().strip()
        if not url:
            self.lbl_state.setText("Chưa có link nguồn cập nhật — hãy vào Cài đặt > Hệ thống để điền link.")
            self.lbl_state.setStyleSheet("color: #fbbf24; font-size: 11.5px; font-weight: 700; border: none; background: transparent;")
            return
        if self._chk_thread and self._chk_thread.isRunning():
            return
        self.btn_recheck.setEnabled(False)
        self.lbl_state.setText("Đang kiểm tra phiên bản mới...")
        self.lbl_state.setStyleSheet("color: #38bdf8; font-size: 11.5px; font-weight: 700; border: none; background: transparent;")
        self._chk_thread = UpdateCheckThread(url)
        self._chk_thread.checked.connect(self._on_checked)
        self._chk_thread.start()

    def _on_checked(self, info: Dict[str, Any]):
        self.btn_recheck.setEnabled(True)
        self._apply_check_result(info)
        self.main_win.on_update_info_received(info)

    def _apply_check_result(self, info: Dict[str, Any]):
        self._info = info
        if not info.get("ok"):
            self.lbl_state.setText("⚠ " + str(info.get("error") or "Không thể kiểm tra cập nhật."))
            self.lbl_state.setStyleSheet("color: #fbbf24; font-size: 11.5px; font-weight: 700; border: none; background: transparent;")
            self.btn_apply.setEnabled(False)
            return

        latest = str(info.get("latest_version", reng.APP_VERSION_STR))
        notes = str(info.get("notes") or "").strip()
        if notes:
            self.txt_notes.setPlainText(notes)
        self.btn_open_web.setVisible(bool(info.get("page_url")))

        if info.get("has_update"):
            sz_mb = float(info.get("asset_size") or 0) / (1024.0 * 1024.0)
            sz_txt = f" (~{sz_mb:.1f} MB)" if sz_mb >= 1.0 else ""
            self.lbl_state.setText(f"● Có bản mới v{latest}{sz_txt} — sẵn sàng cập nhật ngay!")
            self.lbl_state.setStyleSheet("color: #4ade80; font-size: 12px; font-weight: 800; border: none; background: transparent;")
            self.btn_apply.setEnabled(bool(info.get("download_url")))
            self.btn_apply.setText(f" Cập nhật lên v{latest}")
        else:
            self.lbl_state.setText(f"✓ Bạn đang dùng phiên bản mới nhất (v{reng.APP_VERSION_STR}).")
            self.lbl_state.setStyleSheet("color: #4ade80; font-size: 11.5px; font-weight: 700; border: none; background: transparent;")
            self.btn_apply.setEnabled(False)
            self.btn_apply.setText(" Đã là bản mới nhất")

    def _open_release_page(self):
        url = str((self._info or {}).get("page_url") or "").strip()
        if url:
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception:
                pass

    def _on_apply_or_restart_clicked(self):
        if self._must_restart:
            self._execute_mandatory_restart()
        else:
            self._start_update_download()

    def _start_update_download(self):
        if not self._info or not self._info.get("download_url"):
            return
        if self._dl_thread and self._dl_thread.isRunning():
            return

        dl_url = str(self._info["download_url"])
        is_exe_asset = dl_url.split("?")[0].lower().endswith(".exe")
        if getattr(sys, "frozen", False) and is_exe_asset:
            dest_dir = os.path.dirname(os.path.abspath(sys.executable))
            dest_path = os.path.join(dest_dir, os.path.basename(sys.executable) + ".new")
            try:
                os.makedirs(dest_dir, exist_ok=True)
                test_f = os.path.join(dest_dir, ".cnt_write_test")
                with open(test_f, "w") as tf:
                    tf.write("ok")
                os.remove(test_f)
            except Exception:
                dest_path = os.path.join(reng.get_app_data_dir(), "CNT_Pick_New.exe")
        else:
            fname = str(self._info.get("asset_name") or "CNT_Pick_Update.exe")
            dest_path = os.path.join(reng.get_app_data_dir(), "updates", fname)

        self.pbar.setVisible(True)
        self.pbar.setMaximum(100)
        self.pbar.setValue(0)
        self.btn_apply.setEnabled(False)
        self.btn_recheck.setEnabled(False)
        self.btn_close.setEnabled(False)
        self.btn_cancel_dl.setVisible(True)

        self._dl_thread = UpdateDownloadThread(
            dl_url,
            dest_path,
            sha256=str(self._info.get("sha256") or ""),
            verify_exe=is_exe_asset,
        )
        self._dl_thread.prog.connect(self._on_dl_prog)
        self._dl_thread.finished_dl.connect(self._on_dl_done)
        self._dl_thread.start()

    def _on_dl_prog(self, done_b: int, tot_b: int, speed_mbs: float):
        if tot_b > 0:
            pct = min(99, int(done_b * 100 / tot_b))
            self.pbar.setValue(pct)
            self.pbar.setFormat(
                f"Đang tải: {done_b/(1024*1024):.1f} / {tot_b/(1024*1024):.1f} MB  ({speed_mbs:.1f} MB/s)  %p%"
            )
        else:
            self.pbar.setFormat(f"Đang tải: {done_b/(1024*1024):.1f} MB ({speed_mbs:.1f} MB/s)")

    def _on_dl_done(self, ok: bool, path_or_err: str):
        self.btn_cancel_dl.setVisible(False)
        if not ok:
            self.pbar.setVisible(False)
            self.btn_recheck.setEnabled(True)
            self.btn_close.setEnabled(True)
            self.lbl_state.setText("⚠ " + path_or_err)
            self.lbl_state.setStyleSheet("color: #f87171; font-size: 11.5px; font-weight: 700; border: none; background: transparent;")
            self.btn_apply.setEnabled(True)
            return

        if getattr(sys, "frozen", False) and (path_or_err.lower().endswith(".new") or path_or_err.lower().endswith(".exe")):
            # Enter TMV-Style Mandatory Restart Mode at 100% — user MUST restart, cannot cancel/skip!
            latest = str((self._info or {}).get("latest_version") or "")
            self._must_restart = True
            self._pending_exe_path = path_or_err
            self._restart_countdown = 3

            self.pbar.setVisible(True)
            self.pbar.setValue(100)
            self.pbar.setFormat("✓ Đã tải xong 100% — Sẵn sàng khởi động lại!")
            self.pbar.setStyleSheet("QProgressBar::chunk { background-color: #22c55e; border-radius: 4px; }")

            self.restart_banner.setVisible(True)
            self.lbl_restart_notice.setText(
                f"✓ Đã tải xong 100% bản v{latest}! Bắt buộc khởi động lại để hoàn tất cập nhật "
                f"(tự động cài đặt ngầm — không bật cửa sổ CMD)."
            )
            self.lbl_state.setText(f"✓ Tải xong 100% bản v{latest} — Bắt buộc khởi động lại ứng dụng!")
            self.lbl_state.setStyleSheet("color: #4ade80; font-size: 12px; font-weight: 800; border: none; background: transparent;")

            self.btn_recheck.setEnabled(False)
            self.btn_close.setVisible(False)
            self.btn_open_web.setVisible(False)
            self.btn_apply.setEnabled(True)
            self.btn_apply.setText(f" Khởi động lại ngay ({self._restart_countdown}s)")
            self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
            self.show()
            self._restart_timer.start()
        else:
            self.pbar.setVisible(False)
            self.btn_recheck.setEnabled(True)
            self.btn_close.setEnabled(True)
            QMessageBox.information(
                self,
                "Đã tải xong bản cập nhật",
                f"Đã tải bản mới về:\n{path_or_err}\n\n"
                "(Khi chạy từ bản đóng gói CNT Pick.exe, phần mềm sẽ bắt buộc khởi động lại và tự thay thế ngầm không hiện CMD!)",
            )
            open_in_explorer(os.path.dirname(path_or_err))
            self.accept()

    def _on_restart_tick(self):
        if self._restart_triggered:
            self._restart_timer.stop()
            return
        self._restart_countdown -= 1
        if self._restart_countdown <= 0:
            self._restart_timer.stop()
            self._execute_mandatory_restart()
        else:
            self.btn_apply.setText(f" Khởi động lại ngay ({self._restart_countdown}s)")

    def _execute_mandatory_restart(self):
        if self._restart_triggered:
            return
        self._restart_triggered = True
        self._restart_timer.stop()
        self.btn_apply.setEnabled(False)
        self.btn_apply.setText(" Đang khởi động lại...")

        if self.main_win is not None:
            if hasattr(self.main_win, "_save_tabs_to_settings"):
                self.main_win._save_tabs_to_settings()
            else:
                self.main_win.cfg_mgr.save(self.main_win.settings)

        target_ver = str((self._info or {}).get("latest_version") or "")
        ok_swap, msg_swap = reng.launch_windows_exe_self_update(self._pending_exe_path, target_version=target_ver)
        if not ok_swap:
            self._restart_triggered = False
            self._must_restart = False
            self.btn_close.setVisible(True)
            self.btn_close.setEnabled(True)
            self.btn_apply.setEnabled(True)
            self.btn_apply.setText(" Thử khởi động lại")
            QMessageBox.warning(self, "Không thể tự thay file", msg_swap)
            open_in_explorer(os.path.dirname(self._pending_exe_path))
            return

        self.lbl_state.setText("✓ Đang đóng bản cũ và mở bản mới (không hiện CMD)...")
        QApplication.processEvents()
        self._must_restart = False
        self.accept()
        if self.main_win is not None:
            if hasattr(self.main_win, "shutdown_for_update"):
                QTimer.singleShot(80, self.main_win.shutdown_for_update)
            elif hasattr(self.main_win, "force_quit_app"):
                QTimer.singleShot(80, self.main_win.force_quit_app)
            else:
                QTimer.singleShot(80, self.main_win.close)
        QTimer.singleShot(380, lambda: os._exit(0))
