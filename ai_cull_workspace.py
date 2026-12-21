# -*- coding: utf-8 -*-
"""
CNT Pick v4.1 — AI Photo Studio Culling Workspace (PySide6)
Full-featured local AI culling workflow matching & upgrading AI Photo Studio (aiphoto.io.vn):
  1. Bảng điều khiển (Dashboard): Folder picker, live multi-threaded scan, recent sessions
  2. Duyệt ảnh (Review):
     - Nhóm trùng & Lưới: Grouped burst cards + single photos with 1-click Giữ/Loại
     - Duyệt chi tiết (3-Column Inspector):
       * Smooth cursor-anchored Mouse-Wheel Zoom (1x..10x) + Left-Drag Pan + Middle-click/Double-click/Z 1:1
       * Full Keyboard Control: ←/→/↑/↓ step photo, G = Giữ, X = Loại, F = Toggle Face/Eye/Mouth Overlay, Z = 1:1, Esc = Back
       * Draws ALL detected Faces + Left/Right Eye contours + Irises + Mouth contours directly on the photo!
       * Right panel: ✓ Giữ / ✕ Loại, ĐIỂM TỔNG, 7 score bars, LÝ DO ĐÁNH GIÁ AI, KHUÔN MẶT (N) (up to 24 people), EXIF
     - Non-destructive Approve -> moves rejected photos (RAW+JPG+XMP) to <Folder>\Rejected (+ 1-click Undo!)
  3. Thống kê & AI học từ studio: 7 KPI cards, ranked rejection reasons chart, real L2-Logistic Regression trainer
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import ai_culling as aic
import ai_studio_engine as ase
import dialogs as dlgs
import raw_engine as reng
from ui_icons import make_icon


def _mono_font(pt: float = 8.5, weight: QFont.Weight = QFont.Weight.DemiBold) -> QFont:
    f = QFont("Cascadia Mono", int(round(pt)), weight)
    f.setFamilies(["Cascadia Mono", "Consolas", "Courier New"])
    f.setPointSizeF(pt)
    f.setFixedPitch(True)
    return f


def _score_color(val: float) -> str:
    if val >= 75.0:
        return "#22c55e"
    if val >= 55.0:
        return "#f59e0b"
    return "#ef4444"


def _ui_font(pt: float = 9.0, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont("Segoe UI", int(round(pt)), weight)
    f.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Arial"])
    f.setPointSizeF(pt)
    return f


def _cover_source_rect(src_w: float, src_h: float, dst_w: float, dst_h: float, v_bias: float = 0.25) -> QRectF:
    """Aspect-preserving cover crop matching outer Contact Sheet (v_bias=0.25 keeps heads/eyes framed)."""
    if src_w <= 0 or src_h <= 0 or dst_w <= 0 or dst_h <= 0:
        return QRectF(0, 0, src_w, src_h)
    src_ar = src_w / src_h
    dst_ar = dst_w / dst_h
    if src_ar > dst_ar:
        cw = src_h * dst_ar
        return QRectF((src_w - cw) * 0.5, 0.0, cw, src_h)
    ch = src_w / dst_ar
    return QRectF(0.0, (src_h - ch) * v_bias, src_w, ch)


ROLE_CULL_POS = Qt.ItemDataRole.UserRole + 21


class AICullCardDelegate(QStyledItemDelegate):
    """Virtualized 60fps Contact Sheet delegate for AI Review (full-width multi-column grid, 0 wasted space!)."""

    def __init__(self, ws: "AICullWorkspace", parent=None):
        super().__init__(parent)
        self.ws = ws

    def sizeHint(self, option, index) -> QSize:
        sz = int(getattr(self.ws, "_grid_thumb_size", 196))
        return QSize(sz, int(sz * 0.76) + 74)

    def toggle_btn_rect_in(self, option_rect: QRect) -> QRect:
        card = option_rect.adjusted(4, 4, -4, -4)
        return QRect(card.left() + 7, card.bottom() - 29, card.width() - 14, 22)

    def _draw_pill(self, p: QPainter, x: float, y: float, txt: str, bg: QColor, fg: QColor, mono: bool = False) -> float:
        p.setFont(_mono_font(7.2, QFont.Weight.Bold) if mono else _ui_font(7.2, QFont.Weight.Bold))
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(txt) + 12
        h = 17
        r = QRectF(x, y, w, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(r, 4.5, 4.5)
        p.setPen(fg)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
        return float(w)

    def paint(self, p: QPainter, option, index):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        pos = index.data(ROLE_CULL_POS)
        if not isinstance(pos, int) or pos < 0 or pos >= len(self.ws.results):
            p.restore()
            return

        res = self.ws.results[pos]
        rect = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        keep = res.decision_keep

        card_path = QPainterPath()
        card_path.addRoundedRect(QRectF(rect), 9.0, 9.0)
        if keep:
            bg_col = QColor("#18222f" if hovered else "#121923")
            border_col = QColor("#22c55e" if hovered else "#16a34a")
        else:
            bg_col = QColor("#261921" if hovered else "#1a1318")
            border_col = QColor("#ef4444" if hovered else "#dc2626")
        p.fillPath(card_path, bg_col)

        img_h = max(64, rect.height() - 74)
        img_rect = QRect(rect.left() + 5, rect.top() + 5, rect.width() - 10, img_h)
        img_clip = QPainterPath()
        img_clip.addRoundedRect(QRectF(img_rect), 6.5, 6.5)
        p.save()
        p.setClipPath(img_clip)
        p.fillRect(img_rect, QColor("#090b10"))

        pm = self.ws.main_win.get_thumb(res.primary_path)
        if pm is not None and not pm.isNull():
            src_r = _cover_source_rect(pm.width(), pm.height(), img_rect.width(), img_rect.height(), v_bias=0.25)
            p.drawPixmap(QRectF(img_rect), pm, src_r)
        else:
            p.setPen(QColor("#475569"))
            p.setFont(_mono_font(8.0, QFont.Weight.Normal))
            p.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "···")

        if res.user_tag == "unrejectable_moment":
            self._draw_pill(p, img_rect.left() + 6, img_rect.top() + 6, "★ KHOẢNH KHẮC", QColor(234, 179, 8, 238), QColor("#090c10"))
        elif res.group_id >= 0:
            if res.is_best_in_group:
                self._draw_pill(p, img_rect.left() + 6, img_rect.top() + 6, f"★ Nhóm #{res.group_id + 1}", QColor(16, 185, 129, 232), QColor("#041f15"))
            else:
                self._draw_pill(p, img_rect.left() + 6, img_rect.top() + 6, f"Nhóm #{res.group_id + 1}", QColor(37, 99, 235, 225), QColor("#ffffff"))

        sc_txt = f"{res.total_score:.1f}"
        p.setFont(_mono_font(7.6, QFont.Weight.Bold))
        sc_w = p.fontMetrics().horizontalAdvance(sc_txt) + 12
        self._draw_pill(
            p, img_rect.right() - sc_w - 5, img_rect.top() + 6, sc_txt,
            QColor(9, 12, 18, 215), QColor(_score_color(res.total_score)), mono=True,
        )
        p.restore()

        fy1 = img_rect.bottom() + 5
        avail_w = rect.width() - 14
        if res.faces:
            fc_txt = f"{len(res.faces)}👤"
            p.setFont(_mono_font(7.0, QFont.Weight.DemiBold))
            fc_w = p.fontMetrics().horizontalAdvance(fc_txt) + 6
            p.setPen(QColor("#94a3b8"))
            p.drawText(QRectF(rect.right() - fc_w - 7, fy1, fc_w, 15), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, fc_txt)
            avail_w -= int(fc_w) + 4

        p.setFont(_mono_font(7.8, QFont.Weight.DemiBold))
        p.setPen(QColor("#f1f5f9"))
        nm = p.fontMetrics().elidedText(res.filename, Qt.TextElideMode.ElideMiddle, max(44, avail_w))
        p.drawText(QRectF(rect.left() + 7, fy1, avail_w, 15), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, nm)

        fy2 = fy1 + 16
        p.setFont(_ui_font(7.8, QFont.Weight.Normal))
        p.setPen(QColor("#fde047" if res.user_note else ("#94a3b8" if keep else "#fca5a5")))
        rs_txt = p.fontMetrics().elidedText(res.reason_vi, Qt.TextElideMode.ElideRight, max(44, rect.width() - 14))
        p.drawText(QRectF(rect.left() + 7, fy2, rect.width() - 14, 15), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, rs_txt)

        btn_r = self.toggle_btn_rect_in(option.rect)
        if keep:
            p.setPen(QPen(QColor("#16a34a"), 1.1))
            p.setBrush(QBrush(QColor(22, 163, 74, 58)))
            p.drawRoundedRect(QRectF(btn_r), 5.0, 5.0)
            p.setPen(QColor("#4ade80"))
            b_txt = "✓ Giữ" + (" (Đã dạy)" if res.user_note else (" (Sửa)" if res.user_overridden else ""))
        else:
            p.setPen(QPen(QColor("#dc2626"), 1.1))
            p.setBrush(QBrush(QColor(220, 38, 38, 58)))
            p.drawRoundedRect(QRectF(btn_r), 5.0, 5.0)
            p.setPen(QColor("#f87171"))
            b_txt = "✕ Loại" + (" (Đã dạy)" if res.user_note else (" (Sửa)" if res.user_overridden else ""))
        p.setFont(_ui_font(8.3, QFont.Weight.Bold))
        p.drawText(QRectF(btn_r), Qt.AlignmentFlag.AlignCenter, b_txt)

        p.setBrush(Qt.BrushStyle.NoBrush)
        if selected:
            p.setPen(QPen(QColor("#38bdf8"), 2.6))
            p.drawRoundedRect(QRectF(rect), 9.0, 9.0)
        else:
            p.setPen(QPen(border_col, 1.6))
            p.drawRoundedRect(QRectF(rect), 9.0, 9.0)
        p.restore()


class ClickableTeachCard(QFrame):
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class FitWidthScrollArea(QScrollArea):
    """ScrollArea that ALWAYS locks its child widget width to the exact viewport width -> 0px right-edge clipping!"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)

    def _sync_child_width(self):
        w = self.widget()
        if w is not None:
            vw = self.viewport().width()
            if vw > 20:
                w.setFixedWidth(vw)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_child_width()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_child_width()


class TeachAIDialog(QDialog):
    """
    Interactive Hand-Typed Teach AI Modal:
      - mode='photo': Click on LÝ DO ĐÁNH GIÁ AI -> teach AI why a photo is an unrejectable moment / keep / reject
      - mode='face':  Click on Mặt #1/#2/#3 -> teach AI that an object is NOT a face (flowers/hand/lace),
                      or is an intentional pose, or is a real defect — plus custom Vietnamese note!
    """

    def __init__(
        self,
        res: ase.PhotoCullResult,
        mode: str = "photo",
        face_detail: Optional[ase.FaceDetail] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.res = res
        self.mode = mode
        self.face_detail = face_detail
        self.chosen_tag: str = ""
        self.chosen_keep: bool = res.decision_keep
        self.chosen_note: str = ""
        self.auto_train: bool = True

        title_s = f"Dạy AI — Mặt #{face_detail.index} ({res.filename})" if (mode == "face" and face_detail) else f"Dạy AI — {res.filename}"
        self.setWindowTitle(title_s)
        self.resize(520, 420)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        hdr_row = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(make_icon("teach", "#facc15", 20).pixmap(20, 20))
        hdr = QLabel(
            f"Dạy AI nhận xét Mặt #{face_detail.index}" if (mode == "face" and face_detail)
            else "Dạy AI đánh giá bức ảnh này"
        )
        hdr.setStyleSheet("font-size: 15px; font-weight: 800; color: #f8fafc; background: transparent;")
        hdr_row.addWidget(ic)
        hdr_row.addWidget(hdr, 1)
        lay.addLayout(hdr_row)

        cur_info = (
            f"AI hiện đọc Mặt #{face_detail.index}: {face_detail.summary_vi}  (Độ tin cậy: {int(face_detail.det_score*100)}%)"
            if (mode == "face" and face_detail) else
            f"AI hiện đánh giá: {res.reason_vi}  ·  Điểm {res.total_score:.1f}"
        )
        lbl_cur = QLabel(cur_info)
        lbl_cur.setWordWrap(True)
        lbl_cur.setStyleSheet("color: #94a3b8; font-size: 11px;")
        lay.addWidget(lbl_cur)

        l_act = QLabel("1. CHỌN CÁCH DẠY AI GHI NHỚ:")
        l_act.setObjectName("SectionTitle")
        lay.addWidget(l_act)

        self.tag_grp = QButtonGroup(self)
        self._tag_btns: List[Tuple[str, bool, QPushButton]] = []

        if mode == "face":
            choices = [
                ("not_a_face", True, "✕  Không phải mặt người (vật thể / bó hoa / tay / ren váy) — Xóa khung & ghi nhớ"),
                ("face_keep_pose", True, "★  Tạo dáng đẹp / khoảnh khắc không thể loại — Giữ ảnh"),
                ("face_reject", False, "✕  Lỗi thật ở khuôn mặt này — Cần loại ảnh"),
            ]
        else:
            choices = [
                ("unrejectable_moment", True, "★  Đây là khoảnh khắc không thể loại — Luôn ưu tiên Giữ"),
                ("keep_override", True, "✓  Không nên loại — Giữ ảnh này (dạy AI nới tay)"),
                ("reject_override", False, "✕  Cần loại ảnh này — Loại (dạy AI soi kỹ hơn)"),
            ]

        for idx_c, (tag_k, keep_v, label_txt) in enumerate(choices):
            b = QPushButton(label_txt)
            b.setCheckable(True)
            b.setStyleSheet(
                "QPushButton { text-align: left; padding: 8px 11px; border-radius: 7px; font-weight: 700; font-size: 11.5px; }"
                "QPushButton:checked { background-color: #1e3a5f; border: 1.6px solid #38bdf8; color: #ffffff; }"
            )
            if idx_c == 0:
                b.setChecked(True)
            self.tag_grp.addButton(b, idx_c)
            self._tag_btns.append((tag_k, keep_v, b))
            lay.addWidget(b)

        l_txt = QLabel("2. NHẬP LÝ DO BẰNG TAY ĐỂ AI NHỚ CHO CÁC BỘ ẢNH SAU:")
        l_txt.setObjectName("SectionTitle")
        lay.addWidget(l_txt)

        # Quick Vietnamese suggestion chips (1-click insert into text input!)
        chips_row = QHBoxLayout()
        chips_row.setSpacing(5)
        chips = (
            ["Bó hoa / vật thể không phải mặt", "Tạo dáng nhắm mắt đẹp", "Nhắm mắt thật cần loại"]
            if mode == "face" else
            ["Khoảnh khắc không thể loại", "Cảm xúc tự nhiên cần giữ", "Mờ mặt chính cần loại"]
        )
        for ch_txt in chips:
            bc = QPushButton(ch_txt)
            bc.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            bc.setStyleSheet("padding: 3px 8px; font-size: 10.5px; border-radius: 10px; color: #7dd3fc;")
            bc.clicked.connect(lambda checked=False, t=ch_txt: self.txt_note.setPlainText(t))
            chips_row.addWidget(bc)
        chips_row.addStretch()
        lay.addLayout(chips_row)

        self.txt_note = QTextEdit()
        self.txt_note.setFixedHeight(78)
        self.txt_note.setPlaceholderText(
            "Nhập lý do của bạn... Ví dụ: Đây là bó hoa cầm tay không phải mặt người / Khoảnh khắc trao nhẫn không thể loại..."
        )
        if res.user_note:
            self.txt_note.setPlainText(res.user_note)
        lay.addWidget(self.txt_note)

        self.chk_train = QCheckBox("Tự động cập nhật mô hình Học AI ngay sau khi lưu (khi đủ ≥12 mẫu)")
        self.chk_train.setChecked(True)
        lay.addWidget(self.chk_train)

        foot = QHBoxLayout()
        foot.addStretch()
        b_cancel = QPushButton("Hủy")
        b_cancel.clicked.connect(self.reject)
        b_save = QPushButton(" Lưu & Dạy AI")
        b_save.setIcon(make_icon("check", "#ffffff", 14))
        b_save.setObjectName("AnalyzeBtn")
        b_save.clicked.connect(self._on_save)
        foot.addWidget(b_cancel)
        foot.addWidget(b_save)
        lay.addLayout(foot)

    def _on_save(self):
        sel_id = self.tag_grp.checkedId()
        if sel_id < 0 or sel_id >= len(self._tag_btns):
            sel_id = 0
        tag_k, keep_v, _ = self._tag_btns[sel_id]
        self.chosen_tag = tag_k
        self.chosen_keep = keep_v
        self.chosen_note = self.txt_note.toPlainText().strip()
        self.auto_train = self.chk_train.isChecked()
        self.accept()


# ---------------------------------------------------------------------------
# Multi-Threaded AI Culling Worker
# ---------------------------------------------------------------------------

class StudioCullWorker(QThread):
    progress = Signal(int, int, str, float)
    finished_cull = Signal(bool, list, int)

    def __init__(self, items: List[reng.PhotoItem], learner: Optional[ase.StudioAILearner] = None, max_workers: int = 4):
        super().__init__()
        self.items = list(items)
        self.learner = learner
        self.max_workers = max(2, min(8, int(max_workers)))
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def _one(self, idx: int) -> Tuple[int, ase.PhotoCullResult]:
        if self._cancel.is_set():
            return idx, ase.PhotoCullResult(item_idx=idx, filename=self.items[idx].display_name, primary_path=self.items[idx].primary_path)
        return idx, ase.analyze_single_photo_studio(self.items[idx], idx, learner=self.learner)

    def run(self):
        total = len(self.items)
        if total == 0:
            self.finished_cull.emit(False, [], 0)
            return

        results: List[Optional[ase.PhotoCullResult]] = [None] * total
        done = 0
        err_cnt = 0
        t0 = time.perf_counter()

        ex = ThreadPoolExecutor(max_workers=self.max_workers)
        in_flight = set()
        it = iter(range(total))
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

                done_futs, in_flight = wait(in_flight, timeout=0.06, return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    if self._cancel.is_set():
                        break
                    try:
                        idx, res = fut.result()
                        results[idx] = res
                        if res.error_msg:
                            err_cnt += 1
                        done += 1
                        fps = done / max(0.05, time.perf_counter() - t0)
                        self.progress.emit(done, total, res.filename, fps)
                    except Exception as exc:
                        err_cnt += 1
                        done += 1
                        self.progress.emit(done, total, f"Lỗi: {exc}", 0.0)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

        final_list = [r for r in results if r is not None]
        self.finished_cull.emit(self._cancel.is_set(), final_list, err_cnt)


# ---------------------------------------------------------------------------
# Score Progress Row
# ---------------------------------------------------------------------------

class ScoreBarRow(QWidget):
    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 1, 0, 1)
        hl.setSpacing(8)

        self.lbl_name = QLabel(label)
        self.lbl_name.setFixedWidth(72)
        self.lbl_name.setStyleSheet("color: #94a3b8; font-size: 10.6px; font-weight: 600; background: transparent;")

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setMinimumWidth(36)
        self.bar.setFixedHeight(7)

        self.lbl_val = QLabel("--")
        self.lbl_val.setFixedWidth(34)
        self.lbl_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_val.setFont(_mono_font(8.5, QFont.Weight.Bold))

        hl.addWidget(self.lbl_name)
        hl.addWidget(self.bar, 1)
        hl.addWidget(self.lbl_val)

    def set_score(self, val: float):
        v = int(round(max(0.0, min(100.0, val))))
        col = _score_color(val)
        self.bar.setValue(v)
        self.bar.setStyleSheet(
            "QProgressBar { background-color: #1c202b; border: none; border-radius: 3px; height: 7px; }"
            f"QProgressBar::chunk {{ background-color: {col}; border-radius: 3px; }}"
        )
        self.lbl_val.setText(f"{v}")
        self.lbl_val.setStyleSheet(f"color: {col}; background: transparent;")


# ---------------------------------------------------------------------------
# Photo Card Widget Inside Grouped Review Board
# ---------------------------------------------------------------------------

class GroupPhotoCard(QFrame):
    clicked_inspect = Signal(int)
    clicked_toggle = Signal(int)

    def __init__(self, res: ase.PhotoCullResult, pm: Optional[QPixmap], parent=None):
        super().__init__(parent)
        self.res = res
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(176, 214)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(5)

        self.lbl_img = QLabel()
        self.lbl_img.setFixedSize(162, 122)
        self.lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_img.setStyleSheet("background-color: #090b10; border-radius: 6px;")
        if pm is not None and not pm.isNull():
            scaled = pm.scaled(162, 122, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            x0 = max(0, (scaled.width() - 162) // 2)
            y0 = max(0, int((scaled.height() - 122) * 0.25))
            self.lbl_img.setPixmap(scaled.copy(x0, y0, min(162, scaled.width()), min(122, scaled.height())))
        else:
            self.lbl_img.setText("...")
        lay.addWidget(self.lbl_img)

        r1 = QHBoxLayout()
        r1.setSpacing(4)
        nm = res.filename if len(res.filename) <= 15 else res.filename[:12] + "…"
        l_nm = QLabel(nm)
        l_nm.setFont(_mono_font(7.6, QFont.Weight.DemiBold))
        l_nm.setStyleSheet("color: #e2e8f0; background: transparent; border: none;")
        l_sc = QLabel(f"{res.total_score:.1f}")
        l_sc.setFont(_mono_font(7.8, QFont.Weight.Bold))
        l_sc.setStyleSheet(f"color: {_score_color(res.total_score)}; background: transparent; border: none;")
        r1.addWidget(l_nm, 1)
        r1.addWidget(l_sc)
        lay.addLayout(r1)

        short_r = res.reason_vi
        if len(short_r) > 26:
            short_r = short_r[:25] + "…"
        self.lbl_reason = QLabel(short_r)
        self.lbl_reason.setToolTip(res.reason_vi)
        self.lbl_reason.setStyleSheet("color: #94a3b8; font-size: 10px; background: transparent; border: none;")
        lay.addWidget(self.lbl_reason)

        self.btn_dec = QPushButton()
        self.btn_dec.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_dec.setFixedHeight(24)
        self.btn_dec.clicked.connect(lambda: self.clicked_toggle.emit(self.res.item_idx))
        lay.addWidget(self.btn_dec)

        self.refresh_state()

    def refresh_state(self):
        keep = self.res.decision_keep
        if keep:
            self.setStyleSheet(
                "QFrame { background-color: #131922; border: 1.8px solid #16a34a; border-radius: 9px; }"
                "QFrame:hover { background-color: #18212d; }"
            )
            self.btn_dec.setText("✓ Giữ" + (" (Đã sửa)" if self.res.user_overridden else ""))
            self.btn_dec.setStyleSheet(
                "QPushButton { background-color: rgba(22, 163, 74, 0.22); color: #4ade80; "
                "border: 1px solid #16a34a; border-radius: 5px; font-weight: 800; font-size: 11px; padding: 1px; }"
                "QPushButton:hover { background-color: #16a34a; color: #ffffff; }"
            )
        else:
            self.setStyleSheet(
                "QFrame { background-color: #191318; border: 1.8px solid #dc2626; border-radius: 9px; }"
                "QFrame:hover { background-color: #241920; }"
            )
            self.btn_dec.setText("✕ Loại" + (" (Đã sửa)" if self.res.user_overridden else ""))
            self.btn_dec.setStyleSheet(
                "QPushButton { background-color: rgba(220, 38, 38, 0.22); color: #f87171; "
                "border: 1px solid #dc2626; border-radius: 5px; font-weight: 800; font-size: 11px; padding: 1px; }"
                "QPushButton:hover { background-color: #dc2626; color: #ffffff; }"
            )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked_inspect.emit(self.res.item_idx)
        super().mousePressEvent(event)


# ---------------------------------------------------------------------------
# Pro Detail Preview Canvas (Cursor-Anchored Wheel Zoom + Drag Pan + Face/Eye/Mouth Overlay!)
# ---------------------------------------------------------------------------

class CullDetailCanvas(QWidget):
    request_step = Signal(int)
    need_hq_raw = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._qimg = QImage()
        self._pm = QPixmap()
        self._peak_pm = QPixmap()
        self._faces: List[ase.FaceDetail] = []
        self._show_overlay = True
        self._focus_peaking = False
        self._hq_badge = ""
        self._hq_loading = False
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._panning = False
        self._last_pos = QPointF()

    def set_photo(
        self,
        pm: QPixmap,
        faces: List[ase.FaceDetail],
        reset_view: bool = True,
        qimg: Optional[QImage] = None,
        hq_badge: str = "",
        hq_loading: bool = False,
    ):
        self._pm = pm
        self._qimg = qimg if (qimg is not None and not qimg.isNull()) else (pm.toImage() if not pm.isNull() else QImage())
        self._peak_pm = QPixmap()
        self._faces = faces
        self._hq_badge = hq_badge
        self._hq_loading = hq_loading
        if reset_view:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        self.update()

    def set_show_overlay(self, on: bool):
        self._show_overlay = bool(on)
        self.update()

    def set_focus_peaking(self, on: bool):
        self._focus_peaking = bool(on)
        self._peak_pm = QPixmap()
        self.update()

    def _active_pm(self) -> QPixmap:
        if not self._focus_peaking or self._qimg.isNull():
            return self._pm
        if not self._peak_pm.isNull():
            return self._peak_pm
        try:
            q_rgb = self._qimg.convertToFormat(QImage.Format.Format_RGB888)
            w, h, bpl = q_rgb.width(), q_rgb.height(), q_rgb.bytesPerLine()
            arr = np.frombuffer(q_rgb.bits(), dtype=np.uint8).reshape((h, bpl))[:, :w * 3].reshape((h, w, 3))
            peaked = reng.render_focus_peaking(arr)
            c = np.ascontiguousarray(peaked)
            self._peak_pm = QPixmap.fromImage(QImage(c.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy())
            return self._peak_pm
        except Exception:
            return self._pm

    def reset_zoom(self):
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self.update()

    def _fit_scale(self) -> float:
        if self._pm.isNull():
            return 1.0
        bw = max(1.0, self.width() - 24.0)
        bh = max(1.0, self.height() - 24.0)
        return min(bw / float(self._pm.width()), bh / float(self._pm.height()))

    def toggle_zoom(self, anchor: Optional[QPointF] = None):
        if self._pm.isNull():
            return
        if self._zoom > 1.06:
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        else:
            fs = self._fit_scale()
            self._zoom = max(2.4, min(8.0, 1.0 / max(fs, 0.06)))
            if anchor is not None:
                c = QPointF(self.width() * 0.5, self.height() * 0.5)
                self._pan = (c - anchor) * (self._zoom - 1.0) * 0.65
            self.need_hq_raw.emit()
        self.update()

    def _draw_pill(self, p: QPainter, x: float, y: float, txt: str, bg: QColor, fg: QColor = QColor("#ffffff")) -> float:
        p.setFont(_mono_font(8.0, QFont.Weight.Bold))
        tw = p.fontMetrics().horizontalAdvance(txt) + 14
        th = p.fontMetrics().height() + 6
        r = QRectF(x, y, tw, th)
        p.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(r, th / 2.0, th / 2.0)
        p.setPen(fg)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, txt)
        return tw

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.fillRect(self.rect(), QColor("#06070a"))

        if self._pm.isNull():
            p.setPen(QColor("#64748b"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Chọn một ảnh để duyệt chi tiết AI")
            return

        sc = self._fit_scale() * self._zoom
        dw, dh = self._pm.width() * sc, self._pm.height() * sc
        cx = self.width() * 0.5 + self._pan.x()
        cy = self.height() * 0.5 + self._pan.y()
        x0, y0 = cx - dw * 0.5, cy - dh * 0.5
        disp_pm = self._active_pm()
        p.drawPixmap(QRectF(x0, y0, dw, dh), disp_pm, QRectF(disp_pm.rect()))

        # Draw ALL Detected Faces + Left/Right Eyes + Irises + Mouth Contours!
        if self._show_overlay and self._faces:
            for fd in self._faces:
                fx, fy, fw, fh = fd.box_norm
                fr = QRectF(x0 + fx * dw, y0 + fy * dh, fw * dw, fh * dh)

                is_safe_gaze = (fd.is_looking_down or fd.is_looking_at_center)
                is_safe_pose = fd.is_intentional_eye_pose
                if not fd.is_primary_subject:
                    f_col = QColor(148, 163, 184, 155)
                    pen_f = QPen(f_col, 1.4, Qt.PenStyle.DashLine)
                elif is_safe_pose:
                    f_col = QColor("#a78bfa")
                    pen_f = QPen(f_col, 2.0)
                elif is_safe_gaze and (fd.is_closed or fd.is_half_open):
                    f_col = QColor("#38bdf8")
                    pen_f = QPen(f_col, 1.9)
                elif fd.is_closed or fd.is_open_talking:
                    f_col = QColor("#ef4444")
                    pen_f = QPen(f_col, 2.0)
                elif fd.is_half_open or fd.is_awkward_smile or fd.is_one_eye_wink:
                    f_col = QColor("#f59e0b")
                    pen_f = QPen(f_col, 2.0)
                else:
                    f_col = QColor("#22c55e")
                    pen_f = QPen(f_col, 1.8)

                p.setPen(pen_f)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(fr, 4.0, 4.0)

                # Eye contours (478-pt polygon if available, else eye box!)
                if is_safe_pose:
                    eye_col = QColor("#c4b5fd")
                elif is_safe_gaze:
                    eye_col = QColor("#38bdf8")
                elif fd.is_closed:
                    eye_col = QColor("#ef4444")
                elif fd.is_half_open or fd.is_one_eye_wink:
                    eye_col = QColor("#f59e0b")
                else:
                    eye_col = QColor("#38bdf8")
                p.setPen(QPen(eye_col, 1.5))
                if fd.eye_l_poly and fd.eye_r_poly:
                    for poly in (fd.eye_l_poly, fd.eye_r_poly):
                        qpoly = QPolygonF([QPointF(x0 + px * dw, y0 + py * dh) for (px, py) in poly])
                        p.drawPolygon(qpoly)
                else:
                    for eb in (fd.eye_l_norm, fd.eye_r_norm):
                        if eb[2] > eb[0] and eb[3] > eb[1]:
                            p.drawRect(QRectF(x0 + eb[0] * dw, y0 + eb[1] * dh, (eb[2] - eb[0]) * dw, (eb[3] - eb[1]) * dh))

                # Iris dots
                if fd.iris_norm:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QBrush(QColor("#fde047")))
                    for ix, iy in fd.iris_norm:
                        p.drawEllipse(QPointF(x0 + ix * dw, y0 + iy * dh), 2.3, 2.3)

                # Mouth contour (478-pt polygon if available, else mouth box!)
                m_col = QColor("#ef4444") if fd.is_open_talking else (QColor("#f59e0b") if fd.is_awkward_smile else QColor("#4ade80"))
                p.setPen(QPen(m_col, 1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                if fd.mouth_poly:
                    mpoly = QPolygonF([QPointF(x0 + px * dw, y0 + py * dh) for (px, py) in fd.mouth_poly])
                    p.drawPolygon(mpoly)
                elif fd.mouth_norm[2] > fd.mouth_norm[0] and fd.mouth_norm[3] > fd.mouth_norm[1]:
                    mb = fd.mouth_norm
                    p.drawRect(QRectF(x0 + mb[0] * dw, y0 + mb[1] * dh, (mb[2] - mb[0]) * dw, (mb[3] - mb[1]) * dh))

                # Compact floating tag above each face
                tag = f"#{fd.index}"
                if not fd.is_primary_subject:
                    tag += " Nền"
                elif fd.is_intentional_eye_pose:
                    tag += " Tạo dáng" + (" nháy" if fd.is_one_eye_wink else "")
                elif (fd.is_looking_at_center or fd.is_looking_down) and (fd.is_closed or fd.is_half_open):
                    tag += " Nhìn giữa" if fd.is_looking_at_center else " Nhìn xuống"
                elif fd.is_closed:
                    tag += " Nhắm mắt"
                elif fd.is_one_eye_wink:
                    tag += " Mở-Nhắm"
                elif fd.is_half_open:
                    tag += " Mắt hé"
                elif fd.is_open_talking:
                    tag += " Mở miệng"
                elif fd.is_awkward_smile:
                    tag += " Cười lệch"
                p.setFont(QFont("Segoe UI", 7.8, QFont.Weight.Bold))
                tw = p.fontMetrics().horizontalAdvance(tag) + 10
                pill = QRectF(fr.left(), max(6.0, fr.top() - 19.0), tw, 17.0)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(f_col))
                p.drawRoundedRect(pill, 4.0, 4.0)
                p.setPen(QColor("#ffffff"))
                p.drawText(pill, Qt.AlignmentFlag.AlignCenter, tag)

        # Top-left HQ RAW & Focus Peaking HUD badges
        tx, ty = 12.0, 12.0
        if self._hq_badge:
            tx += self._draw_pill(p, tx, ty, self._hq_badge, QColor(6, 78, 59, 228), QColor("#a7f3d0")) + 6
        if self._hq_loading:
            tx += self._draw_pill(p, tx, ty, "Đang tải RAW Chất lượng cao...", QColor(120, 53, 15, 228), QColor("#fde68a")) + 6
        if self._focus_peaking:
            self._draw_pill(p, tx, ty, "VIỀN NÉT (K)", QColor(20, 83, 45, 232), QColor("#86efac"))

        # Bottom-left Zoom & Hint HUD
        bot_y = self.height() - 34.0
        lx = 12.0
        lx += self._draw_pill(p, lx, bot_y, f"Zoom {int(round(sc * 100)):3d}%", QColor(13, 16, 23, 228), QColor("#cbd5e1")) + 6
        if self._faces:
            n_prim = sum(1 for fd in self._faces if fd.is_primary_subject)
            self._draw_pill(p, lx, bot_y, f"Quét {len(self._faces)} mặt ({n_prim} chủ thể) · Lăn chuột Zoom", QColor(15, 23, 42, 220), QColor("#7dd3fc"))

    def wheelEvent(self, event):
        if self._pm.isNull():
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.24 if delta > 0 else (1.0 / 1.24)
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
                self.need_hq_raw.emit()
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        self.setFocus()
        if event.button() == Qt.MouseButton.MiddleButton:
            self.toggle_zoom(event.position())
            return
        if event.button() == Qt.MouseButton.LeftButton and self._zoom > 1.03:
            self._panning = True
            self._last_pos = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._panning:
            self._pan += event.position() - self._last_pos
            self._last_pos = event.position()
            self.update()
        elif self._zoom > 1.03:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._panning = False
        self.setCursor(Qt.CursorShape.OpenHandCursor if self._zoom > 1.03 else Qt.CursorShape.ArrowCursor)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.toggle_zoom(event.position())
        super().mouseDoubleClickEvent(event)


# ---------------------------------------------------------------------------
# Main AI Photo Studio Culling Workspace Widget (v4.1)
# ---------------------------------------------------------------------------

class AICullWorkspace(QWidget):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.learner = ase.StudioAILearner()
        self.preset_mgr = ase.CullPresetManager()
        self._worker: Optional[StudioCullWorker] = None

        self.results: List[ase.PhotoCullResult] = []
        self.groups: List[ase.CullGroup] = []
        self.summary: Dict[str, Any] = {}
        self._review_filter: str = "all"
        self._filtered_positions: List[int] = []  # positions in self.results matching active filter
        self._current_detail_pos: int = 0
        self._last_overview_mode: int = 0         # 0 = Lưới ảnh, 1 = Nhóm trùng
        self._grid_thumb_size: int = int(main_win.settings.get("thumb_size", 196))
        self._det_hq_mode: bool = False
        self._det_auto_hq_active: bool = False
        self._det_peaking_mode: bool = False
        self._applying_preset: bool = False
        self._last_undo_pairs: List[Tuple[str, str]] = []
        self._card_map: Dict[int, GroupPhotoCard] = {}

        self._build_ui()
        self._refresh_presets_combo()
        self._lock_no_focus()
        self._refresh_dashboard()
        self._refresh_stats_page()

    def _lock_no_focus(self):
        for cls in (QPushButton, QComboBox, QCheckBox, QScrollArea, QSplitter, QFrame, QLabel):
            for w in self.findChildren(cls):
                w.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def sync_folder_from_main(self):
        if self.main_win.current_folder:
            self.txt_folder.setText(self.main_win.current_folder)
            n = len(self.main_win.items)
            self.lbl_folder_count.setText(f"Đã nạp {n} ảnh (RAW + JPG) trong thư mục hiện tại — sẵn sàng lọc AI.")
        self._refresh_dashboard()
        self._refresh_stats_page()

    def _build_ui(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Left Sub-Navigation Rail (Scrollable, Pro Card Groups, Zero Bottom AI Clutter!) ----
        nav_wrap = QFrame()
        nav_wrap.setObjectName("LeftSidebar")
        nav_wrap.setFixedWidth(218)
        nwl = QVBoxLayout(nav_wrap)
        nwl.setContentsMargins(0, 0, 0, 0)
        nwl.setSpacing(0)

        nav_sc = FitWidthScrollArea()
        nav_host = QWidget()
        nav_host.setStyleSheet("background: transparent;")
        nl = QVBoxLayout(nav_host)
        nl.setContentsMargins(9, 10, 9, 12)
        nl.setSpacing(8)

        # Prominent Home button right at VERY TOP
        b_back_grid = QPushButton("  Về Lưới Ảnh Chính")
        b_back_grid.setIcon(make_icon("home", "#38bdf8", 16))
        b_back_grid.setIconSize(QSize(16, 16))
        b_back_grid.setFixedHeight(34)
        b_back_grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b_back_grid.setStyleSheet(
            "QPushButton { background-color: #151c2a; border: 1px solid #2b3852; border-radius: 8px; "
            "color: #f8fafc; font-weight: 800; font-size: 11.4px; text-align: left; padding-left: 10px; }"
            "QPushButton:hover { background-color: #1d283d; border-color: #38bdf8; color: #ffffff; }"
        )
        b_back_grid.clicked.connect(lambda: self.main_win.switch_main_workspace(0))
        nl.addWidget(b_back_grid)

        # Navigation Tabs
        nav_card = QFrame()
        nav_card.setObjectName("SideGroupCard")
        ncl = QVBoxLayout(nav_card)
        ncl.setContentsMargins(6, 7, 6, 7)
        ncl.setSpacing(3)
        l_sec = QLabel("LỌC ẢNH AI STUDIO")
        l_sec.setObjectName("SectionTitle")
        l_sec.setStyleSheet("padding: 0 4px 2px 4px; background: transparent;")
        ncl.addWidget(l_sec)

        self.nav_grp = QButtonGroup(self)
        nav_defs = [
            ("sliders", "Bảng điều khiển",   "#38bdf8", 0),
            ("loupe",   "Duyệt ảnh AI",      "#a78bfa", 1),
            ("peak",    "Thống kê & Học AI", "#4ade80", 2),
        ]
        self.nav_btns: List[QPushButton] = []
        for ic, txt, col, idx in nav_defs:
            b = QPushButton("  " + txt)
            b.setIcon(make_icon(ic, col, 15))
            b.setIconSize(QSize(15, 15))
            b.setProperty("navTab", True)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            if idx == 0:
                b.setChecked(True)
            self.nav_grp.addButton(b, idx)
            self.nav_btns.append(b)
            b.clicked.connect(lambda checked=False, i=idx: self.switch_tab(i))
            ncl.addWidget(b)
        nl.addWidget(nav_card)

        # Card 1: Tiêu chí quét AI (High-contrast checkboxes + easy-click hover rows!)
        crit_card = QFrame()
        crit_card.setObjectName("SideGroupCard")
        cl1 = QVBoxLayout(crit_card)
        cl1.setContentsMargins(7, 8, 7, 8)
        cl1.setSpacing(2)
        l_cfg = QLabel("TIÊU CHÍ LỌC AI")
        l_cfg.setObjectName("SectionTitle")
        l_cfg.setStyleSheet("padding: 0 4px 3px 4px; background: transparent;")
        cl1.addWidget(l_cfg)

        self.chk_dup = QCheckBox("Gom ảnh trùng / liên tiếp")
        self.chk_dup.setChecked(True)
        self.chk_blink = QCheckBox("Quét mắt (nhắm / mắt hé)")
        self.chk_blink.setChecked(True)
        self.chk_mouth = QCheckBox("Quét miệng (nói / lệch)")
        self.chk_mouth.setChecked(True)
        self.chk_blur = QCheckBox("Lọc ảnh mờ / mất nét")
        self.chk_blur.setChecked(True)
        self.chk_exp = QCheckBox("Lọc thiếu sáng / cháy")
        self.chk_exp.setChecked(True)
        self.chk_cast = QCheckBox("Lọc ám màu / sai WB")
        self.chk_cast.setChecked(False)
        for ck in (self.chk_dup, self.chk_blink, self.chk_mouth, self.chk_blur, self.chk_exp, self.chk_cast):
            ck.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            ck.toggled.connect(self._recompute_decisions_live)
            cl1.addWidget(ck)
        nl.addWidget(crit_card)

        # Card 2: Dáng & Chủ thể
        pose_card = QFrame()
        pose_card.setObjectName("SideGroupCard")
        cl2 = QVBoxLayout(pose_card)
        cl2.setContentsMargins(7, 8, 7, 8)
        cl2.setSpacing(2)
        l_pose = QLabel("DÁNG & CHỦ THỂ")
        l_pose.setObjectName("SectionTitle")
        l_pose.setStyleSheet("padding: 0 4px 3px 4px; background: transparent;")
        cl2.addWidget(l_pose)

        self.chk_smart_pose = QCheckBox("Tách Check-in / Đơn–Đôi")
        self.chk_smart_pose.setChecked(True)
        self.chk_smart_pose.setToolTip("Ảnh Check-in (>=3 người): soi kỹ mắt, miệng, cắt đầu. Ảnh Đơn/Đôi dâu rể: giữ dáng tự nhiên.")
        self.chk_pose_eyes = QCheckBox("Giữ dáng nhắm/hé cười")
        self.chk_pose_eyes.setChecked(True)
        self.chk_pose_eyes.setToolTip("Ảnh đơn/đôi dâu rể: giữ ảnh tạo dáng nhắm mắt, mắt hé hoặc nháy mắt khi miệng cười đẹp.")
        self.chk_look_down = QCheckBox("Chống nhầm nhìn xuống")
        self.chk_look_down.setChecked(True)
        self.chk_look_down.setToolTip("Không báo nhắm mắt oan khi mọi người cúi đầu hoặc nhìn vào nhân vật ở giữa.")
        for ck in (self.chk_smart_pose, self.chk_pose_eyes, self.chk_look_down):
            ck.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            ck.toggled.connect(self._recompute_decisions_live)
            cl2.addWidget(ck)
        nl.addWidget(pose_card)

        # Card 3: Độ nhạy & Preset bộ lọc
        pre_card = QFrame()
        pre_card.setObjectName("SideGroupCard")
        cl3 = QVBoxLayout(pre_card)
        cl3.setContentsMargins(8, 8, 8, 9)
        cl3.setSpacing(6)

        l_s = QLabel("ĐỘ NHẠY LỌC AI")
        l_s.setObjectName("SectionTitle")
        cl3.addWidget(l_s)

        self.cmb_sens = QComboBox()
        self.cmb_sens.addItem("Thấp (Giữ tối đa)", "low")
        self.cmb_sens.addItem("Vừa (Khuyên dùng)", "medium")
        self.cmb_sens.addItem("Cao (Lọc kỹ nhất)", "high")
        self.cmb_sens.setCurrentIndex(1)
        self.cmb_sens.currentIndexChanged.connect(self._recompute_decisions_live)
        cl3.addWidget(self.cmb_sens)

        l_pre = QLabel("PRESET BỘ LỌC")
        l_pre.setObjectName("SectionTitle")
        l_pre.setStyleSheet("padding-top: 3px; background: transparent;")
        cl3.addWidget(l_pre)

        self.cmb_preset = QComboBox()
        self.cmb_preset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cmb_preset.currentIndexChanged.connect(self._on_preset_selected)
        cl3.addWidget(self.cmb_preset)

        pre_btns = QHBoxLayout()
        pre_btns.setSpacing(5)
        self.btn_save_preset = QPushButton("+ Lưu preset")
        self.btn_save_preset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_save_preset.setStyleSheet("padding: 4px 6px; font-size: 10.6px; font-weight: 700; color: #7dd3fc;")
        self.btn_save_preset.setToolTip("Lưu các tích chọn lọc hiện tại thành preset riêng dùng lại nhanh")
        self.btn_save_preset.clicked.connect(self._save_current_filter_preset)

        self.btn_del_preset = QPushButton("✕")
        self.btn_del_preset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_del_preset.setFixedWidth(28)
        self.btn_del_preset.setStyleSheet("padding: 4px 4px; font-size: 10.6px; color: #f87171;")
        self.btn_del_preset.setToolTip("Xóa preset cá nhân đang chọn")
        self.btn_del_preset.clicked.connect(self._delete_selected_filter_preset)
        pre_btns.addWidget(self.btn_save_preset, 1)
        pre_btns.addWidget(self.btn_del_preset)
        cl3.addLayout(pre_btns)
        nl.addWidget(pre_card)

        nl.addStretch()
        nav_sc.setWidget(nav_host)
        nwl.addWidget(nav_sc, 1)
        root.addWidget(nav_wrap)

        # ---- Right Content Stack ----
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_dashboard_page())
        self.stack.addWidget(self._build_review_page())
        self.stack.addWidget(self._build_stats_page())
        root.addWidget(self.stack, 1)

    def switch_tab(self, idx: int):
        self.stack.setCurrentIndex(idx)
        if 0 <= idx < len(self.nav_btns):
            self.nav_btns[idx].setChecked(True)
        if idx == 1:
            QTimer.singleShot(0, self.restore_focus)
        elif idx == 2:
            self._refresh_stats_page()
        elif idx == 0:
            self._refresh_dashboard()

    # ------------------------------------------------------------------
    # Page 0: Dashboard
    # ------------------------------------------------------------------

    def _build_dashboard_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 22, 28, 20)
        lay.setSpacing(16)

        hdr = QLabel("Bảng điều khiển — Lọc Ảnh AI Studio v6.0")
        hdr.setStyleSheet('font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 19px; font-weight: 800;')
        lay.addWidget(hdr)

        # ONNX Pro Recommendation Banner (only shown if < 4/4 models downloaded)
        self.onnx_prompt_card = QFrame()
        self.onnx_prompt_card.setStyleSheet(
            "QFrame { background-color: rgba(245, 158, 11, 0.12); border: 1px solid rgba(245, 158, 11, 0.45); border-radius: 10px; }"
        )
        opl = QHBoxLayout(self.onnx_prompt_card)
        opl.setContentsMargins(14, 10, 14, 10)
        self.lbl_onnx_prompt = QLabel(
            "Khuyến nghị: Tải đủ 4 Model AI Local (~8.9 MB) gồm YuNet + MediaPipe 478 điểm Mặt/Mắt/Miệng + EyeGuard CNN (98.6%) + MobileNetV3 để nhận diện chuẩn xác nhất!"
        )
        self.lbl_onnx_prompt.setWordWrap(True)
        self.lbl_onnx_prompt.setStyleSheet("color: #fde68a; font-size: 11.5px; font-weight: 700; border: none; background: transparent;")
        b_op_dl = QPushButton(" Tải ngay (~8.9 MB)")
        b_op_dl.setIcon(make_icon("download", "#090c10", 14))
        b_op_dl.setObjectName("GoldBtn")
        b_op_dl.clicked.connect(self._open_models_dialog)
        opl.addWidget(self.lbl_onnx_prompt, 1)
        opl.addWidget(b_op_dl)
        lay.addWidget(self.onnx_prompt_card)

        hero = QFrame()
        hero.setObjectName("PanelCard")
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(28, 24, 28, 22)
        hl.setSpacing(11)

        ic_f = QLabel()
        ic_f.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ic_f.setPixmap(make_icon("folder", "#facc15", 34).pixmap(34, 34))
        hl.addWidget(ic_f)

        t1 = QLabel("Chọn thư mục buổi chụp")
        t1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t1.setStyleSheet("font-size: 15px; font-weight: 800; border: none; background: transparent;")
        hl.addWidget(t1)

        t2 = QLabel("Quét toàn bộ khuôn mặt (tới 24 người/ảnh), mắt (mở / mắt hé / nhắm), miệng (cười đẹp / cười lệch / nói), hướng nhìn & gom nhóm ảnh trùng.")
        t2.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t2.setWordWrap(True)
        t2.setStyleSheet("color: #94a3b8; font-size: 11.5px; border: none; background: transparent;")
        hl.addWidget(t2)

        row_in = QHBoxLayout()
        row_in.setSpacing(8)
        self.txt_folder = QLineEdit()
        self.txt_folder.setFixedHeight(36)
        self.txt_folder.setPlaceholderText(r"Ví dụ: G:\RAW\2026\Tháng 12\12.12 Bích Phượng Vũ...")
        b_br = QPushButton(" Duyệt...")
        b_br.setFixedHeight(36)
        b_br.setIcon(make_icon("folder", "#7dd3fc", 15))
        b_br.clicked.connect(self._browse_folder)

        self.btn_start_cull = QPushButton(" Bắt đầu chọn ảnh")
        self.btn_start_cull.setFixedHeight(36)
        self.btn_start_cull.setIcon(make_icon("sparkle", "#ffffff", 15))
        self.btn_start_cull.setObjectName("AnalyzeBtn")
        self.btn_start_cull.clicked.connect(self.start_ai_scan)

        row_in.addWidget(self.txt_folder, 1)
        row_in.addWidget(b_br)
        row_in.addWidget(self.btn_start_cull)
        hl.addLayout(row_in)

        self.lbl_folder_count = QLabel("")
        self.lbl_folder_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_folder_count.setStyleSheet("color: #38bdf8; font-size: 11.5px; font-weight: 600; border: none; background: transparent;")
        hl.addWidget(self.lbl_folder_count)
        lay.addWidget(hero)

        self.sess_card = QFrame()
        self.sess_card.setObjectName("PanelCard")
        sl = QVBoxLayout(self.sess_card)
        sl.setContentsMargins(16, 14, 16, 14)
        sl.setSpacing(8)

        sr_top = QHBoxLayout()
        self.lbl_sess_title = QLabel("Phiên làm việc hiện tại: Chưa quét bộ ảnh nào")
        self.lbl_sess_title.setStyleSheet("font-size: 13px; font-weight: 800; border: none; background: transparent;")
        self.btn_cancel_scan = QPushButton("Dừng quét")
        self.btn_cancel_scan.setObjectName("DangerBtn")
        self.btn_cancel_scan.setVisible(False)
        self.btn_cancel_scan.clicked.connect(self.cancel_ai_scan)

        self.btn_open_review = QPushButton(" Duyệt ảnh →")
        self.btn_open_review.setObjectName("GoldBtn")
        self.btn_open_review.setVisible(False)
        self.btn_open_review.clicked.connect(lambda: self.switch_tab(1))

        sr_top.addWidget(self.lbl_sess_title, 1)
        sr_top.addWidget(self.btn_cancel_scan)
        sr_top.addWidget(self.btn_open_review)
        sl.addLayout(sr_top)

        self.pbar_scan = QProgressBar()
        self.pbar_scan.setVisible(False)
        self.pbar_scan.setFixedHeight(20)
        sl.addWidget(self.pbar_scan)

        self.lbl_sess_meta = QLabel("Chọn thư mục và bấm [Bắt đầu chọn ảnh] để AI chấm điểm 7 tiêu chí & quét toàn bộ Mặt/Mắt/Miệng.")
        self.lbl_sess_meta.setFont(_mono_font(8.2, QFont.Weight.Normal))
        self.lbl_sess_meta.setStyleSheet("color: #94a3b8; border: none; background: transparent;")
        sl.addWidget(self.lbl_sess_meta)
        lay.addWidget(self.sess_card)

        l_rec = QLabel("PHIÊN LỌC GẦN ĐÂY")
        l_rec.setObjectName("SectionTitle")
        lay.addWidget(l_rec)

        self.rec_sessions_box = QVBoxLayout()
        self.rec_sessions_box.setSpacing(6)
        lay.addLayout(self.rec_sessions_box)
        lay.addStretch()
        return page

    def _refresh_dashboard(self):
        rdy, tot = aic.count_ready_models()
        ort = aic.is_onnxruntime_available()
        all_ok = (rdy == tot and ort)
        self.onnx_prompt_card.setVisible(not all_ok)
        self.main_win.refresh_ai_models_pill()

        while self.rec_sessions_box.count():
            it = self.rec_sessions_box.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

        sessions = self.learner.data.get("sessions", [])[:5]
        if not sessions:
            lb = QLabel("Chưa có phiên nào được lưu.")
            lb.setStyleSheet("color: #64748b; font-size: 11.5px;")
            self.rec_sessions_box.addWidget(lb)
            return

        for s in sessions:
            row = QFrame()
            row.setObjectName("PanelCard")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 8, 12, 8)
            t_nm = QLabel(f"{s.get('folder_name', '')}   ·   {s.get('date_str', '')}")
            t_nm.setStyleSheet("font-weight: 700; font-size: 12px; border: none; background: transparent;")
            t_st = QLabel(
                f"Tổng {s.get('total', 0)}  ·  Giữ {s.get('keep', 0)}  ·  Loại {s.get('reject', 0)}  ·  Điểm TB {s.get('avg_score', 0.0)}"
            )
            t_st.setFont(_mono_font(8.0, QFont.Weight.DemiBold))
            t_st.setStyleSheet("color: #94a3b8; border: none; background: transparent;")
            b_open = QPushButton("Mở thư mục")
            b_open.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            fp = str(s.get("folder", ""))
            b_open.clicked.connect(lambda checked=False, p=fp: self._open_folder_and_ready(p))
            rl.addWidget(t_nm, 1)
            rl.addWidget(t_st)
            rl.addWidget(b_open)
            self.rec_sessions_box.addWidget(row)

    def _open_folder_and_ready(self, folder: str):
        if folder and os.path.isdir(folder):
            self.txt_folder.setText(folder)
            self.main_win.load_folder(folder)
            self.lbl_folder_count.setText(f"Đã nạp {len(self.main_win.items)} ảnh trong thư mục — bấm [Bắt đầu chọn ảnh].")

    def _browse_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục buổi chụp (RAW / JPG)", self.txt_folder.text().strip() or self.main_win.current_folder)
        if d:
            self._open_folder_and_ready(d)

    # ------------------------------------------------------------------
    # Page 1: Review (Grouped Board + 3-Column Detail Inspector)
    # ------------------------------------------------------------------

    def _build_review_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ---- Row 1: View Switcher + Compact Summary + Direct Lightroom / Export JPG / Approve ----
        bar1 = QFrame()
        bar1.setObjectName("TopToolbar")
        bar1.setFixedHeight(44)
        b1 = QHBoxLayout(bar1)
        b1.setContentsMargins(10, 6, 10, 6)
        b1.setSpacing(6)

        sw_box = QFrame()
        sw_box.setStyleSheet("background-color: rgba(128,128,128,0.14); border-radius: 7px;")
        swl = QHBoxLayout(sw_box)
        swl.setContentsMargins(2, 2, 2, 2)
        swl.setSpacing(2)
        self.btn_mode_grid = QPushButton("Lưới ảnh")
        self.btn_mode_groups = QPushButton("Nhóm trùng")
        self.btn_mode_detail = QPushButton("Duyệt chi tiết")
        self.view_mode_grp = QButtonGroup(self)
        for idx_v, bv in enumerate((self.btn_mode_grid, self.btn_mode_groups, self.btn_mode_detail)):
            bv.setProperty("segPill", True)
            bv.setCheckable(True)
            self.view_mode_grp.addButton(bv, idx_v)
            bv.clicked.connect(lambda checked=False, iv=idx_v: self._switch_review_mode(iv))
            swl.addWidget(bv)
        self.btn_mode_grid.setChecked(True)
        b1.addWidget(sw_box)

        self.lbl_rev_summary = QLabel("Chưa có kết quả lọc AI")
        self.lbl_rev_summary.setFont(_mono_font(8.0, QFont.Weight.Bold))
        self.lbl_rev_summary.setStyleSheet("color: #cbd5e1; background: transparent;")
        b1.addWidget(self.lbl_rev_summary)
        b1.addStretch()

        self.btn_undo_rej = QPushButton("Hoàn tác")
        self.btn_undo_rej.setFixedHeight(30)
        self.btn_undo_rej.setVisible(False)
        self.btn_undo_rej.clicked.connect(self._undo_rejected_move)
        b1.addWidget(self.btn_undo_rej)

        self.btn_open_lr = QPushButton(" Mở Lightroom ▾")
        self.btn_open_lr.setObjectName("LrBtn")
        self.btn_open_lr.setIcon(make_icon("lightroom", "#31a8ff", 16))
        self.btn_open_lr.setFixedHeight(30)
        self.btn_open_lr.setEnabled(False)
        self.btn_open_lr.setToolTip("Mở thẳng ảnh đang chọn hoặc toàn bộ ảnh ✓ Giữ sang Lightroom / Photoshop (Ctrl+E)")
        self.btn_open_lr.clicked.connect(self._show_lightroom_dropdown)
        b1.addWidget(self.btn_open_lr)

        self.btn_export_kept = QPushButton(" Xuất JPG ▾")
        self.btn_export_kept.setIcon(make_icon("export", "#090c10", 14))
        self.btn_export_kept.setObjectName("GoldBtn")
        self.btn_export_kept.setFixedHeight(30)
        self.btn_export_kept.setEnabled(False)
        self.btn_export_kept.setToolTip("Xuất JPG Siêu Nét cho ảnh đang chọn hoặc toàn bộ ảnh ✓ Giữ")
        self.btn_export_kept.clicked.connect(self._show_export_jpg_dropdown)
        b1.addWidget(self.btn_export_kept)

        self.btn_approve = QPushButton(" Approve (0)")
        self.btn_approve.setIcon(make_icon("check", "#ffffff", 14))
        self.btn_approve.setObjectName("AnalyzeBtn")
        self.btn_approve.setFixedHeight(30)
        self.btn_approve.setEnabled(False)
        self.btn_approve.setToolTip("Chuyển an toàn các ảnh bị loại sang thư mục con Rejected")
        self.btn_approve.clicked.connect(self._approve_move_rejected)
        b1.addWidget(self.btn_approve)

        lay.addWidget(bar1)

        # ---- Row 2: Filter Pills + 1-Click Select All + Live Selection Counter + Card Size Slider ----
        bar2 = QFrame()
        bar2.setObjectName("FilterBar")
        bar2.setFixedHeight(38)
        b2 = QHBoxLayout(bar2)
        b2.setContentsMargins(10, 4, 10, 4)
        b2.setSpacing(7)

        flt_box = QFrame()
        flt_box.setStyleSheet("background-color: rgba(128,128,128,0.12); border-radius: 7px;")
        fl = QHBoxLayout(flt_box)
        fl.setContentsMargins(2, 2, 2, 2)
        fl.setSpacing(2)
        self.flt_grp = QButtonGroup(self)
        self.flt_btns: Dict[str, QPushButton] = {}
        for key, label in (("all", "Tất cả"), ("keep", "✓ Giữ"), ("reject", "✕ Loại"), ("dup", "Nhóm trùng")):
            bf = QPushButton(label)
            bf.setProperty("segPill", True)
            bf.setCheckable(True)
            if key == "all":
                bf.setChecked(True)
            self.flt_grp.addButton(bf)
            self.flt_btns[key] = bf
            bf.clicked.connect(lambda checked=False, k=key: self._set_review_filter(k))
            fl.addWidget(bf)
        b2.addWidget(flt_box)

        self.btn_select_all = QPushButton(" Chọn tất cả")
        self.btn_select_all.setIcon(make_icon("select_all", "#7dd3fc", 14))
        self.btn_select_all.setFixedHeight(27)
        self.btn_select_all.setStyleSheet("padding: 2px 9px; font-size: 11px;")
        self.btn_select_all.setToolTip("Chọn toàn bộ ảnh đang hiển thị trên lưới (Ctrl+A) để mở Lightroom hoặc xuất JPG hàng loạt")
        self.btn_select_all.clicked.connect(self.select_all_in_grid)
        b2.addWidget(self.btn_select_all)

        self.lbl_sel_count = QLabel("Ctrl+A chọn hết · G Giữ · X Loại · Ctrl+E Lightroom")
        self.lbl_sel_count.setFont(_mono_font(7.6, QFont.Weight.DemiBold))
        self.lbl_sel_count.setStyleSheet("color: #64748b; background: transparent;")
        b2.addWidget(self.lbl_sel_count)
        b2.addStretch()

        self.grid_size_wrap = QWidget()
        self.grid_size_wrap.setStyleSheet("background: transparent;")
        gsl = QHBoxLayout(self.grid_size_wrap)
        gsl.setContentsMargins(2, 0, 2, 0)
        gsl.setSpacing(5)
        lbl_sz = QLabel("Cỡ ô")
        lbl_sz.setStyleSheet("color: #94a3b8; font-size: 10.5px; font-weight: 600;")
        self.sld_grid_size = QSlider(Qt.Orientation.Horizontal)
        self.sld_grid_size.setRange(148, 270)
        self.sld_grid_size.setValue(max(148, min(270, self._grid_thumb_size)))
        self.sld_grid_size.setFixedWidth(84)
        self.sld_grid_size.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sld_grid_size.setToolTip("Điều chỉnh kích thước ô ảnh trên lưới")
        self.sld_grid_size.valueChanged.connect(self._on_grid_size_changed)
        gsl.addWidget(lbl_sz)
        gsl.addWidget(self.sld_grid_size)
        b2.addWidget(self.grid_size_wrap)

        lay.addWidget(bar2)

        # 0 = Lưới ảnh (Full-width Contact Sheet) | 1 = Nhóm trùng | 2 = Duyệt chi tiết
        self.review_stack = QStackedWidget()
        self.review_stack.addWidget(self._build_grid_contact_view())
        self.review_stack.addWidget(self._build_grouped_board_view())
        self.review_stack.addWidget(self._build_detail_inspector_view())
        lay.addWidget(self.review_stack, 1)
        return page

    def _build_grid_contact_view(self) -> QWidget:
        wrap = QWidget()
        vl = QVBoxLayout(wrap)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)

        self.grid_view = QListWidget()
        self.grid_view.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid_view.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid_view.setMovement(QListWidget.Movement.Static)
        self.grid_view.setSpacing(6)
        self.grid_view.setUniformItemSizes(True)
        self.grid_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.grid_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid_view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.grid_delegate = AICullCardDelegate(self, self.grid_view)
        self.grid_view.setItemDelegate(self.grid_delegate)
        self.grid_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid_view.customContextMenuRequested.connect(self._show_grid_context_menu)
        self.grid_view.currentRowChanged.connect(self._on_grid_current_row_changed)
        self.grid_view.itemSelectionChanged.connect(self._on_grid_selection_changed)
        self.grid_view.itemDoubleClicked.connect(self._on_grid_item_double_clicked)
        self.grid_view.viewport().installEventFilter(self)

        vl.addWidget(self.grid_view, 1)
        return wrap

    def _build_grouped_board_view(self) -> QWidget:
        self.board_scroll = QScrollArea()
        self.board_scroll.setWidgetResizable(True)
        self.board_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.board_host = QWidget()
        self.board_lay = QVBoxLayout(self.board_host)
        self.board_lay.setContentsMargins(14, 12, 14, 16)
        self.board_lay.setSpacing(10)
        self.board_scroll.setWidget(self.board_host)
        return self.board_scroll

    def _build_detail_inspector_view(self) -> QWidget:
        w = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)

        left_sc = FitWidthScrollArea()
        left_sc.setFixedWidth(148)
        left_sc.setStyleSheet("border-right: 1px solid #202532;")
        self.det_nav_host = QWidget()
        self.det_nav_lay = QVBoxLayout(self.det_nav_host)
        self.det_nav_lay.setContentsMargins(6, 8, 6, 8)
        self.det_nav_lay.setSpacing(3)
        left_sc.setWidget(self.det_nav_host)
        hl.addWidget(left_sc)

        center = QWidget()
        center.setMinimumWidth(260)
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        cbar = QFrame()
        cbar.setObjectName("FilterBar")
        cbar.setFixedHeight(40)
        cbl = QHBoxLayout(cbar)
        cbl.setContentsMargins(8, 5, 8, 5)
        cbl.setSpacing(4)
        self.lbl_det_file = QLabel("—")
        self.lbl_det_file.setFont(_mono_font(8.2, QFont.Weight.Bold))
        self.lbl_det_file.setMinimumWidth(48)
        self.lbl_det_file.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.btn_det_hq = QPushButton(" HQ RAW (H)")
        self.btn_det_hq.setIcon(make_icon("hq_raw", "#facc15", 14))
        self.btn_det_hq.setCheckable(True)
        self.btn_det_hq.setFixedHeight(28)
        self.btn_det_hq.setStyleSheet("padding: 2px 7px; font-size: 11px;")
        self.btn_det_hq.setToolTip("Bật để luôn giải mã RAW Full-Res 100% (tự động bật HQ RAW khi bạn zoom vào ảnh!) [Phím H]")
        self.btn_det_hq.toggled.connect(self._on_det_hq_toggled)

        self.btn_det_peaking = QPushButton(" Viền nét (K)")
        self.btn_det_peaking.setIcon(make_icon("peak", "#86efac", 13))
        self.btn_det_peaking.setCheckable(True)
        self.btn_det_peaking.setFixedHeight(28)
        self.btn_det_peaking.setStyleSheet("padding: 2px 7px; font-size: 11px;")
        self.btn_det_peaking.setToolTip("Bật/tắt viền xanh Focus Peaking báo vùng nét căng (Phím K)")
        self.btn_det_peaking.toggled.connect(self._on_det_peaking_toggled)

        self.btn_det_overlay = QPushButton("Khung (F)")
        self.btn_det_overlay.setCheckable(True)
        self.btn_det_overlay.setChecked(True)
        self.btn_det_overlay.setFixedHeight(28)
        self.btn_det_overlay.setStyleSheet("padding: 2px 7px; font-size: 11px;")
        self.btn_det_overlay.setToolTip("Bật/tắt khung Mặt·Mắt·Miệng (Phím F)")
        self.btn_det_overlay.toggled.connect(lambda ch: self.det_canvas.set_show_overlay(ch))

        b_zm = QPushButton("1:1")
        b_zm.setFixedHeight(28)
        b_zm.setStyleSheet("padding: 2px 7px; font-size: 11px;")
        b_zm.setToolTip("Phóng to 1:1 & tự động bật HQ RAW (Phím Z)")
        b_zm.clicked.connect(lambda: self.det_canvas.toggle_zoom())

        b_prev = QPushButton("←")
        b_prev.setFixedSize(28, 28)
        b_prev.setToolTip("Ảnh trước (←)")
        b_prev.clicked.connect(lambda: self._step_detail(-1))

        b_next = QPushButton("→")
        b_next.setFixedSize(28, 28)
        b_next.setToolTip("Ảnh sau (→)")
        b_next.clicked.connect(lambda: self._step_detail(1))

        cbl.addWidget(self.lbl_det_file, 1)
        cbl.addWidget(self.btn_det_hq)
        cbl.addWidget(self.btn_det_peaking)
        cbl.addWidget(self.btn_det_overlay)
        cbl.addWidget(b_zm)
        cbl.addWidget(b_prev)
        cbl.addWidget(b_next)
        cl.addWidget(cbar)

        self.det_canvas = CullDetailCanvas()
        self.det_canvas.request_step.connect(self._step_detail)
        self.det_canvas.need_hq_raw.connect(self._request_auto_hq_for_detail)
        cl.addWidget(self.det_canvas, 1)
        hl.addWidget(center, 1)

        # FitWidthScrollArea guarantees ZERO right-edge clipping at ANY DPI or window size!
        right_sc = FitWidthScrollArea()
        right_sc.setFixedWidth(318)
        right_sc.setStyleSheet("border-left: 1px solid #202532;")

        r_host = QWidget()
        rl = QVBoxLayout(r_host)
        rl.setContentsMargins(10, 10, 12, 14)
        rl.setSpacing(8)

        dec_row = QHBoxLayout()
        dec_row.setSpacing(6)
        self.btn_det_keep = QPushButton("✓  Giữ (G)")
        self.btn_det_keep.setFixedHeight(34)
        self.btn_det_keep.clicked.connect(lambda: self._set_detail_decision(True))

        self.btn_det_rej = QPushButton("✕  Loại (X)")
        self.btn_det_rej.setFixedHeight(34)
        self.btn_det_rej.clicked.connect(lambda: self._set_detail_decision(False))
        dec_row.addWidget(self.btn_det_keep, 1)
        dec_row.addWidget(self.btn_det_rej, 1)
        rl.addLayout(dec_row)

        b_det_lr = QPushButton(" Mở ảnh này bằng Lightroom (Ctrl+E)")
        b_det_lr.setObjectName("LrBtn")
        b_det_lr.setIcon(make_icon("lightroom", "#31a8ff", 15))
        b_det_lr.setFixedHeight(29)
        b_det_lr.setStyleSheet("font-size: 11px; font-weight: 700;")
        b_det_lr.clicked.connect(lambda: self.main_win.open_in_external_editor(photoshop=False))
        rl.addWidget(b_det_lr)

        self.lbl_det_scene = QLabel("Ngữ cảnh: —")
        self.lbl_det_scene.setWordWrap(True)
        self.lbl_det_scene.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_det_scene.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.14); border: 1px solid rgba(56, 189, 248, 0.40); "
            "color: #7dd3fc; border-radius: 6px; padding: 4px 6px; font-weight: 800; font-size: 10.6px;"
        )
        rl.addWidget(self.lbl_det_scene)

        sc_card = QFrame()
        sc_card.setObjectName("PanelCard")
        scl = QVBoxLayout(sc_card)
        scl.setContentsMargins(9, 8, 9, 8)
        scl.setSpacing(4)

        tot_row = QHBoxLayout()
        l_tot_t = QLabel("ĐIỂM TỔNG:")
        l_tot_t.setObjectName("SectionTitle")
        self.lbl_det_total = QLabel("--")
        self.lbl_det_total.setMinimumWidth(44)
        self.lbl_det_total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_det_total.setFont(_mono_font(12.2, QFont.Weight.Bold))
        self.lbl_det_total.setStyleSheet("color: #facc15; background: transparent; border: none;")
        tot_row.addWidget(l_tot_t)
        tot_row.addStretch()
        tot_row.addWidget(self.lbl_det_total)
        scl.addLayout(tot_row)

        self.bar_sharp = ScoreBarRow("Độ nét")
        self.bar_light = ScoreBarRow("Ánh sáng")
        self.bar_color = ScoreBarRow("Màu sắc")
        self.bar_clean = ScoreBarRow("Độ sạch")
        self.bar_dr    = ScoreBarRow("Dynamic")
        self.bar_face  = ScoreBarRow("Khuôn mặt")
        self.bar_comp  = ScoreBarRow("Bố cục")
        for br in (self.bar_sharp, self.bar_light, self.bar_color, self.bar_clean, self.bar_dr, self.bar_face, self.bar_comp):
            scl.addWidget(br)
        rl.addWidget(sc_card)

        r_hdr_row = QHBoxLayout()
        l_r_hdr = QLabel("LÝ DO ĐÁNH GIÁ AI")
        l_r_hdr.setObjectName("SectionTitle")
        l_r_hint = QLabel("✎ Dạy AI")
        l_r_hint.setStyleSheet("color: #facc15; font-size: 9.8px; font-weight: 800; background: transparent;")
        r_hdr_row.addWidget(l_r_hdr)
        r_hdr_row.addStretch()
        r_hdr_row.addWidget(l_r_hint)
        rl.addLayout(r_hdr_row)

        self.reason_card = ClickableTeachCard()
        self.reason_card.setToolTip("Bấm vào đây để nhập lý do bằng tay dạy AI (khoảnh khắc không thể loại, cần giữ, cần loại...)")
        self.reason_card.clicked.connect(self._open_teach_photo_dialog)
        rcl_in = QVBoxLayout(self.reason_card)
        rcl_in.setContentsMargins(9, 7, 9, 7)
        rcl_in.setSpacing(3)
        self.lbl_det_reason = QLabel("—")
        self.lbl_det_reason.setWordWrap(True)
        self.lbl_det_reason.setStyleSheet("font-weight: 700; font-size: 11px; border: none; background: transparent;")
        rcl_in.addWidget(self.lbl_det_reason)
        rl.addWidget(self.reason_card)

        f_hdr_row = QHBoxLayout()
        self.lbl_det_face_hdr = QLabel("KHUÔN MẶT (0)")
        self.lbl_det_face_hdr.setObjectName("SectionTitle")
        l_f_hint = QLabel("✎ Dạy / Xóa")
        l_f_hint.setStyleSheet("color: #7dd3fc; font-size: 9.6px; font-weight: 700; background: transparent;")
        f_hdr_row.addWidget(self.lbl_det_face_hdr)
        f_hdr_row.addStretch()
        f_hdr_row.addWidget(l_f_hint)
        rl.addLayout(f_hdr_row)

        self.faces_list_box = QVBoxLayout()
        self.faces_list_box.setSpacing(5)
        rl.addLayout(self.faces_list_box)

        l_ex_hdr = QLabel("THÔNG SỐ EXIF")
        l_ex_hdr.setObjectName("SectionTitle")
        rl.addWidget(l_ex_hdr)

        self.lbl_det_exif = QLabel("—")
        self.lbl_det_exif.setWordWrap(True)
        self.lbl_det_exif.setFont(_mono_font(7.5, QFont.Weight.Normal))
        self.lbl_det_exif.setStyleSheet("color: #94a3b8; line-height: 1.5;")
        rl.addWidget(self.lbl_det_exif)

        rl.addStretch()
        right_sc.setWidget(r_host)
        hl.addWidget(right_sc)
        return w

    # ------------------------------------------------------------------
    # Page 2: Thống kê & AI học từ studio
    # ------------------------------------------------------------------

    def _build_stats_page(self) -> QWidget:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)

        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(26, 20, 26, 24)
        lay.setSpacing(16)

        hdr = QLabel("Thống kê & AI học từ studio")
        hdr.setStyleSheet('font-family: "Segoe UI Variable Display", "Segoe UI"; font-size: 19px; font-weight: 800;')
        lay.addWidget(hdr)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_vals: Dict[str, QLabel] = {}
        kpi_defs = [
            ("sessions", "Phiên đã lọc",      "#e2e8f0"),
            ("total",    "Tổng ảnh đã xử lý", "#38bdf8"),
            ("keep",     "Ảnh giữ",           "#4ade80"),
            ("reject",   "Ảnh loại",          "#f87171"),
            ("keep_pct", "Tỷ lệ giữ",         "#facc15"),
            ("avg",      "Điểm trung bình",   "#a78bfa"),
            ("feedback", "Mẫu học AI",        "#34d399"),
        ]
        for k, title, col in kpi_defs:
            c = QFrame()
            c.setObjectName("PanelCard")
            cl = QVBoxLayout(c)
            cl.setContentsMargins(12, 10, 12, 10)
            cl.setSpacing(3)
            lv = QLabel("0")
            lv.setFont(_mono_font(16.0, QFont.Weight.Bold))
            lv.setStyleSheet(f"color: {col}; border: none; background: transparent;")
            lt = QLabel(title)
            lt.setStyleSheet("color: #94a3b8; font-size: 10.5px; font-weight: 600; border: none; background: transparent;")
            cl.addWidget(lv)
            cl.addWidget(lt)
            kpi_row.addWidget(c, 1)
            self._kpi_vals[k] = lv
        lay.addLayout(kpi_row)

        rc_card = QFrame()
        rc_card.setObjectName("PanelCard")
        rcl = QVBoxLayout(rc_card)
        rcl.setContentsMargins(16, 14, 16, 14)
        rcl.setSpacing(8)
        lr_t = QLabel("Lý do loại ảnh")
        lr_t.setStyleSheet("font-size: 14px; font-weight: 800; border: none; background: transparent;")
        rcl.addWidget(lr_t)
        self.reasons_chart_lay = QVBoxLayout()
        self.reasons_chart_lay.setSpacing(5)
        rcl.addLayout(self.reasons_chart_lay)
        lay.addWidget(rc_card)

        tr_card = QFrame()
        tr_card.setObjectName("PanelCard")
        trl = QVBoxLayout(tr_card)
        trl.setContentsMargins(16, 14, 16, 14)
        trl.setSpacing(8)

        lt_ai = QLabel("AI học từ studio")
        lt_ai.setStyleSheet("font-size: 14px; font-weight: 800; color: #c4b5fd; border: none; background: transparent;")
        self.lbl_train_status = QLabel("Chưa huấn luyện mô hình riêng — hãy duyệt và sửa nhãn vài ảnh rồi bấm huấn luyện.")
        self.lbl_train_status.setStyleSheet("color: #94a3b8; font-size: 11.5px; border: none; background: transparent;")
        trl.addWidget(lt_ai)
        trl.addWidget(self.lbl_train_status)

        tr_bot = QHBoxLayout()
        self.btn_train_now = QPushButton(" Huấn luyện lại ngay")
        self.btn_train_now.setIcon(make_icon("sparkle", "#ffffff", 15))
        self.btn_train_now.setObjectName("AnalyzeBtn")
        self.btn_train_now.setFixedHeight(34)
        self.btn_train_now.clicked.connect(self._train_studio_ai)

        b_bk_now = QPushButton(" Sao lưu AI ngay")
        b_bk_now.setIcon(make_icon("backup", "#38bdf8", 15))
        b_bk_now.setFixedHeight(34)
        b_bk_now.clicked.connect(self._manual_backup_ai_memory)

        b_bk_open = QPushButton(" Mở thư mục CNT_Pick_AI_Memory")
        b_bk_open.setIcon(make_icon("folder_filled", "#facc15", 15))
        b_bk_open.setFixedHeight(34)
        b_bk_open.clicked.connect(lambda: dlgs.open_in_explorer(self.learner.portable_dir))

        self.lbl_train_msg = QLabel("")
        self.lbl_train_msg.setStyleSheet("color: #4ade80; font-weight: 700; font-size: 11.5px; border: none; background: transparent;")
        tr_bot.addWidget(self.btn_train_now)
        tr_bot.addWidget(b_bk_now)
        tr_bot.addWidget(b_bk_open)
        tr_bot.addSpacing(6)
        tr_bot.addWidget(self.lbl_train_msg, 1)
        trl.addLayout(tr_bot)

        lbl_bk_path = QLabel(f"✓ Tự động đồng bộ & sao lưu khi cập nhật app tại:  {self.learner.portable_dir}")
        lbl_bk_path.setWordWrap(True)
        lbl_bk_path.setFont(_mono_font(7.6, QFont.Weight.Normal))
        lbl_bk_path.setStyleSheet("color: #7dd3fc; border: none; background: transparent;")
        trl.addWidget(lbl_bk_path)
        lay.addWidget(tr_card)

        # Taught Knowledge & Hand-Typed Notes History Card
        notes_card = QFrame()
        notes_card.setObjectName("PanelCard")
        ncl = QVBoxLayout(notes_card)
        ncl.setContentsMargins(16, 14, 16, 14)
        ncl.setSpacing(8)
        nh_row = QHBoxLayout()
        l_nh = QLabel("Kiến thức & Lý do đã dạy AI (Ghi nhớ cho các bộ ảnh sau)")
        l_nh.setStyleSheet("font-size: 14px; font-weight: 800; color: #fde047; border: none; background: transparent;")
        self.lbl_mem_counts = QLabel("")
        self.lbl_mem_counts.setFont(_mono_font(8.0, QFont.Weight.Bold))
        self.lbl_mem_counts.setStyleSheet("color: #7dd3fc; border: none; background: transparent;")
        nh_row.addWidget(l_nh, 1)
        nh_row.addWidget(self.lbl_mem_counts)
        ncl.addLayout(nh_row)
        self.teach_notes_lay = QVBoxLayout()
        self.teach_notes_lay.setSpacing(5)
        ncl.addLayout(self.teach_notes_lay)
        lay.addWidget(notes_card)

        lay.addStretch()
        sc.setWidget(page)
        return sc

    def _refresh_stats_page(self):
        st = self.learner.get_aggregate_stats()
        self._kpi_vals["sessions"].setText(str(st["sessions_count"]))
        self._kpi_vals["total"].setText(f"{st['total_photos']:,}")
        self._kpi_vals["keep"].setText(f"{st['total_keep']:,}")
        self._kpi_vals["reject"].setText(f"{st['total_reject']:,}")
        self._kpi_vals["keep_pct"].setText(f"{st['keep_rate_pct']:.0f}%")
        self._kpi_vals["avg"].setText(f"{st['avg_score']:.1f}")
        self._kpi_vals["feedback"].setText(f"{st['feedback_count']:,}")

        while self.reasons_chart_lay.count():
            it = self.reasons_chart_lay.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

        rc_list = st["reason_counts"]
        if not rc_list:
            lb = QLabel("Chưa có dữ liệu thống kê — hãy chạy lọc AI cho một thư mục ảnh trước.")
            lb.setStyleSheet("color: #64748b; font-size: 11.5px; border: none; background: transparent;")
            self.reasons_chart_lay.addWidget(lb)
        else:
            max_cnt = max(1, rc_list[0][1])
            for reason_txt, cnt in rc_list[:18]:
                row_w = QWidget()
                row_w.setStyleSheet("background: transparent;")
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(0, 1, 0, 1)
                rl.setSpacing(10)

                l_r = QLabel(reason_txt)
                l_r.setFixedWidth(310)
                l_r.setStyleSheet("color: #e2e8f0; font-size: 11.5px; background: transparent;")

                pb = QProgressBar()
                pb.setRange(0, max_cnt)
                pb.setValue(cnt)
                pb.setTextVisible(False)
                pb.setFixedHeight(8)
                pb.setStyleSheet(
                    "QProgressBar { background-color: #181c26; border: none; border-radius: 4px; height: 8px; }"
                    "QProgressBar::chunk { background-color: #ef4444; border-radius: 4px; }"
                )

                l_c = QLabel(f"{cnt:,}")
                l_c.setFixedWidth(52)
                l_c.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                l_c.setFont(_mono_font(8.5, QFont.Weight.Bold))
                l_c.setStyleSheet("color: #f8fafc; background: transparent;")

                rl.addWidget(l_r)
                rl.addWidget(pb, 1)
                rl.addWidget(l_c)
                self.reasons_chart_lay.addWidget(row_w)

        m = st["model"]
        if m.get("version", 0) > 0:
            self.lbl_train_status.setText(
                f"Phiên bản hiện tại: v{m['version']}  ·  Huấn luyện từ {m['trained_samples']:,} mẫu "
                f"(gồm {st['override_count']} lần bạn sửa tay)  ·  Độ khớp {m['cv_accuracy']:.1f}%  ·  Lúc {m.get('trained_at', '')}"
            )
            self.lbl_train_status.setStyleSheet("color: #a7f3d0; font-size: 11.5px; font-weight: 700; border: none; background: transparent;")
        else:
            self.lbl_train_status.setText(
                f"Hiện có {st['feedback_count']} mẫu ảnh ({st['override_count']} lần bạn sửa nhãn). "
                "Sau khi lọc & chỉnh sửa theo ý mình, bấm [Huấn luyện lại ngay] để AI học đúng gu của bạn!"
            )

        if hasattr(self, "lbl_mem_counts"):
            self.lbl_mem_counts.setText(
                f"Khoảnh khắc nhớ: {st.get('moments_count', 0)}  ·  Vật thể loại trừ: {st.get('false_faces_count', 0)}"
            )
        if hasattr(self, "teach_notes_lay"):
            while self.teach_notes_lay.count():
                it_n = self.teach_notes_lay.takeAt(0)
                w_n = it_n.widget()
                if w_n:
                    w_n.deleteLater()
            notes = st.get("teach_notes", [])[:25]
            if not notes:
                lb_empty = QLabel("Chưa có ghi chú dạy AI nào — trong [Duyệt chi tiết], bấm trực tiếp vào Lý do AI hoặc từng ô Mặt #1/#2 để dạy AI!")
                lb_empty.setWordWrap(True)
                lb_empty.setStyleSheet("color: #64748b; font-size: 11.5px; border: none; background: transparent;")
                self.teach_notes_lay.addWidget(lb_empty)
            else:
                tag_labels = {
                    "unrejectable_moment": ("★ KHOẢNH KHẮC", "#eab308", "#090c10"),
                    "not_a_face":          ("✕ VẬT THỂ",     "#3b82f6", "#ffffff"),
                    "face_keep_pose":      ("✓ DÁNG ĐẸP",    "#16a34a", "#ffffff"),
                    "keep_override":       ("✓ GIỮ",         "#16a34a", "#ffffff"),
                    "reject_override":     ("✕ LOẠI",        "#dc2626", "#ffffff"),
                    "face_reject":         ("✕ LỖI MẶT",     "#dc2626", "#ffffff"),
                }
                for nt in notes:
                    rw = QFrame()
                    rw.setStyleSheet("QFrame { background-color: #131722; border: 1px solid #242b3d; border-radius: 6px; }")
                    rhl = QHBoxLayout(rw)
                    rhl.setContentsMargins(9, 6, 8, 6)
                    rhl.setSpacing(8)
                    t_txt, t_bg, t_fg = tag_labels.get(str(nt.get("tag", "")), ("DẠY AI", "#475569", "#ffffff"))
                    b_pill = QLabel(t_txt)
                    b_pill.setStyleSheet(
                        f"background-color: {t_bg}; color: {t_fg}; border-radius: 4px; padding: 2px 6px; font-size: 9.5px; font-weight: 800; border: none;"
                    )
                    fn_s = str(nt.get("filename", ""))
                    note_s = str(nt.get("note", "")) or "(Không ghi chú thêm)"
                    dt_s = str(nt.get("date_str", ""))
                    l_info = QLabel(f"<b>{fn_s}</b>  —  {note_s}  <span style='color:#64748b'>({dt_s})</span>")
                    l_info.setWordWrap(True)
                    l_info.setStyleSheet("color: #e2e8f0; font-size: 11px; border: none; background: transparent;")
                    b_rm = QPushButton("✕")
                    b_rm.setFixedSize(24, 22)
                    b_rm.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    b_rm.setStyleSheet("color: #f87171; border: none; background: transparent; font-weight: 800;")
                    nid = str(nt.get("id", ""))
                    b_rm.clicked.connect(lambda checked=False, i_d=nid: self._delete_teach_note(i_d))
                    rhl.addWidget(b_pill)
                    rhl.addWidget(l_info, 1)
                    rhl.addWidget(b_rm)
                    self.teach_notes_lay.addWidget(rw)

    def _train_studio_ai(self):
        ok, msg, _ = self.learner.train_now()
        self.lbl_train_msg.setText(("✓ " if ok else "⚠ ") + msg)
        self.lbl_train_msg.setStyleSheet(f"color: {'#4ade80' if ok else '#fbbf24'}; font-weight: 700; font-size: 11.5px; border: none; background: transparent;")
        self._refresh_stats_page()
        if ok and self.results:
            self._recompute_decisions_live()

    def _manual_backup_ai_memory(self):
        self.learner.save()
        snap = self.learner.create_backup_snapshot(label="manual")
        self.lbl_train_msg.setText(f"✓ Đã sao lưu trí nhớ AI: {os.path.basename(snap)}")
        self.lbl_train_msg.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 11.5px; border: none; background: transparent;")

    # ------------------------------------------------------------------
    # AI Scan Execution & Live Threshold Re-Evaluation
    # ------------------------------------------------------------------

    def _open_models_dialog(self):
        self.main_win.open_ai_models_dialog()
        self._refresh_dashboard()

    def start_ai_scan(self):
        folder = self.txt_folder.text().strip() or self.main_win.current_folder
        if not folder or not os.path.isdir(folder):
            QMessageBox.information(self, "Chọn thư mục", "Hãy bấm [Duyệt...] để chọn thư mục chứa ảnh cần lọc AI.")
            return

        if os.path.normcase(os.path.abspath(folder)) != os.path.normcase(os.path.abspath(self.main_win.current_folder or "")):
            self.main_win.load_folder(folder)

        if not self.main_win.items:
            QMessageBox.warning(self, "Thư mục trống", "Không tìm thấy ảnh RAW/JPG nào trong thư mục này.")
            return

        if self._worker and self._worker.isRunning():
            return

        self.results.clear()
        self.groups.clear()
        self.btn_start_cull.setEnabled(False)
        self.btn_cancel_scan.setVisible(True)
        self.btn_open_review.setVisible(False)
        self.pbar_scan.setVisible(True)
        self.pbar_scan.setMaximum(len(self.main_win.items))
        self.pbar_scan.setValue(0)
        self.lbl_sess_title.setText(f"Đang quét Mặt · Mắt · Miệng AI: {folder}")

        n_threads = max(2, min(6, (os.cpu_count() or 4) // 2))
        self._worker = StudioCullWorker(self.main_win.items, learner=self.learner, max_workers=n_threads)
        self._worker.progress.connect(self._on_scan_progress)
        self._worker.finished_cull.connect(self._on_scan_finished)
        self._worker.start()

    def cancel_ai_scan(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()

    def _on_scan_progress(self, done: int, total: int, fname: str, fps: float):
        self.pbar_scan.setValue(done)
        eta = (total - done) / max(0.1, fps)
        self.pbar_scan.setFormat(f"Đã lọc {done}/{total} ({int(done*100/max(1,total))}%) — {fps:.1f} ảnh/giây")
        self.lbl_sess_meta.setText(f"Đang quét: {fname}  ·  Còn khoảng {eta:.0f} giây")

    def _on_scan_finished(self, cancelled: bool, results: List[ase.PhotoCullResult], err_cnt: int):
        self.btn_start_cull.setEnabled(True)
        self.btn_cancel_scan.setVisible(False)
        self.pbar_scan.setVisible(False)

        self.results = sorted(results, key=lambda r: r.item_idx)
        if not self.results:
            self.lbl_sess_title.setText("Không có ảnh nào được phân tích.")
            return

        self._recompute_decisions_live()
        self.learner.record_session_and_feedback(self.main_win.current_folder, self.results, self.summary)
        self._refresh_dashboard()
        self._refresh_stats_page()

        s = self.summary
        eng_str = self.results[0].ai_engines if self.results else "AI"
        st_lbl = "Đã dừng sớm" if cancelled else "Hoàn tất"
        self.lbl_sess_title.setText(f"✓ {st_lbl}: {os.path.basename(self.main_win.current_folder)}")
        self.lbl_sess_meta.setText(
            f"Tổng {s['total']} ảnh  ·  ✓ Giữ {s['keep']} ({s['keep_pct']:.0f}%)  ·  ✕ Loại {s['reject']}  ·  "
            f"Nhóm trùng: {s['dup_groups']}  ·  Điểm TB: {s['avg_score']}  ·  Engine: {eng_str}"
            + (f"  ·  Lỗi đọc: {err_cnt}" if err_cnt else "")
        )
        self.btn_open_review.setVisible(True)
        if not cancelled:
            self.switch_tab(1)

    def _recompute_decisions_live(self):
        if self._applying_preset or not self.results:
            return
        self.groups, self.summary = ase.apply_studio_cull_decisions(
            self.results,
            sensitivity=str(self.cmb_sens.currentData() or "medium"),
            check_dup=self.chk_dup.isChecked(),
            check_blink=self.chk_blink.isChecked(),
            check_mouth=self.chk_mouth.isChecked(),
            check_blur=self.chk_blur.isChecked(),
            check_exposure=self.chk_exp.isChecked(),
            check_color_cast=self.chk_cast.isChecked(),
            smart_pose_mode=self.chk_smart_pose.isChecked(),
            allow_pose_closed_eyes=self.chk_pose_eyes.isChecked(),
            ignore_looking_down=self.chk_look_down.isChecked(),
            learner=self.learner,
        )
        self._sync_results_back_to_main_items()
        self._rebuild_review_views()

    def _sync_one_result_to_main(self, r: ase.PhotoCullResult):
        items = self.main_win.items
        if 0 <= r.item_idx < len(items):
            it = items[r.item_idx]
            it.ai_analyzed = True
            it.ai_decision_keep = bool(r.decision_keep)
            it.ai_reason_vi = r.reason_vi
            it.sharpness_score = r.sharpness
            it.face_count = len(r.faces)
            it.dup_group_id = r.group_id
            it.is_best_in_group = r.is_best_in_group
            it.is_dup_discard = (r.group_id >= 0 and not r.is_best_in_group)
            it.is_blink = any(fd.is_closed and (not fd.is_intentional_eye_pose) and (not fd.is_looking_down) and (not fd.is_looking_at_center) for fd in r.faces if fd.is_primary_subject)
            it.is_blurry = ("mờ" in r.reason_vi.lower())
            it.exposure_issue = "dark" if "thiếu sáng" in r.reason_vi.lower() else ("over" if "cháy sáng" in r.reason_vi.lower() else "")

    def _sync_results_back_to_main_items(self):
        for r in self.results:
            self._sync_one_result_to_main(r)
        self.main_win.refresh_all_views()

    # ------------------------------------------------------------------
    # Filter Presets Manager (Built-in + User Custom Presets)
    # ------------------------------------------------------------------

    def _refresh_presets_combo(self, select_id: Optional[str] = None):
        if not hasattr(self, "cmb_preset"):
            return
        all_p = self.preset_mgr.list_all()
        cur_data = select_id or self.cmb_preset.currentData()
        self.cmb_preset.blockSignals(True)
        self.cmb_preset.clear()
        sel_idx = 0
        for idx_p, pre in enumerate(all_p):
            prefix = "" if pre.get("builtin") else "★ "
            self.cmb_preset.addItem(prefix + str(pre.get("name", "Preset")), pre.get("id"))
            if cur_data and pre.get("id") == cur_data:
                sel_idx = idx_p
        self.cmb_preset.setCurrentIndex(sel_idx)
        self.cmb_preset.blockSignals(False)
        self._update_preset_delete_btn()

    def _update_preset_delete_btn(self):
        pid = str(self.cmb_preset.currentData() or "")
        is_user = bool(pid and not pid.startswith("sys_"))
        self.btn_del_preset.setEnabled(is_user)

    def _on_preset_selected(self, idx: int):
        pid = str(self.cmb_preset.currentData() or "")
        self._update_preset_delete_btn()
        if not pid:
            return
        match = next((p for p in self.preset_mgr.list_all() if p.get("id") == pid), None)
        if not match:
            return
        self._applying_preset = True
        try:
            self.chk_dup.setChecked(bool(match.get("dup", True)))
            self.chk_blink.setChecked(bool(match.get("blink", True)))
            self.chk_mouth.setChecked(bool(match.get("mouth", True)))
            self.chk_blur.setChecked(bool(match.get("blur", True)))
            self.chk_exp.setChecked(bool(match.get("exp", False)))
            self.chk_cast.setChecked(bool(match.get("cast", False)))
            self.chk_smart_pose.setChecked(bool(match.get("smart_pose", True)))
            self.chk_pose_eyes.setChecked(bool(match.get("pose_eyes", True)))
            self.chk_look_down.setChecked(bool(match.get("look_down", True)))
            s_idx = self.cmb_sens.findData(str(match.get("sensitivity", "medium")))
            if s_idx >= 0:
                self.cmb_sens.setCurrentIndex(s_idx)
        finally:
            self._applying_preset = False
        self._recompute_decisions_live()

    def _save_current_filter_preset(self):
        name, ok = QInputDialog.getText(
            self,
            "Lưu Preset Bộ Lọc AI",
            "Đặt tên cho bộ lọc bạn hay dùng (ví dụ: Cưới Gia Tiên, Tiệc Tối, Phóng Sự Nhanh):",
        )
        if not ok or not name.strip():
            QTimer.singleShot(0, self.restore_focus)
            return
        cfg = {
            "dup": self.chk_dup.isChecked(),
            "blink": self.chk_blink.isChecked(),
            "mouth": self.chk_mouth.isChecked(),
            "blur": self.chk_blur.isChecked(),
            "exp": self.chk_exp.isChecked(),
            "cast": self.chk_cast.isChecked(),
            "smart_pose": self.chk_smart_pose.isChecked(),
            "pose_eyes": self.chk_pose_eyes.isChecked(),
            "look_down": self.chk_look_down.isChecked(),
            "sensitivity": str(self.cmb_sens.currentData() or "medium"),
        }
        entry = self.preset_mgr.save_preset(name.strip(), cfg)
        self._refresh_presets_combo(select_id=entry["id"])
        QTimer.singleShot(0, self.restore_focus)

    def _delete_selected_filter_preset(self):
        pid = str(self.cmb_preset.currentData() or "")
        if not pid or pid.startswith("sys_"):
            return
        self.preset_mgr.delete_preset(pid)
        self._refresh_presets_combo(select_id="sys_wedding")
        QTimer.singleShot(0, self.restore_focus)

    # ------------------------------------------------------------------
    # Review Contact Sheet Grid, Nhóm trùng & Duyệt chi tiết
    # ------------------------------------------------------------------

    def on_thumb_updated(self):
        if hasattr(self, "grid_view") and self.grid_view.isVisible():
            self.grid_view.viewport().update()

    def _request_auto_hq_for_detail(self):
        """Auto-enables Full-Res HQ RAW on zoom in Detail Inspector even when HQ toggle button is OFF!"""
        if self.stack.currentIndex() != 1 or self.review_stack.currentIndex() != 2:
            return
        if not (0 <= self._current_detail_pos < len(self.results)):
            return
        r = self.results[self._current_detail_pos]
        if not (0 <= r.item_idx < len(self.main_win.items)):
            return
        self._det_auto_hq_active = True
        item_obj = self.main_win.items[r.item_idx]
        _, cm, sharp, contrast, _ = self.main_win._cur_raw_decode_params()
        hq_cm = "camera_match" if cm == "embedded" else cm
        cached_hq = self.main_win.raw_decoder.get_cached(item_obj.primary_path, "full_raw", hq_cm)
        if cached_hq is not None:
            qi = cached_hq[0]
            lbl_p = "★ HQ RAW" if self._det_hq_mode else "★ Tự động HQ RAW"
            self.det_canvas.set_photo(
                QPixmap.fromImage(qi), r.faces, reset_view=False, qimg=qi,
                hq_badge=f"{lbl_p} ({qi.width()}×{qi.height()})",
                hq_loading=False,
            )
            return
        self.det_canvas._hq_loading = True
        self.det_canvas.update()
        self.main_win.raw_decoder.request(
            item_obj, "full_raw", hq_cm, priority=0,
            sharpen=sharp, contrast=contrast, prefer_jpg=False,
        )

    def on_hq_raw_ready(self, path: str, tier: str, cm: str, qi: QImage, label: str, ms: float):
        """Upgrades Duyệt chi tiết seamlessly to Full-Res Real RAW (manual HQ toggle OR auto-HQ on zoom!)."""
        if self.stack.currentIndex() != 1 or self.review_stack.currentIndex() != 2:
            return
        if not (self._det_hq_mode or self._det_auto_hq_active):
            return
        if not (0 <= self._current_detail_pos < len(self.results)):
            return
        r = self.results[self._current_detail_pos]
        if r.primary_path != path:
            return
        if tier == "full_raw":
            lbl_p = "★ HQ RAW" if self._det_hq_mode else "★ Tự động HQ RAW"
            self.det_canvas.set_photo(
                QPixmap.fromImage(qi), r.faces, reset_view=False, qimg=qi,
                hq_badge=f"{lbl_p} ({qi.width()}×{qi.height()}) · {ms:.0f}ms",
                hq_loading=False,
            )

    def sync_manual_override_from_main(self, indices: List[int], keep: bool):
        """Syncs manual Keep/Reject changes made in the Main Grid back into AI Studio & AI Learner!"""
        if not self.results:
            return
        idx_set = set(indices)
        changed = False
        for r in self.results:
            if r.item_idx in idx_set:
                r.decision_keep = bool(keep)
                r.user_overridden = True
                r.reason_vi = "Bạn chọn Giữ từ Lưới chính" if keep else "Bạn chọn Loại từ Lưới chính"
                self.learner.record_single_override(r)
                if r.item_idx in self._card_map:
                    self._card_map[r.item_idx].refresh_state()
                changed = True
        if changed:
            if hasattr(self, "grid_view"):
                self.grid_view.viewport().update()
            self._update_review_counters_only()

    def restore_focus(self):
        if self.stack.currentIndex() == 1:
            idx = self.review_stack.currentIndex()
            if idx == 0 and hasattr(self, "grid_view"):
                self.grid_view.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            if idx == 2 and hasattr(self, "det_canvas"):
                self.det_canvas.setFocus(Qt.FocusReason.OtherFocusReason)
                return
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _switch_review_mode(self, idx: int):
        idx = max(0, min(2, int(idx)))
        self.review_stack.setCurrentIndex(idx)
        self.btn_mode_grid.setChecked(idx == 0)
        self.btn_mode_groups.setChecked(idx == 1)
        self.btn_mode_detail.setChecked(idx == 2)
        self.grid_size_wrap.setVisible(idx == 0)
        if idx in (0, 1):
            self._last_overview_mode = idx
            if idx == 0:
                self._sync_grid_selection_to_pos(self._current_detail_pos)
                self.grid_view.setFocus(Qt.FocusReason.OtherFocusReason)
        elif idx == 2:
            self._render_detail_at_pos(self._current_detail_pos, reset_view=True)
            self.det_canvas.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_grid_size_changed(self, val: int):
        self._grid_thumb_size = int(val)
        self.grid_view.doItemsLayout()
        self.grid_view.viewport().update()

    def _on_det_hq_toggled(self, on: bool):
        self._det_hq_mode = bool(on)
        if self.review_stack.currentIndex() == 2 and 0 <= self._current_detail_pos < len(self.results):
            self._render_detail_at_pos(self._current_detail_pos, reset_view=False)

    def _on_det_peaking_toggled(self, on: bool):
        self._det_peaking_mode = bool(on)
        self.det_canvas.set_focus_peaking(on)

    def eventFilter(self, obj, event):
        if hasattr(self, "grid_view") and obj is self.grid_view.viewport():
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                pos_pt = event.position().toPoint()
                idx = self.grid_view.indexAt(pos_pt)
                if idx.isValid():
                    vr = self.grid_view.visualRect(idx)
                    if self.grid_delegate.toggle_btn_rect_in(vr).contains(pos_pt):
                        r_pos = idx.data(ROLE_CULL_POS)
                        if isinstance(r_pos, int) and 0 <= r_pos < len(self.results):
                            self._toggle_item_decision(self.results[r_pos].item_idx)
                            return True
        return super().eventFilter(obj, event)

    def _get_selected_grid_positions(self) -> List[int]:
        if not hasattr(self, "grid_view"):
            return []
        rows = sorted({i.row() for i in self.grid_view.selectedIndexes()})
        out = []
        for r in rows:
            it = self.grid_view.item(r)
            if it is not None:
                p = it.data(ROLE_CULL_POS)
                if isinstance(p, int) and 0 <= p < len(self.results):
                    out.append(p)
        if not out:
            cur = self.grid_view.currentItem()
            if cur is not None:
                p = cur.data(ROLE_CULL_POS)
                if isinstance(p, int) and 0 <= p < len(self.results):
                    out.append(p)
        return out

    def select_all_in_grid(self):
        if not hasattr(self, "grid_view") or not self.results:
            return
        if self.stack.currentIndex() != 1:
            return
        if self.review_stack.currentIndex() != 0:
            self._switch_review_mode(0)
        self.grid_view.setFocus(Qt.FocusReason.OtherFocusReason)
        self.grid_view.selectAll()
        self._on_grid_selection_changed()

    def clear_selection_in_grid(self):
        if hasattr(self, "grid_view"):
            self.grid_view.clearSelection()
            self._on_grid_selection_changed()

    def get_selected_item_indices(self) -> List[int]:
        """Returns selected main_win.items indices from AI Studio (Lưới ảnh selection or current Detail photo)."""
        if not self.results:
            return []
        if self.review_stack.currentIndex() == 0 and hasattr(self, "grid_view"):
            pos_list = self._get_selected_grid_positions()
            if pos_list:
                return [self.results[p].item_idx for p in pos_list if 0 <= p < len(self.results)]
        if 0 <= self._current_detail_pos < len(self.results):
            return [self.results[self._current_detail_pos].item_idx]
        return []

    def _on_grid_selection_changed(self):
        if not hasattr(self, "lbl_sel_count"):
            return
        n_sel = len({i.row() for i in self.grid_view.selectedIndexes()})
        if n_sel > 0:
            self.lbl_sel_count.setText(f"Đang chọn {n_sel} ảnh · G Giữ · X Loại · Ctrl+E Lightroom")
            self.lbl_sel_count.setStyleSheet("color: #38bdf8; background: transparent;")
        else:
            self.lbl_sel_count.setText("Ctrl+A chọn hết · G Giữ · X Loại · Ctrl+E Lightroom")
            self.lbl_sel_count.setStyleSheet("color: #64748b; background: transparent;")

    def _show_lightroom_dropdown(self):
        if not self.results:
            return
        sel_idx = self.get_selected_item_indices()
        kept_idx = [r.item_idx for r in self.results if r.decision_keep]
        menu = QMenu(self)
        a_sel = QAction(f"Mở ảnh đang chọn trong Lightroom ({len(sel_idx)} ảnh)   [Ctrl+E]", self)
        a_sel.setEnabled(len(sel_idx) > 0)
        a_sel.triggered.connect(lambda: self.main_win.open_in_external_editor(photoshop=False, item_indices=sel_idx))

        a_kept = QAction(f"Mở tất cả ảnh ✓ Giữ trong Lightroom ({len(kept_idx)} ảnh)", self)
        a_kept.setEnabled(len(kept_idx) > 0)
        a_kept.triggered.connect(lambda: self.main_win.open_in_external_editor(photoshop=False, item_indices=kept_idx))

        a_ps = QAction(f"Mở ảnh đang chọn trong Photoshop ({len(sel_idx)} ảnh)   [Ctrl+R]", self)
        a_ps.setEnabled(len(sel_idx) > 0)
        a_ps.triggered.connect(lambda: self.main_win.open_in_external_editor(photoshop=True, item_indices=sel_idx))

        a_cfg = QAction("Chọn đường dẫn Lightroom / Photoshop...", self)
        a_cfg.triggered.connect(self.main_win.open_settings_dialog)

        menu.addAction(a_sel)
        menu.addAction(a_kept)
        menu.addSeparator()
        menu.addAction(a_ps)
        menu.addSeparator()
        menu.addAction(a_cfg)
        menu.exec(self.btn_open_lr.mapToGlobal(QPoint(0, self.btn_open_lr.height())))
        QTimer.singleShot(0, self.restore_focus)

    def _on_grid_current_row_changed(self, row: int):
        if row < 0:
            return
        it = self.grid_view.item(row)
        if it is not None:
            p = it.data(ROLE_CULL_POS)
            if isinstance(p, int) and 0 <= p < len(self.results):
                self._current_detail_pos = p

    def _on_grid_item_double_clicked(self, item: QListWidgetItem):
        if item is None:
            return
        p = item.data(ROLE_CULL_POS)
        if isinstance(p, int) and 0 <= p < len(self.results):
            self.open_detail_for_item(self.results[p].item_idx)

    def _sync_grid_selection_to_pos(self, target_pos: int):
        if not hasattr(self, "grid_view") or self.grid_view.count() == 0:
            return
        for row in range(self.grid_view.count()):
            it = self.grid_view.item(row)
            if it is not None and it.data(ROLE_CULL_POS) == target_pos:
                self.grid_view.blockSignals(True)
                self.grid_view.clearSelection()
                self.grid_view.setCurrentRow(row)
                self.grid_view.scrollToItem(it, QAbstractItemView.ScrollHint.EnsureVisible)
                self.grid_view.blockSignals(False)
                return

    def _show_grid_context_menu(self, pt: QPoint):
        sel_pos = self._get_selected_grid_positions()
        if not sel_pos:
            return
        n = len(sel_pos)
        menu = QMenu(self)
        act_det = QAction("Xem chi tiết ảnh này (Enter / Space)", self)
        act_det.triggered.connect(lambda: self.open_detail_for_item(self.results[sel_pos[0]].item_idx))
        act_teach = QAction("✎ Dạy AI về ảnh này (Nhập lý do...)", self)
        act_teach.triggered.connect(lambda: (setattr(self, "_current_detail_pos", sel_pos[0]), self._open_teach_photo_dialog()))
        act_keep = QAction(f"✓ Đánh dấu Giữ ({n} ảnh)  [G]", self)
        act_keep.triggered.connect(lambda: self._batch_set_decision_positions(sel_pos, True))
        act_rej = QAction(f"✕ Đánh dấu Loại ({n} ảnh)  [X]", self)
        act_rej.triggered.connect(lambda: self._batch_set_decision_positions(sel_pos, False))
        sel_item_ids = [self.results[p].item_idx for p in sel_pos]
        act_lr = QAction(f"Mở bằng Lightroom / Capture One ({n} ảnh)  [Ctrl+E]", self)
        act_lr.triggered.connect(lambda: self.main_win.open_in_external_editor(photoshop=False, item_indices=sel_item_ids))
        act_ps = QAction(f"Mở bằng Photoshop Camera Raw ({n} ảnh)  [Ctrl+R]", self)
        act_ps.triggered.connect(lambda: self.main_win.open_in_external_editor(photoshop=True, item_indices=sel_item_ids))
        act_exp = QAction(f"Xuất JPG Siêu Nét ({n} ảnh)...", self)
        act_exp.triggered.connect(lambda: self._export_specific_item_indices(sel_item_ids))
        act_all = QAction("Chọn tất cả ảnh trên lưới (Ctrl+A)", self)
        act_all.triggered.connect(self.select_all_in_grid)

        menu.addAction(act_det)
        menu.addAction(act_teach)
        menu.addSeparator()
        menu.addAction(act_keep)
        menu.addAction(act_rej)
        menu.addSeparator()
        menu.addAction(act_lr)
        menu.addAction(act_ps)
        menu.addAction(act_exp)
        menu.addSeparator()
        menu.addAction(act_all)
        menu.exec(self.grid_view.viewport().mapToGlobal(pt))
        QTimer.singleShot(0, self.restore_focus)

    def _batch_set_decision_positions(self, positions: List[int], keep: bool):
        changed = False
        for pos in positions:
            if 0 <= pos < len(self.results):
                r = self.results[pos]
                if r.decision_keep != keep:
                    r.decision_keep = keep
                    r.user_overridden = True
                    if keep:
                        r.reason_vi = "Bạn đã chọn Giữ (đã ghi nhớ học AI)"
                    else:
                        if r.reason_vi.startswith("Ảnh đạt") or r.reason_vi.startswith("Ảnh đẹp") or r.reason_vi.startswith("Bạn đã"):
                            r.reason_vi = "Bạn đã chọn Loại thủ công (đã ghi nhớ học AI)"
                    self.learner.record_single_override(r)
                    self._sync_one_result_to_main(r)
                    if r.item_idx in self._card_map:
                        self._card_map[r.item_idx].refresh_state()
                    changed = True
        if changed:
            self.grid_view.viewport().update()
            self.main_win.refresh_all_views()
            self._update_review_counters_only()

    def _set_review_filter(self, key: str):
        self._review_filter = key
        self._rebuild_review_views()

    def _rebuild_review_views(self):
        s = self.summary
        if not s:
            return
        n_keep = sum(1 for r in self.results if r.decision_keep)
        n_rej = len(self.results) - n_keep
        n_dups = int(s.get("dup_groups", 0))
        self.lbl_rev_summary.setText(f"{len(self.results)} ảnh · ✓ {n_keep} · ✕ {n_rej}")
        self.flt_btns["all"].setText(f"Tất cả ({len(self.results)})")
        self.flt_btns["keep"].setText(f"✓ Giữ ({n_keep})")
        self.flt_btns["reject"].setText(f"✕ Loại ({n_rej})")
        self.flt_btns["dup"].setText(f"Nhóm trùng ({n_dups})")
        self.btn_approve.setText(f" Approve ({n_rej})")
        self.btn_approve.setEnabled(n_rej > 0)
        self.btn_export_kept.setEnabled(len(self.results) > 0)
        if hasattr(self, "btn_open_lr"):
            self.btn_open_lr.setEnabled(len(self.results) > 0)

        self._card_map.clear()
        self._filtered_positions = []
        while self.board_lay.count():
            it = self.board_lay.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

        while self.det_nav_lay.count():
            it = self.det_nav_lay.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

        avail_w = max(720, self.board_scroll.viewport().width() - 56) if hasattr(self, "board_scroll") else 1100
        dyn_cols = max(4, int(avail_w // 186))

        shown_dup_groups = 0
        for g in self.groups:
            if self._review_filter == "dup" and not g.is_duplicate_group:
                continue
            members_pos = [idx for idx in g.item_indices if 0 <= idx < len(self.results)]
            if self._review_filter == "keep":
                members_pos = [p for p in members_pos if self.results[p].decision_keep]
            elif self._review_filter == "reject":
                members_pos = [p for p in members_pos if not self.results[p].decision_keep]
            if not members_pos:
                continue

            self._filtered_positions.extend(members_pos)
            members = [self.results[p] for p in members_pos]

            g_title = f"Nhóm trùng #{g.display_num} ({len(members)})" if g.is_duplicate_group else f"Ảnh #{g.display_num}"
            any_keep = any(m.decision_keep for m in members)
            bn = QPushButton(("● " if any_keep else "✕ ") + g_title)
            bn.setProperty("sideItem", True)
            bn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            first_item_idx = members[0].item_idx
            bn.clicked.connect(lambda checked=False, ii=first_item_idx: self.open_detail_for_item(ii))
            self.det_nav_lay.addWidget(bn)

            if g.is_duplicate_group and shown_dup_groups < 160:
                g_card = QFrame()
                g_card.setObjectName("PanelCard")
                gl = QVBoxLayout(g_card)
                gl.setContentsMargins(12, 10, 12, 10)
                gl.setSpacing(8)

                title_lbl = QLabel(f"Nhóm trùng #{g.display_num} — {len(members)} ảnh chụp liên tiếp")
                title_lbl.setStyleSheet("font-weight: 800; font-size: 12px; color: #f8fafc; border: none; background: transparent;")
                gl.addWidget(title_lbl)

                grid_w = QWidget()
                grid_w.setStyleSheet("background: transparent;")
                gg = QGridLayout(grid_w)
                gg.setContentsMargins(0, 0, 0, 0)
                gg.setSpacing(8)
                gg.setAlignment(Qt.AlignmentFlag.AlignLeft)
                for pos_c, m in enumerate(members):
                    pm = self.main_win.get_thumb(m.primary_path)
                    card = GroupPhotoCard(m, pm)
                    card.clicked_inspect.connect(self.open_detail_for_item)
                    card.clicked_toggle.connect(self._toggle_item_decision)
                    self._card_map[m.item_idx] = card
                    gg.addWidget(card, pos_c // dyn_cols, pos_c % dyn_cols)
                gl.addWidget(grid_w)
                self.board_lay.addWidget(g_card)
                shown_dup_groups += 1

        if shown_dup_groups == 0:
            empty = QFrame()
            empty.setObjectName("PanelCard")
            el = QVBoxLayout(empty)
            el.setContentsMargins(24, 34, 24, 34)
            el.setSpacing(10)
            el.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_e = QLabel(
                f"Không có nhóm ảnh chụp trùng liên tiếp nào (0 nhóm).\n"
                f"Toàn bộ {len(self._filtered_positions)} ảnh đã được gom gọn thành lưới nhiều cột ở mục [Lưới ảnh]."
            )
            lbl_e.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_e.setStyleSheet("color: #94a3b8; font-size: 12.5px; border: none; background: transparent;")
            btn_go_grid = QPushButton(f"← Mở Lưới ảnh ({len(self._filtered_positions)} ảnh)")
            btn_go_grid.setObjectName("AccentBtn")
            btn_go_grid.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_go_grid.setFixedHeight(34)
            btn_go_grid.clicked.connect(lambda: self._switch_review_mode(0))
            el.addWidget(lbl_e)
            el.addWidget(btn_go_grid, 0, Qt.AlignmentFlag.AlignCenter)
            self.board_lay.addWidget(empty)

        self.board_lay.addStretch()
        self.det_nav_lay.addStretch()

        # Populate fast virtualized Contact Sheet "Lưới ảnh" with ALL filtered photos (0 blank gaps!)
        self.grid_view.blockSignals(True)
        self.grid_view.clear()
        for p in self._filtered_positions:
            r = self.results[p]
            li = QListWidgetItem()
            li.setData(ROLE_CULL_POS, p)
            li.setToolTip(f"{r.filename}  ·  Điểm: {r.total_score:.1f}\n{r.reason_vi}\n(Bấm nút ✓ Giữ / ✕ Loại để đổi nhanh • Nháy đúp xem chi tiết)")
            self.grid_view.addItem(li)
        self.grid_view.blockSignals(False)

        if self._filtered_positions:
            if self._current_detail_pos not in self._filtered_positions:
                self._current_detail_pos = self._filtered_positions[0]
            self._sync_grid_selection_to_pos(self._current_detail_pos)
            self._render_detail_at_pos(self._current_detail_pos)
        elif self.results:
            self._current_detail_pos = max(0, min(len(self.results) - 1, self._current_detail_pos))
            self._render_detail_at_pos(self._current_detail_pos)

    def _toggle_item_decision(self, item_idx: int):
        for pos, r in enumerate(self.results):
            if r.item_idx == item_idx:
                r.decision_keep = not r.decision_keep
                r.user_overridden = True
                if r.decision_keep:
                    r.reason_vi = "Bạn đã chọn Giữ (đã ghi nhớ học AI)"
                else:
                    if r.reason_vi.startswith("Ảnh đạt") or r.reason_vi.startswith("Ảnh đẹp") or r.reason_vi.startswith("Bạn đã"):
                        r.reason_vi = "Bạn đã chọn Loại thủ công (đã ghi nhớ học AI)"
                self.learner.record_single_override(r)
                self._sync_one_result_to_main(r)
                self.main_win.refresh_all_views()
                if item_idx in self._card_map:
                    self._card_map[item_idx].refresh_state()
                if hasattr(self, "grid_view"):
                    self.grid_view.viewport().update()
                if pos == self._current_detail_pos and self.review_stack.currentIndex() == 2:
                    self._render_detail_at_pos(pos, reset_view=False)
                self._update_review_counters_only()
                return

    # ------------------------------------------------------------------
    # Interactive Click-to-Teach AI (Photo Reason & Individual Face Cards!)
    # ------------------------------------------------------------------

    def _open_teach_photo_dialog(self):
        if not (0 <= self._current_detail_pos < len(self.results)):
            return
        r = self.results[self._current_detail_pos]
        dlg = TeachAIDialog(r, mode="photo", parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            QTimer.singleShot(0, self.restore_focus)
            return

        r.decision_keep = dlg.chosen_keep
        r.user_overridden = True
        r.user_tag = dlg.chosen_tag
        r.user_note = dlg.chosen_note
        if dlg.chosen_tag == "unrejectable_moment":
            r.reason_vi = f"★ Khoảnh khắc không thể loại: {dlg.chosen_note or 'Đã dạy AI giữ'}"
        elif dlg.chosen_keep:
            r.reason_vi = f"✎ Đã dạy AI Giữ: {dlg.chosen_note or 'Không nên loại'}"
        else:
            r.reason_vi = f"✎ Đã dạy AI Loại: {dlg.chosen_note or 'Cần loại'}"

        self.learner.record_taught_feedback(r, dlg.chosen_tag, dlg.chosen_note, dlg.chosen_keep)
        self._sync_one_result_to_main(r)
        self.main_win.refresh_all_views()
        if dlg.auto_train:
            self.learner.train_now()

        if r.item_idx in self._card_map:
            self._card_map[r.item_idx].refresh_state()
        if hasattr(self, "grid_view"):
            self.grid_view.viewport().update()
        self._render_detail_at_pos(self._current_detail_pos, reset_view=False)
        self._update_review_counters_only()
        self._refresh_stats_page()
        QTimer.singleShot(0, self.restore_focus)

    def _open_teach_face_dialog(self, face_list_idx: int):
        if not (0 <= self._current_detail_pos < len(self.results)):
            return
        r = self.results[self._current_detail_pos]
        if not (0 <= face_list_idx < len(r.faces)):
            return
        fd = r.faces[face_list_idx]
        dlg = TeachAIDialog(r, mode="face", face_detail=fd, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            QTimer.singleShot(0, self.restore_focus)
            return

        patch_sig: Optional[List[float]] = None
        if dlg.chosen_tag == "not_a_face":
            # Extract visual patch signature of this false object BEFORE removing it!
            if 0 <= r.item_idx < len(self.main_win.items):
                try:
                    rgb = ase.extract_culling_rgb(self.main_win.items[r.item_idx], max_edge=1440)
                    patch_sig = ase.compute_face_patch_signature(rgb, fd.box_norm)
                except Exception:
                    patch_sig = None
            r.faces.pop(face_list_idx)
            ase.recompute_scene_after_faces_changed(
                r,
                smart_pose_mode=self.chk_smart_pose.isChecked(),
                allow_pose_closed_eyes=self.chk_pose_eyes.isChecked(),
                ignore_looking_down=self.chk_look_down.isChecked(),
            )
            r.decision_keep = True
            r.user_overridden = True
            r.user_tag = "not_a_face"
            r.user_note = dlg.chosen_note or "Đã xóa khung nhận nhầm vật thể"
            r.reason_vi = f"✎ Đã dạy AI: {r.user_note} — Giữ"
            self.learner.record_taught_feedback(
                r, "not_a_face", r.user_note, keep=True, face_idx=fd.index, patch_sig=patch_sig
            )
        elif dlg.chosen_tag == "face_keep_pose":
            fd.is_intentional_eye_pose = True
            ase._refresh_face_summaries_and_scores(
                r,
                smart_pose_mode=self.chk_smart_pose.isChecked(),
                allow_pose_closed_eyes=True,
                ignore_looking_down=self.chk_look_down.isChecked(),
            )
            r.decision_keep = True
            r.user_overridden = True
            r.user_tag = "face_keep_pose"
            r.user_note = dlg.chosen_note or f"Mặt #{fd.index} tạo dáng đẹp — Giữ"
            r.reason_vi = f"★ Đã dạy AI Giữ: {r.user_note}"
            self.learner.record_taught_feedback(r, "face_keep_pose", r.user_note, keep=True, face_idx=fd.index)
        else:
            r.decision_keep = False
            r.user_overridden = True
            r.user_tag = "face_reject"
            r.user_note = dlg.chosen_note or f"Lỗi thật ở Mặt #{fd.index} — Loại"
            r.reason_vi = f"✎ Đã dạy AI Loại: {r.user_note}"
            self.learner.record_taught_feedback(r, "face_reject", r.user_note, keep=False, face_idx=fd.index)

        if dlg.auto_train:
            self.learner.train_now()

        self._sync_one_result_to_main(r)
        self.main_win.refresh_all_views()
        if r.item_idx in self._card_map:
            self._card_map[r.item_idx].refresh_state()
        if hasattr(self, "grid_view"):
            self.grid_view.viewport().update()
        self._render_detail_at_pos(self._current_detail_pos, reset_view=False)
        self._update_review_counters_only()
        self._refresh_stats_page()
        QTimer.singleShot(0, self.restore_focus)

    def _delete_teach_note(self, note_id: str):
        self.learner.delete_teach_note(note_id)
        self._refresh_stats_page()

    def _update_review_counters_only(self):
        n_keep = sum(1 for r in self.results if r.decision_keep)
        n_rej = len(self.results) - n_keep
        self.lbl_rev_summary.setText(f"{len(self.results)} ảnh · ✓ {n_keep} · ✕ {n_rej}")
        self.flt_btns["keep"].setText(f"✓ Giữ ({n_keep})")
        self.flt_btns["reject"].setText(f"✕ Loại ({n_rej})")
        self.btn_approve.setText(f" Approve ({n_rej})")
        self.btn_approve.setEnabled(n_rej > 0)
        self.btn_export_kept.setEnabled(len(self.results) > 0)
        if hasattr(self, "btn_open_lr"):
            self.btn_open_lr.setEnabled(len(self.results) > 0)

    def open_detail_for_item(self, item_idx: int):
        for pos, r in enumerate(self.results):
            if r.item_idx == item_idx:
                self._current_detail_pos = pos
                self._switch_review_mode(2)
                return

    def _step_detail(self, delta: int):
        if not self.results:
            return
        pool = self._filtered_positions if self._filtered_positions else list(range(len(self.results)))
        if self._current_detail_pos in pool:
            idx_in_pool = pool.index(self._current_detail_pos)
            nxt = max(0, min(len(pool) - 1, idx_in_pool + delta))
            self._current_detail_pos = pool[nxt]
        else:
            self._current_detail_pos = pool[0]
        self._render_detail_at_pos(self._current_detail_pos, reset_view=True)

    def _set_detail_decision(self, keep: bool):
        if not self.results or not (0 <= self._current_detail_pos < len(self.results)):
            return
        r = self.results[self._current_detail_pos]
        if r.decision_keep != keep:
            self._toggle_item_decision(r.item_idx)
        self._step_detail(1)

    def handle_key_shortcut(self, key: int) -> bool:
        """Full keyboard navigation across AI Photo Studio (Lưới ảnh, Nhóm trùng & Duyệt chi tiết!)."""
        if self.stack.currentIndex() != 1 or not self.results:
            return False

        cur_mode = self.review_stack.currentIndex()

        if cur_mode == 0:  # Lưới ảnh
            if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                sel = self._get_selected_grid_positions()
                if sel:
                    self._current_detail_pos = sel[0]
                self._switch_review_mode(2)
                return True
            if key in (Qt.Key.Key_G, Qt.Key.Key_1):
                sel = self._get_selected_grid_positions()
                if sel:
                    self._batch_set_decision_positions(sel, True)
                return True
            if key in (Qt.Key.Key_X, Qt.Key.Key_0):
                sel = self._get_selected_grid_positions()
                if sel:
                    self._batch_set_decision_positions(sel, False)
                return True
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                if not self.grid_view.hasFocus():
                    self.grid_view.setFocus(Qt.FocusReason.OtherFocusReason)
                if self.grid_view.count() > 0 and self.grid_view.currentRow() < 0:
                    self.grid_view.setCurrentRow(0)
                    return True
                return False
            return False

        if cur_mode == 1:  # Nhóm trùng
            if key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._switch_review_mode(2)
                return True
            if key == Qt.Key.Key_Escape:
                self._switch_review_mode(0)
                return True
            return False

        # Mode 2: Duyệt chi tiết
        if key in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_PageDown):
            self._step_detail(1)
            return True
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_PageUp):
            self._step_detail(-1)
            return True
        if key == Qt.Key.Key_Home:
            pool = self._filtered_positions if self._filtered_positions else list(range(len(self.results)))
            if pool:
                self._current_detail_pos = pool[0]
                self._render_detail_at_pos(self._current_detail_pos, reset_view=True)
            return True
        if key == Qt.Key.Key_End:
            pool = self._filtered_positions if self._filtered_positions else list(range(len(self.results)))
            if pool:
                self._current_detail_pos = pool[-1]
                self._render_detail_at_pos(self._current_detail_pos, reset_view=True)
            return True
        if key in (Qt.Key.Key_G, Qt.Key.Key_1):
            self._set_detail_decision(True)
            return True
        if key in (Qt.Key.Key_X, Qt.Key.Key_0):
            self._set_detail_decision(False)
            return True
        if key == Qt.Key.Key_F:
            self.btn_det_overlay.toggle()
            return True
        if key == Qt.Key.Key_H:
            self.btn_det_hq.toggle()
            return True
        if key == Qt.Key.Key_K:
            self.btn_det_peaking.toggle()
            return True
        if key in (Qt.Key.Key_Z, Qt.Key.Key_Space):
            self.det_canvas.toggle_zoom()
            return True
        if key == Qt.Key.Key_Escape:
            if self.det_canvas._zoom > 1.05:
                self.det_canvas.reset_zoom()
            else:
                self._switch_review_mode(self._last_overview_mode)
            return True
        return False

    def _render_detail_at_pos(self, pos: int, reset_view: bool = True):
        if not (0 <= pos < len(self.results)):
            return
        if reset_view:
            self._det_auto_hq_active = False
        r = self.results[pos]
        self.lbl_det_file.setText(f"{r.filename} ({pos + 1}/{len(self.results)})")

        pm = None
        qi_used: Optional[QImage] = None
        hq_badge = ""
        hq_loading = False

        if 0 <= r.item_idx < len(self.main_win.items):
            item_obj = self.main_win.items[r.item_idx]
            if self._det_hq_mode:
                _, cm, sharp, contrast, prefer_jpg = self.main_win._cur_raw_decode_params()
                hq_cm = "camera_match" if cm == "embedded" else cm
                cached_hq = self.main_win.raw_decoder.get_cached(item_obj.primary_path, "full_raw", hq_cm)
                if cached_hq is not None:
                    qi_used = cached_hq[0]
                    pm = QPixmap.fromImage(qi_used)
                    hq_badge = f"★ RAW Chất lượng cao ({qi_used.width()}×{qi_used.height()})"
                else:
                    hq_loading = True
                    self.main_win.raw_decoder.request(
                        item_obj, "full_raw", hq_cm, priority=0,
                        sharpen=sharp, contrast=contrast, prefer_jpg=False,
                    )
            if pm is None:
                try:
                    rgb = ase.extract_culling_rgb(item_obj, max_edge=1800)
                    c = np.ascontiguousarray(rgb)
                    h, w, _ = c.shape
                    qi_used = QImage(c.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
                    pm = QPixmap.fromImage(qi_used)
                except Exception:
                    pm = self.main_win.get_thumb(r.primary_path)

        self.det_canvas.set_focus_peaking(self._det_peaking_mode)
        self.det_canvas.set_photo(
            pm or QPixmap(), r.faces, reset_view=reset_view,
            qimg=qi_used, hq_badge=hq_badge, hq_loading=hq_loading,
        )

        if r.decision_keep:
            self.btn_det_keep.setStyleSheet("background-color: #16a34a; color: #ffffff; border: 1.5px solid #4ade80; border-radius: 7px; font-weight: 800;")
            self.btn_det_rej.setStyleSheet("background-color: #1c1f28; color: #94a3b8; border: 1px solid #2d3345; border-radius: 7px; font-weight: 700;")
        else:
            self.btn_det_keep.setStyleSheet("background-color: #1c1f28; color: #94a3b8; border: 1px solid #2d3345; border-radius: 7px; font-weight: 700;")
            self.btn_det_rej.setStyleSheet("background-color: #dc2626; color: #ffffff; border: 1.5px solid #f87171; border-radius: 7px; font-weight: 800;")

        scene_colors = {
            "couple_pose": ("rgba(167,139,250,0.16)", "rgba(167,139,250,0.45)", "#d8b4fe"),
            "solo_pose":   ("rgba(167,139,250,0.14)", "rgba(167,139,250,0.40)", "#c4b5fd"),
            "candid_center": ("rgba(56,189,248,0.16)", "rgba(56,189,248,0.45)", "#7dd3fc"),
            "checkin":     ("rgba(250,204,21,0.14)", "rgba(250,204,21,0.45)", "#fde047"),
            "scene":       ("rgba(148,163,184,0.14)", "rgba(148,163,184,0.35)", "#cbd5e1"),
        }
        sbg, sbd, sfg = scene_colors.get(r.scene_type, scene_colors["scene"])
        self.lbl_det_scene.setText(f"Chủ thể: {r.scene_label_vi}")
        self.lbl_det_scene.setStyleSheet(
            f"background-color: {sbg}; border: 1px solid {sbd}; color: {sfg}; "
            "border-radius: 6px; padding: 5px 8px; font-weight: 800; font-size: 11px;"
        )
        self.lbl_det_total.setText(f"{r.total_score:.1f}")
        self.lbl_det_total.setStyleSheet(f"color: {_score_color(r.total_score)}; background: transparent; border: none;")
        self.bar_sharp.set_score(r.sharpness)
        self.bar_light.set_score(r.lighting)
        self.bar_color.set_score(r.color)
        self.bar_clean.set_score(r.cleanliness)
        self.bar_dr.set_score(r.dynamic_range)
        self.bar_face.set_score(r.face_score)
        self.bar_comp.set_score(r.composition)

        self.lbl_det_reason.setText(r.reason_vi)
        if r.decision_keep:
            self.reason_card.setStyleSheet(
                "QFrame { background-color: rgba(22, 163, 74, 0.14); border: 1px solid rgba(22, 163, 74, 0.50); border-radius: 7px; }"
                "QFrame:hover { border: 1.5px solid #facc15; background-color: rgba(22, 163, 74, 0.22); }"
            )
            self.lbl_det_reason.setStyleSheet("color: #86efac; font-weight: 700; font-size: 11.5px; border: none; background: transparent;")
        else:
            self.reason_card.setStyleSheet(
                "QFrame { background-color: rgba(239, 68, 68, 0.14); border: 1px solid rgba(239, 68, 68, 0.50); border-radius: 7px; }"
                "QFrame:hover { border: 1.5px solid #facc15; background-color: rgba(239, 68, 68, 0.22); }"
            )
            self.lbl_det_reason.setStyleSheet("color: #fca5a5; font-weight: 700; font-size: 11.5px; border: none; background: transparent;")

        # Render EVERY detected face as a clickable Teach-AI Card!
        while self.faces_list_box.count():
            it = self.faces_list_box.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

        self.lbl_det_face_hdr.setText(f"KHUÔN MẶT ({len(r.faces)})")
        if not r.faces:
            lb = QLabel("Không có khuôn mặt trong khung hình.")
            lb.setStyleSheet("color: #64748b; font-size: 11px;")
            self.faces_list_box.addWidget(lb)
        else:
            for f_idx, fd in enumerate(r.faces):
                fc = ClickableTeachCard()
                fc.setToolTip("Bấm vào thẻ này để dạy AI: đánh dấu 'Không phải mặt người (vật thể/hoa)', 'Tạo dáng đẹp', hoặc nhập ghi chú!")
                fc.clicked.connect(lambda fi=f_idx: self._open_teach_face_dialog(fi))

                if not fd.is_primary_subject:
                    base_css = "background-color: #12151c; border: 1px dashed #334155;"
                elif fd.is_intentional_eye_pose:
                    base_css = "background-color: rgba(167,139,250,0.12); border: 1px solid rgba(167,139,250,0.45);"
                elif (fd.is_looking_down or fd.is_looking_at_center) and (fd.is_closed or fd.is_half_open):
                    base_css = "background-color: rgba(56,189,248,0.10); border: 1px solid rgba(56,189,248,0.42);"
                elif fd.is_closed or fd.is_open_talking:
                    base_css = "background-color: rgba(239,68,68,0.10); border: 1px solid rgba(239,68,68,0.45);"
                elif fd.is_half_open or fd.is_awkward_smile or fd.is_one_eye_wink:
                    base_css = "background-color: rgba(245,158,11,0.10); border: 1px solid rgba(245,158,11,0.45);"
                else:
                    base_css = "background-color: rgba(34,197,94,0.08); border: 1px solid rgba(34,197,94,0.35);"

                fc.setStyleSheet(
                    f"QFrame {{ {base_css} border-radius: 6px; }}"
                    "QFrame:hover { border: 1.5px solid #facc15; background-color: rgba(250,204,21,0.10); }"
                )

                fl = QVBoxLayout(fc)
                fl.setContentsMargins(8, 5, 8, 5)
                fl.setSpacing(2)
                top_f_row = QHBoxLayout()
                l1 = QLabel(f"Mặt #{fd.index} · Nét {fd.face_sharpness:.0f} · EAR {fd.ear_avg:.2f}")
                l1.setFont(_mono_font(7.6, QFont.Weight.Bold))
                l1.setStyleSheet("color: #f8fafc; border: none; background: transparent;")
                l_ed = QLabel("✎")
                l_ed.setStyleSheet("color: #facc15; font-size: 9.5px; font-weight: 800; border: none; background: transparent;")
                top_f_row.addWidget(l1, 1)
                top_f_row.addWidget(l_ed)
                fl.addLayout(top_f_row)

                l2 = QLabel(fd.summary_vi)
                l2.setWordWrap(True)
                l2.setStyleSheet("color: #cbd5e1; font-size: 10.5px; font-weight: 600; border: none; background: transparent;")
                fl.addWidget(l2)
                self.faces_list_box.addWidget(fc)

        if 0 <= r.item_idx < len(self.main_win.items):
            info = reng.inspect_photo_details(self.main_win.items[r.item_idx])
            self.lbl_det_exif.setText(
                f"Camera:   {info['camera']}\n"
                f"Ống kính: {info['lens']}\n"
                f"Thông số: {info['settings']}\n"
                f"Ngày:     {info['date']}\n"
                f"File:     {info['size_mb']}\n"
                f"AI:       " + " · ".join(r.ai_engines.split("+"))
            )

    # ------------------------------------------------------------------
    # Export Kept Photos & Non-Destructive Approve -> Rejected
    # ------------------------------------------------------------------

    def _show_export_jpg_dropdown(self):
        if not self.results:
            return
        sel_idx = self.get_selected_item_indices()
        kept_idx = [r.item_idx for r in self.results if r.decision_keep]
        menu = QMenu(self)
        a_sel = QAction(f"Xuất JPG Siêu Nét cho ảnh đang chọn ({len(sel_idx)} ảnh)", self)
        a_sel.setEnabled(len(sel_idx) > 0)
        a_sel.triggered.connect(lambda: self._export_specific_item_indices(sel_idx))

        a_kept = QAction(f"Xuất JPG Siêu Nét cho tất cả ảnh ✓ Giữ ({len(kept_idx)} ảnh)", self)
        a_kept.setEnabled(len(kept_idx) > 0)
        a_kept.triggered.connect(self._export_kept_jpgs)

        menu.addAction(a_sel)
        menu.addAction(a_kept)
        menu.exec(self.btn_export_kept.mapToGlobal(QPoint(0, self.btn_export_kept.height())))
        QTimer.singleShot(0, self.restore_focus)

    def _export_specific_item_indices(self, indices: List[int]):
        if not indices:
            return
        idx_set = set(indices)
        for i, it in enumerate(self.main_win.items):
            it.tagged = (i in idx_set)
        self.main_win.refresh_all_views()
        self.main_win._run_modal_dialog(dlgs.ExportJpgDialog(self.main_win, default_scope="tagged", parent=self.main_win))

    def _export_kept_jpgs(self):
        if not self.results:
            return
        kept_idx = [r.item_idx for r in self.results if r.decision_keep]
        if not kept_idx:
            QMessageBox.information(self, "Không có ảnh Giữ", "Hiện không có ảnh nào được đánh dấu Giữ.")
            return
        self._export_specific_item_indices(kept_idx)

    def _approve_move_rejected(self):
        n_rej = sum(1 for r in self.results if not r.decision_keep)
        if n_rej <= 0:
            return
        ans = QMessageBox.question(
            self,
            "Approve — Chuyển ảnh loại sang thư mục Rejected",
            f"Chuyển {n_rej} ảnh bị loại sang thư mục con 'Rejected' bên trong thư mục gốc?\n\n"
            "• Toàn bộ ảnh ĐÃ GIỮ vẫn nằm nguyên ở thư mục gốc.\n"
            "• Ảnh bị loại (gồm cả cặp RAW + JPG + XMP) KHÔNG BỊ XÓA — bạn có thể Hoàn tác bất kỳ lúc nào!",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self.learner.record_session_and_feedback(self.main_win.current_folder, self.results, self.summary)
        ok_m, fail_m, rej_dir, pairs = ase.approve_move_rejected(
            self.main_win.items, self.results, self.main_win.current_folder, rejected_subfolder="Rejected"
        )
        self._last_undo_pairs = pairs
        self.btn_undo_rej.setVisible(len(pairs) > 0)

        QMessageBox.information(
            self,
            "Approve hoàn tất",
            f"Đã chuyển an toàn {ok_m} ảnh loại sang:\n{rej_dir}\n"
            f"(Lỗi: {fail_m})\n\nẢnh giữ vẫn nằm nguyên trong thư mục gốc!",
        )
        dlgs.open_in_explorer(rej_dir)
        self.results.clear()
        self.groups.clear()
        self.main_win.reload_current_folder()
        self._refresh_dashboard()
        self._refresh_stats_page()
        self.switch_tab(2)

    def _undo_rejected_move(self):
        if not self._last_undo_pairs:
            return
        restored = ase.undo_move_rejected(self._last_undo_pairs)
        self._last_undo_pairs.clear()
        self.btn_undo_rej.setVisible(False)
        QMessageBox.information(self, "Đã hoàn tác", f"Đã trả lại {restored} tệp từ thư mục Rejected về đúng thư mục gốc!")
        self.main_win.reload_current_folder()
