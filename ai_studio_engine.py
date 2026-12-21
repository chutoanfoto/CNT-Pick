# -*- coding: utf-8 -*-
"""
CNT Pick v4.4 — AI Photo Studio Context-Aware (Pose · Subject · Gaze-Down · Check-in) Engine
100% Offline, Unicode-Safe, OpenCV 5.x Safe (CV_32F):
  - Auto-Classifies Subject & Pose Context:
      * Ảnh Check-in (>= 3 người nhìn camera): Soi kỹ Mắt (nhắm mắt), Miệng (nói/cười lệch) & Đầu người (cắt đầu)
      * Ảnh Hướng vào tâm / Nhìn xuống (nhiều người cúi nhìn nhân vật ở giữa, nhẫn, hoa):
        Chống báo nhầm nhắm mắt nhờ 3D Head Pitch-Down + Iris Gaze-Down + Signed Yaw hướng tâm!
      * Ảnh Tạo dáng Đơn (1 người) & Đôi Dâu Rể (2 người):
        Nhận diện tạo dáng nhắm mắt có chủ đích, mắt mở hé mơ màng & mắt mở mắt nhắm (nháy mắt / 1 mở 1 nhắm):
        kiểm tra miệng cười / biểu cảm thư thái & dáng đôi để GIỮ ảnh đẹp thay vì loại oan!
  - Full 24-Feature Pose & Subject Self-Learner ("AI học từ studio"):
      Học theo cả chất lượng ảnh, biểu cảm, góc cúi/nghiêng đầu, khoảng cách đôi dâu rể và loại chủ thể!
"""

from __future__ import annotations

import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

import ai_culling as aic
import raw_engine as reng


# ---------------------------------------------------------------------------
# Unicode-Safe Model Loading Helpers (Immune to Vietnamese Windows Usernames!)
# ---------------------------------------------------------------------------

_SAFE_TLS = threading.local()
_ASCII_MODEL_CACHE_DIR = os.path.join(tempfile.gettempdir(), "cnt_pick_ascii_models")


def _get_ascii_safe_path(src_path: str) -> str:
    try:
        src_path.encode("ascii")
        return src_path
    except UnicodeEncodeError:
        os.makedirs(_ASCII_MODEL_CACHE_DIR, exist_ok=True)
        dst = os.path.join(_ASCII_MODEL_CACHE_DIR, os.path.basename(src_path))
        if (not os.path.isfile(dst)) or (os.path.getsize(dst) != os.path.getsize(src_path)):
            shutil.copy2(src_path, dst)
        return dst


def _load_haar_from_memory() -> Optional[cv2.CascadeClassifier]:
    clf = getattr(_SAFE_TLS, "haar_mem", None)
    if clf is not None:
        return clf
    if getattr(_SAFE_TLS, "haar_mem_fail", False):
        return None
    cands = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cands.append(os.path.join(getattr(sys, "_MEIPASS"), "haarcascade_frontalface_alt2.xml"))
    if hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
        cands.append(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_alt2.xml"))
        cands.append(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
    for p in cands:
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    xml_str = f.read()
                fs = cv2.FileStorage(xml_str, cv2.FileStorage_READ | cv2.FileStorage_MEMORY)
                c = cv2.CascadeClassifier()
                if c.read(fs.getFirstTopLevelNode()) and not c.empty():
                    _SAFE_TLS.haar_mem = c
                    return c
            except Exception:
                try:
                    c = cv2.CascadeClassifier(_get_ascii_safe_path(p))
                    if not c.empty():
                        _SAFE_TLS.haar_mem = c
                        return c
                except Exception:
                    continue
    _SAFE_TLS.haar_mem_fail = True
    return None


def _load_yunet_safe():
    det = getattr(_SAFE_TLS, "yunet_safe", None)
    if det is not None:
        return det
    if getattr(_SAFE_TLS, "yunet_safe_fail", False):
        return None
    if not aic.is_model_ready("yunet_face") or not hasattr(cv2, "FaceDetectorYN"):
        _SAFE_TLS.yunet_safe_fail = True
        return None
    try:
        safe_p = _get_ascii_safe_path(aic.get_model_path("yunet_face"))
        det = cv2.FaceDetectorYN.create(safe_p, "", (640, 640), 0.58, 0.30, 500)
        _SAFE_TLS.yunet_safe = det
        return det
    except Exception:
        _SAFE_TLS.yunet_safe_fail = True
        return None


def _patch_ai_culling_unicode_safe():
    def _create_ort_bytes(model_path: str):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.intra_op_num_threads = 2
        so.inter_op_num_threads = 1
        with open(model_path, "rb") as f:
            raw_bytes = f.read()
        return ort.InferenceSession(raw_bytes, sess_options=so, providers=["CPUExecutionProvider"])

    aic._create_ort_session = _create_ort_bytes


_patch_ai_culling_unicode_safe()


# ---------------------------------------------------------------------------
# 24-Feature Pose + Subject + Quality Representation (Learns Dáng & Chủ Thể!)
# ---------------------------------------------------------------------------

FEATURE_NAMES = [
    "sharpness",          # 0..100
    "lighting",           # 0..100
    "color",              # 0..100
    "cleanliness",        # 0..100
    "dynamic_range",      # 0..100
    "face_score",         # 0..100
    "composition",        # 0..100
    "max_blink_prob",     # 0..1
    "max_half_eye",       # 0 or 1
    "has_one_eye_wink",   # 0 or 1 (mắt mở mắt nhắm / nháy mắt)
    "max_smile_score",    # 0..1 (độ cười tự nhiên)
    "max_smile_asym",     # 0..1
    "max_mouth_mar",      # 0..1
    "max_pitch_down",     # 0..1 (độ cúi đầu / nhìn xuống)
    "center_focus_ratio", # 0..1 (tỷ lệ người nhìn vào nhân vật giữa)
    "gaze_away_ratio",    # 0..1
    "face_darkness",      # 0..1
    "is_solo_pose",       # 0 or 1 (ảnh đơn tạo dáng)
    "is_couple_pose",     # 0 or 1 (ảnh đôi dâu rể)
    "is_checkin_group",   # 0 or 1 (ảnh check-in >= 3 người)
    "couple_closeness",   # 0..1 (độ gần gũi tựa sát của đôi dâu rể)
    "max_head_tilt",      # 0..1 (góc nghiêng đầu tạo dáng / 30°)
    "has_head_clipped",   # 0 or 1 (bị cắt đỉnh đầu)
    "is_dup_worse",       # 0 or 1
]


@dataclass
class FaceDetail:
    index: int
    box_norm: Tuple[float, float, float, float]
    eye_l_norm: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    eye_r_norm: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    mouth_norm: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    eye_l_poly: List[Tuple[float, float]] = field(default_factory=list)
    eye_r_poly: List[Tuple[float, float]] = field(default_factory=list)
    mouth_poly: List[Tuple[float, float]] = field(default_factory=list)
    iris_norm: List[Tuple[float, float]] = field(default_factory=list)
    # Focus-plane & Eye biometrics (per-eye!)
    is_primary_subject: bool = True
    ear_l: float = 0.28
    ear_r: float = 0.28
    ear_avg: float = 0.28
    blink_prob_l: float = 0.0
    blink_prob_r: float = 0.0
    blink_prob: float = 0.0
    eye_state: str = "open"            # "open", "half_open", "wink", "closed"
    is_closed: bool = False
    is_half_open: bool = False
    is_one_eye_wink: bool = False      # 1 mắt mở, 1 mắt nhắm (mắt mở mắt nhắm / nháy mắt!)
    # Mouth & Smile biometrics
    mar: float = 0.08
    smile_lift: float = 0.0
    mouth_width_ratio: float = 0.36
    smile_score: float = 0.0
    is_smiling: bool = False
    smile_asym: float = 0.0
    mouth_state: str = "neutral"       # "good_smile", "neutral", "open_talking", "awkward_smile"
    is_awkward_smile: bool = False
    is_open_talking: bool = False
    # Head Pose, Pitch-Down & Center-Focus
    yaw_signed: float = 0.0            # <0 turning left, >0 turning right
    yaw_ratio: float = 0.0
    pitch_down: float = 0.0            # 0..1 head tilted downward
    gaze_offset: float = 0.0
    gaze_down: float = 0.0             # 0..1 iris gazing downward
    head_tilt_deg: float = 0.0         # roll angle (head tilt posing)
    is_looking_camera: bool = True
    is_looking_down: bool = False
    is_looking_at_center: bool = False
    is_head_clipped: bool = False
    is_intentional_eye_pose: bool = False
    # Exposure & Sharpness
    face_luma: float = 128.0
    face_sharp_raw: float = 35.0
    face_sharpness: float = 75.0
    det_score: float = 0.85
    summary_vi: str = "Mở mắt · Bình thường · Nhìn camera"


@dataclass
class PhotoCullResult:
    item_idx: int
    filename: str
    primary_path: str
    # 7 Scores (0..100) + Total Score
    total_score: float = 75.0
    sharpness: float = 75.0
    lighting: float = 75.0
    color: float = 80.0
    cleanliness: float = 88.0
    dynamic_range: float = 80.0
    face_score: float = 85.0
    composition: float = 85.0
    # Scene & Pose Context (Chủ thể & Dáng!)
    scene_type: str = "scene"          # "solo_pose", "couple_pose", "checkin", "candid_center", "scene"
    scene_label_vi: str = "Bối cảnh / Chi tiết"
    couple_closeness: float = 0.0
    max_head_tilt: float = 0.0
    max_pitch_down: float = 0.0
    center_focus_ratio: float = 0.0
    max_smile_score: float = 0.0
    has_one_eye_wink: bool = False
    has_head_clipped: bool = False
    # AI & User Decision
    ai_keep: bool = True
    decision_keep: bool = True
    user_overridden: bool = False
    user_note: str = ""
    user_tag: str = ""
    reason_vi: str = "Ảnh đạt chuẩn — Giữ"
    sub_reasons: List[str] = field(default_factory=list)
    # Grouping
    group_id: int = -1
    group_size: int = 1
    is_best_in_group: bool = False
    # All detected faces + summary metrics
    faces: List[FaceDetail] = field(default_factory=list)
    primary_face_count: int = 0
    max_blink_prob: float = 0.0
    max_smile_asym: float = 0.0
    max_mouth_mar: float = 0.0
    gaze_away_ratio: float = 0.0
    face_darkness: float = 0.0
    sharpness_raw: float = 40.0
    mean_luma: float = 128.0
    bright_clip: float = 0.0
    dark_clip: float = 0.0
    dhash: int = 0
    phash: int = 0
    color_hist: Optional[np.ndarray] = None
    embed: Optional[np.ndarray] = None
    capture_ts: float = 0.0
    ai_engines: str = ""
    feature_vec: List[float] = field(default_factory=list)
    error_msg: str = ""


@dataclass
class CullGroup:
    group_id: int
    display_num: int
    is_duplicate_group: bool
    item_indices: List[int]


# ---------------------------------------------------------------------------
# Fast Frame Extraction for Culling (~4-10ms per ARW/CR3/NEF/JPG!)
# ---------------------------------------------------------------------------

def extract_culling_rgb(item: reng.PhotoItem, max_edge: int = 1440) -> np.ndarray:
    if item.jpg_path and os.path.isfile(item.jpg_path):
        try:
            return reng._load_std_rgb(item.jpg_path, max_dim=max_edge)
        except Exception:
            pass

    if item.is_raw and reng.HAS_RAWPY:
        try:
            raw, f = reng._open_rawpy(item.raw_path)
            try:
                emb = reng._extract_embedded_rgb_from_raw(raw)
                if emb is not None and emb.size > 0:
                    h, w = emb.shape[:2]
                    if max(w, h) > max_edge:
                        sc = max_edge / float(max(w, h))
                        emb = cv2.resize(emb, (max(32, int(w * sc)), max(32, int(h * sc))), interpolation=cv2.INTER_AREA)
                    return emb
            finally:
                raw.close()
                f.close()
        except Exception:
            pass

    if not item.is_raw:
        return reng._load_std_rgb(item.primary_path, max_dim=max_edge)

    rgb, _, _ = reng.decode_photo_rgb(item, tier="half_raw", sharpen_amount=0.0, contrast_boost=0.0, color_mode="raw_flat")
    h, w = rgb.shape[:2]
    if max(w, h) > max_edge:
        sc = max_edge / float(max(w, h))
        rgb = cv2.resize(rgb, (max(32, int(w * sc)), max(32, int(h * sc))), interpolation=cv2.INTER_AREA)
    return rgb


# ---------------------------------------------------------------------------
# Multi-Scale ALL-Faces Detection (Full Frame + 2x2 Tiled Crowd Scan + NMS)
# ---------------------------------------------------------------------------

def _box_iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax1 + aw, bx1 + bw), min(ay1 + ah, by1 + bh)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    return float(inter / max(aw * ah + bw * bh - inter, 1e-6))


def _nms_faces(faces: List[Dict[str, Any]], iou_thr: float = 0.36) -> List[Dict[str, Any]]:
    ordered = sorted(faces, key=lambda d: d.get("score", 0.5), reverse=True)
    kept: List[Dict[str, Any]] = []
    for f in ordered:
        if all(_box_iou(f["box"], k["box"]) < iou_thr for k in kept):
            kept.append(f)
    return kept


def compute_face_patch_signature(rgb: np.ndarray, box_norm: Tuple[float, float, float, float]) -> List[float]:
    """Extracts compact L2-normalized 36-D HSV+YCrCb color/texture signature of a detected face/object patch."""
    h, w = rgb.shape[:2]
    fx, fy, fw, fh = box_norm
    x1 = max(0, int(round(fx * w)))
    y1 = max(0, int(round(fy * h)))
    x2 = min(w, int(round((fx + fw) * w)))
    y2 = min(h, int(round((fy + fh) * h)))
    if x2 - x1 < 8 or y2 - y1 < 8:
        return []
    roi = cv2.resize(rgb[y1:y2, x1:x2], (48, 48), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(roi, cv2.COLOR_RGB2HSV)
    ycrcb = cv2.cvtColor(roi, cv2.COLOR_RGB2YCrCb)
    h_hist = cv2.calcHist([hsv], [0], None, [12], [0, 180]).ravel()
    s_hist = cv2.calcHist([hsv], [1], None, [8], [0, 256]).ravel()
    v_hist = cv2.calcHist([hsv], [2], None, [8], [0, 256]).ravel()
    cr_hist = cv2.calcHist([ycrcb], [1], None, [8], [100, 200]).ravel()
    vec = np.concatenate([h_hist, s_hist, v_hist, cr_hist]).astype(np.float32)
    nrm = float(np.linalg.norm(vec))
    if nrm > 1e-8:
        vec /= nrm
    return [round(float(v), 4) for v in vec]


def _is_plausible_human_face(
    rgb: np.ndarray,
    f: Dict[str, Any],
    face_eng: str = "YuNet",
    learner: Optional["StudioAILearner"] = None,
) -> bool:
    """
    Multi-Cue Anti-Object Face Validator (rejects white bridal bouquets, dress lace, hands & red flowers!):
      1. Detection confidence gate (YuNet >= 0.62 full-frame, higher if low skin or bright white object)
      2. Aspect ratio & 5-point anatomical geometry (eyes above nose above mouth, valid eye span)
      3. YCrCb skin-tone & white-petal/foliage ratio inside central 68% of the candidate box
      4. Learned False-Face Memory: rejects patches matching objects the user previously taught as "Not a Face"!
    """
    h, w = rgb.shape[:2]
    fx, fy, fw, fh = f["box"]
    score = float(f.get("score", 0.75))
    if fw < 18 or fh < 18:
        return False

    ar = fw / max(1.0, fh)
    if ar < 0.50 or ar > 1.48:
        return False

    if face_eng == "YuNet":
        if score < 0.62:
            return False
        rx, ry = f["r_eye"]
        lx, ly = f["l_eye"]
        nx, ny = f["nose"]
        rmx, rmy = f["r_mouth"]
        lmx, lmy = f["l_mouth"]

        eye_mid_y = 0.5 * (ry + ly)
        mouth_mid_y = 0.5 * (rmy + lmy)
        eye_span = math.hypot(lx - rx, ly - ry)

        # Anatomical order: eyes must sit above mouth, nose between eyes and mouth
        if eye_mid_y >= mouth_mid_y - fh * 0.08:
            return False
        if ny < eye_mid_y - fh * 0.06 or ny > mouth_mid_y + fh * 0.06:
            return False
        if eye_span < fw * 0.14 or eye_span > fw * 0.92:
            return False
        # Eye midpoint should lie in upper 68% of face box
        if (eye_mid_y - fy) / max(1.0, fh) > 0.68:
            return False

    # Extract central 68% patch to inspect skin vs bright white bouquet/dress or vivid flowers/foliage
    x1 = max(0, int(round(fx + fw * 0.16)))
    y1 = max(0, int(round(fy + fh * 0.14)))
    x2 = min(w, int(round(fx + fw * 0.84)))
    y2 = min(h, int(round(fy + fh * 0.86)))
    if x2 - x1 < 8 or y2 - y1 < 8:
        return False

    patch = rgb[y1:y2, x1:x2]
    ycrcb = cv2.cvtColor(patch, cv2.COLOR_RGB2YCrCb)
    hsv = cv2.cvtColor(patch, cv2.COLOR_RGB2HSV)

    # Calibrated human skin range (requires true warm skin chroma Cr>=133, S>=20 -> excludes white/cream bridal bouquets & dresses!)
    skin_m = (
        (ycrcb[:, :, 0] >= 38) & (ycrcb[:, :, 0] <= 242)
        & (ycrcb[:, :, 1] >= 133) & (ycrcb[:, :, 1] <= 180)
        & (ycrcb[:, :, 2] >= 74)  & (ycrcb[:, :, 2] <= 128)
        & (hsv[:, :, 1] >= 20)    & (hsv[:, :, 1] <= 178)
    )
    skin_ratio = float(np.mean(skin_m))

    # White/cream bridal bouquet / lace dress / bright neutral backdrop ratio
    white_obj_m = (hsv[:, :, 2] >= 212) & (hsv[:, :, 1] <= 32)
    white_ratio = float(np.mean(white_obj_m))

    # Vivid green foliage / bright red-magenta flower petals ratio
    foliage_m = (hsv[:, :, 0] >= 32) & (hsv[:, :, 0] <= 95) & (hsv[:, :, 1] >= 45)
    foliage_ratio = float(np.mean(foliage_m))
    vivid_flower_m = (hsv[:, :, 1] >= 165) & (hsv[:, :, 2] >= 70)
    vivid_ratio = float(np.mean(vivid_flower_m))

    # Strict anti-object rules (real faces score >= 0.84 AND show genuine skin chrominance)
    if score < 0.84:
        if skin_ratio < 0.16:
            return False
        if white_ratio > 0.45 and skin_ratio < 0.36:
            return False
        if (foliage_ratio + vivid_ratio) > 0.36 and skin_ratio < 0.34:
            return False
    elif score < 0.92:
        if skin_ratio < 0.09 and (white_ratio > 0.55 or foliage_ratio > 0.30 or vivid_ratio > 0.42):
            return False

    # Check user's taught False-Face Object Memory!
    if learner is not None and score < 0.89:
        bn = (fx / w, fy / h, fw / w, fh / h)
        sig = compute_face_patch_signature(rgb, bn)
        if sig and learner.is_known_false_face(sig):
            return False

    return True


def _run_yunet_on_roi(yn, bgr_roi: np.ndarray, ox: float, oy: float, scale_limit: int = 1280, min_score: float = 0.62) -> List[Dict[str, Any]]:
    rh, rw = bgr_roi.shape[:2]
    sc = min(1.0, float(scale_limit) / float(max(rw, rh)))
    sw, sh = max(32, int(rw * sc)), max(32, int(rh * sc))
    inp = cv2.resize(bgr_roi, (sw, sh), interpolation=cv2.INTER_AREA) if sc < 1.0 else bgr_roi
    yn.setInputSize((sw, sh))
    _, raw = yn.detect(inp)
    out = []
    if raw is not None and len(raw) > 0:
        inv = 1.0 / sc
        for row in raw:
            sc_det = float(row[14]) if len(row) >= 15 else 0.85
            if sc_det < min_score:
                continue
            fx, fy, fw, fh = float(row[0]) * inv + ox, float(row[1]) * inv + oy, float(row[2]) * inv, float(row[3]) * inv
            if fw < 18 or fh < 18:
                continue
            out.append({
                "box": (fx, fy, fw, fh),
                "r_eye": (float(row[4]) * inv + ox, float(row[5]) * inv + oy),
                "l_eye": (float(row[6]) * inv + ox, float(row[7]) * inv + oy),
                "nose":  (float(row[8]) * inv + ox, float(row[9]) * inv + oy),
                "r_mouth": (float(row[10]) * inv + ox, float(row[11]) * inv + oy) if len(row) >= 14 else (fx + fw * 0.36, fy + fh * 0.74),
                "l_mouth": (float(row[12]) * inv + ox, float(row[13]) * inv + oy) if len(row) >= 14 else (fx + fw * 0.64, fy + fh * 0.74),
                "score": sc_det,
            })
    return out


def _detect_all_faces_multiscale(rgb: np.ndarray, learner: Optional["StudioAILearner"] = None) -> Tuple[List[Dict[str, Any]], str]:
    h, w = rgb.shape[:2]
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    yn = _load_yunet_safe()
    if yn is not None:
        try:
            faces = _run_yunet_on_roi(yn, bgr, 0.0, 0.0, scale_limit=1280, min_score=0.62)
            has_small = any(f["box"][2] < w * 0.075 for f in faces)
            if (len(faces) == 0 or (len(faces) >= 3 and has_small)) and max(w, h) >= 900:
                tw, th = int(w * 0.57), int(h * 0.57)
                for ty in (0, max(0, h - th)):
                    for tx in (0, max(0, w - tw)):
                        tile = bgr[ty:min(h, ty + th), tx:min(w, tx + tw)]
                        faces.extend(_run_yunet_on_roi(yn, tile, float(tx), float(ty), scale_limit=960, min_score=0.68))
                faces = _nms_faces(faces, iou_thr=0.35)
            faces = [f for f in faces if _is_plausible_human_face(rgb, f, "YuNet", learner=learner)]
            return faces, "YuNet"
        except Exception:
            pass

    clf = _load_haar_from_memory()
    if clf is None:
        return [], "None"
    sc = min(1.0, 1080.0 / float(max(w, h)))
    sw, sh = max(32, int(w * sc)), max(32, int(h * sc))
    small_g = cv2.equalizeHist(cv2.cvtColor(cv2.resize(bgr, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY))
    min_f = max(22, int(min(sh, sw) * 0.032))
    dets = clf.detectMultiScale(small_g, scaleFactor=1.08, minNeighbors=5, minSize=(min_f, min_f))
    inv = 1.0 / sc
    faces = []
    for (fx, fy, fw, fh) in dets:
        x, y, ww, hh = fx * inv, fy * inv, fw * inv, fh * inv
        faces.append({
            "box": (x, y, ww, hh),
            "r_eye": (x + ww * 0.33, y + hh * 0.38),
            "l_eye": (x + ww * 0.67, y + hh * 0.38),
            "nose":  (x + ww * 0.50, y + hh * 0.57),
            "r_mouth": (x + ww * 0.35, y + hh * 0.75),
            "l_mouth": (x + ww * 0.65, y + hh * 0.75),
            "score": 0.75,
        })
    return faces, "Haar"


# ---------------------------------------------------------------------------
# Perceptual Signatures & OpenCV 5.x Safe Float32 Quality Helpers
# ---------------------------------------------------------------------------

def _compute_phash64(rgb: np.ndarray) -> int:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    small = np.ascontiguousarray(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA), dtype=np.float32)
    dct = cv2.dct(small)[:8, :8]
    med = float(np.median(dct[1:, 1:]))
    bits = (dct > med).ravel()
    val = 0
    for b in bits:
        val = (val << 1) | int(b)
    return val


def _compute_hsv_signature(rgb: np.ndarray) -> np.ndarray:
    small = cv2.resize(rgb, (180, 120), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    hists = []
    hh, hw = 40, 60
    for r in range(3):
        for c in range(3):
            cell = hsv[r * hh:(r + 1) * hh, c * hw:(c + 1) * hw]
            hist = cv2.calcHist([cell], [0, 1], None, [12, 4], [0, 180, 0, 256]).ravel()
            hists.append(hist)
    vec = np.concatenate(hists).astype(np.float32)
    nrm = float(np.linalg.norm(vec))
    if nrm > 1e-8:
        vec /= nrm
    return vec


def _sharp_roi(roi_g: np.ndarray) -> float:
    if roi_g.size < 48:
        return 0.0
    gf = np.ascontiguousarray(roi_g, dtype=np.float32)
    p10_v, p90_v = np.percentile(gf, [10, 90])
    p10 = np.float32(float(p10_v))
    spread = float(p90_v - p10_v)
    gain = np.float32(min(1.55, max(0.75, 115.0 / max(spread, 32.0))))
    gf_n = np.ascontiguousarray(np.clip((gf - p10) * gain, np.float32(0.0), np.float32(255.0)), dtype=np.float32)
    gx = cv2.Sobel(gf_n, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gf_n, cv2.CV_32F, 0, 1, ksize=3)
    t_s = float(np.percentile(gx * gx + gy * gy, 90)) ** 0.5
    l_s = float(cv2.Laplacian(gf_n, cv2.CV_32F).var()) ** 0.5
    return 0.65 * t_s + 0.35 * l_s


def _score_cleanliness_noise(gray: np.ndarray) -> float:
    h, w = gray.shape[:2]
    if max(h, w) > 640:
        sc = 640.0 / float(max(h, w))
        g = cv2.resize(gray, (int(w * sc), int(h * sc)), interpolation=cv2.INTER_AREA)
    else:
        g = gray
    gf = np.ascontiguousarray(g, dtype=np.float32)
    gx = cv2.Sobel(gf, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gf, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.hypot(gx, gy)
    smooth_mask = grad < np.percentile(grad, 35)
    lap = np.abs(cv2.Laplacian(gf, cv2.CV_32F, ksize=3))
    mad = float(np.median(lap[smooth_mask])) if np.sum(smooth_mask) > 50 else float(np.median(lap))
    score = 100.0 - max(0.0, (mad - 2.4) * 3.5)
    return float(np.clip(score, 20.0, 99.0))


def _score_color_quality(rgb: np.ndarray) -> Tuple[float, bool]:
    small = cv2.resize(rgb, (180, 120), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float32)
    l_ch, a_ch, b_ch = lab[:, :, 0], lab[:, :, 1] - 128.0, lab[:, :, 2] - 128.0
    mid = (l_ch > 35) & (l_ch < 230)
    if np.sum(mid) < 100:
        mid = np.ones_like(l_ch, dtype=bool)
    mean_a = float(np.mean(a_ch[mid]))
    mean_b = float(np.mean(b_ch[mid]))
    std_ab = float(np.std(a_ch[mid]) + np.std(b_ch[mid]))
    cast_mag = math.hypot(mean_a * 1.45, max(0.0, abs(mean_b) - 8.0) * 0.90)
    dull_pen = max(0.0, (9.0 - std_ab) * 1.6)
    score = 96.0 - cast_mag * 2.0 - dull_pen
    has_cast = (abs(mean_a) > 16.5 or abs(mean_b) > 27.0 or cast_mag > 22.5)
    return float(np.clip(score, 15.0, 99.0)), has_cast


def _builtin_single_eye_blink(gray: np.ndarray, box: Tuple[int, int, int, int]) -> float:
    bx1, by1, bx2, by2 = box
    roi = gray[by1:by2, bx1:bx2]
    if roi.size < 64:
        return 0.0
    rh, rw = roi.shape[:2]
    cy1, cy2 = int(rh * 0.22), max(int(rh * 0.22) + 4, int(rh * 0.78))
    cx1, cx2 = int(rw * 0.20), max(int(rw * 0.20) + 4, int(rw * 0.80))
    core = roi[cy1:cy2, cx1:cx2]
    if core.size < 25:
        return 0.0
    p05, p50, p95 = [float(x) for x in np.percentile(core, [5, 50, 95])]
    dark_depth = (p50 - p05) / max(15.0, p95 - p05)
    dyn = p95 - p05
    open_ev = 0.60 * min(1.0, dyn / 58.0) + 0.40 * min(1.0, dark_depth / 0.38)
    return float(np.clip((0.58 - open_ev) / 0.42, 0.0, 0.88))


# ---------------------------------------------------------------------------
# Main Single-Photo Studio Analyzer (Full Face · Eye · Wink · Mouth · Pitch · Scene!)
# ---------------------------------------------------------------------------

def analyze_single_photo_studio(item: reng.PhotoItem, item_idx: int, learner: Optional['StudioAILearner'] = None) -> PhotoCullResult:
    res = PhotoCullResult(
        item_idx=item_idx,
        filename=item.display_name,
        primary_path=item.primary_path,
        capture_ts=float(item.capture_ts or 0.0),
    )
    try:
        rgb = extract_culling_rgb(item, max_edge=1440)
    except Exception as exc:
        res.error_msg = str(exc)
        res.reason_vi = f"Lỗi đọc ảnh: {exc}"
        res.ai_keep = True
        res.decision_keep = True
        return res

    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    res.dhash = aic.compute_dhash64(rgb)
    res.phash = _compute_phash64(rgb)
    res.color_hist = _compute_hsv_signature(rgb)
    res.embed = aic.compute_visual_embedding(rgb)

    # Global Exposure & Dynamic Range
    p02, p10, p50, p90, p98 = [float(x) for x in np.percentile(gray, [2, 10, 50, 90, 98])]
    mean_luma = float(np.mean(gray))
    res.mean_luma = mean_luma
    res.dark_clip = float(np.mean(gray < 12))
    res.bright_clip = float(np.mean(gray > 251))

    exp_dev = 0.0
    if mean_luma < 75.0:
        exp_dev = (75.0 - mean_luma) * 0.95
    elif mean_luma > 195.0:
        exp_dev = (mean_luma - 195.0) * 1.25
    global_light = 96.0 - exp_dev - max(0.0, res.dark_clip - 0.16) * 65.0 - max(0.0, res.bright_clip - 0.15) * 90.0

    dr_spread = p98 - p02
    dr_score = 54.0 + (dr_spread / 245.0) * 44.0 - max(0.0, res.dark_clip - 0.14) * 55.0 - max(0.0, res.bright_clip - 0.14) * 65.0
    res.dynamic_range = round(float(np.clip(dr_score, 15.0, 99.0)), 1)

    col_s, has_cast = _score_color_quality(rgb)
    res.color = round(col_s, 1)
    res.cleanliness = round(_score_cleanliness_noise(gray), 1)
    if has_cast:
        res.sub_reasons.append("Ám màu")

    # Detect ALL Faces (up to 24 people)
    faces_raw, face_eng = _detect_all_faces_multiscale(rgb, learner=learner)
    engines_used = [face_eng]
    if res.embed is not None:
        engines_used.append("MobileNetV3")

    valid_faces = []
    if faces_raw:
        faces_by_area = sorted(faces_raw, key=lambda d: d["box"][2] * d["box"][3], reverse=True)[:24]
        min_face_h = max(20.0, h * 0.022)
        valid_faces = [f for f in faces_by_area if f["box"][3] >= min_face_h]
        valid_faces.sort(key=lambda d: d["box"][0] + d["box"][2] * 0.5)

    face_details: List[FaceDetail] = []
    used_fm, used_cnn = False, False
    head_cut_penalty = 0.0

    for idx_f, f in enumerate(valid_faces, 1):
        fx, fy, fw, fh = f["box"]
        rx, ry = f["r_eye"]
        lx, ly = f["l_eye"]
        nx, ny = f["nose"]
        rmx, rmy = f["r_mouth"]
        lmx, lmy = f["l_mouth"]

        eye_span = max(8.0, math.hypot(lx - rx, ly - ry))
        eye_angle_deg = math.degrees(math.atan2(ly - ry, max(1.0, lx - rx))) if (lx > rx) else 0.0
        eye_mid_x = 0.5 * (rx + lx)
        eye_mid_y = 0.5 * (ry + ly)
        mouth_mid_y = 0.5 * (rmy + lmy)

        # Signed yaw & YuNet pitch-down estimates
        yaw_signed = float((nx - eye_mid_x) / max(eye_span * 0.5, 4.0))
        yaw_ratio = abs(yaw_signed)
        yn_pitch_ratio = (ny - eye_mid_y) / max(6.0, mouth_mid_y - eye_mid_y)
        pitch_down = float(np.clip((yn_pitch_ratio - 0.56) / 0.18, 0.0, 1.0)) if face_eng == "YuNet" else 0.0
        gaze_offset = 0.0
        gaze_down = 0.0

        half_ew = eye_span * 0.44
        half_eh = eye_span * 0.32
        box_r = (max(0, int(rx - half_ew)), max(0, int(ry - half_eh)), min(w, int(rx + half_ew)), min(h, int(ry + half_eh)))
        box_l = (max(0, int(lx - half_ew)), max(0, int(ly - half_eh)), min(w, int(lx + half_ew)), min(h, int(ly + half_eh)))
        eye_r_tight, eye_l_tight = box_r, box_l

        mw_est = max(eye_span * 0.85, math.hypot(lmx - rmx, lmy - rmy))
        mcx, mcy = 0.5 * (rmx + lmx), 0.5 * (rmy + lmy)
        mouth_box = (
            max(0, int(mcx - mw_est * 0.60)),
            max(0, int(mcy - mw_est * 0.34)),
            min(w, int(mcx + mw_est * 0.60)),
            min(h, int(mcy + mw_est * 0.34)),
        )

        eye_l_poly_n: List[Tuple[float, float]] = []
        eye_r_poly_n: List[Tuple[float, float]] = []
        mouth_poly_n: List[Tuple[float, float]] = []
        iris_n: List[Tuple[float, float]] = []

        # Upright-Aligned 478-Point MediaPipe FaceMesh V2
        fm = aic.analyze_facemesh_478_full(rgb, f["box"], eye_angle_deg=eye_angle_deg)
        ear_l, ear_r, ear_avg = 0.28, 0.28, 0.28
        ear_prob_l, ear_prob_r = None, None
        mar = 0.08
        smile_lift = 0.0
        mouth_width_ratio = float(mw_est / max(16.0, fw))
        smile_asym = 0.0

        if fm is not None:
            fm_conf = float(fm.get("face_conf", 1.0))
            if fm_conf < 0.38 and float(f.get("score", 0.75)) < 0.84:
                continue  # MediaPipe FaceMesh V2 confirms this candidate is NOT a human face!
            used_fm = True
            box_l, box_r = fm["box_l"], fm["box_r"]
            eye_l_tight, eye_r_tight = fm["eye_l_tight"], fm["eye_r_tight"]
            mouth_box = fm["mouth_box"]
            ear_l = float(fm["ear_l"])
            ear_r = float(fm["ear_r"])
            ear_avg = float(fm["ear_avg"])
            ear_prob_l = float(np.clip((0.215 - ear_l) / 0.085, 0.0, 1.0))
            ear_prob_r = float(np.clip((0.215 - ear_r) / 0.085, 0.0, 1.0))

            mar = float(fm["mar"])
            smile_lift = float(fm["smile_lift"])
            smile_asym = float(fm["smile_asym"])
            mouth_width_ratio = float(fm.get("mouth_width_ratio", mouth_width_ratio))
            yaw_signed = float(fm.get("yaw_signed", yaw_signed))
            yaw_ratio = max(yaw_ratio * 0.35, float(fm["yaw_ratio"]))
            pitch_down = max(pitch_down * 0.5, float(fm.get("pitch_down", 0.0)))
            gaze_offset = float(fm["gaze_offset"])
            gaze_down = float(fm.get("gaze_down", 0.0))

            eye_l_poly_n = [(px / w, py / h) for (px, py) in fm["eye_l_poly"]]
            eye_r_poly_n = [(px / w, py / h) for (px, py) in fm["eye_r_poly"]]
            mouth_poly_n = [(px / w, py / h) for (px, py) in fm["mouth_outer_poly"]]
            iris_n = [(px / w, py / h) for (px, py) in fm["iris_pts"]]
        else:
            mouth_ang = math.degrees(math.atan2(lmy - rmy, max(1.0, lmx - rmx)))
            smile_asym = float(np.clip((abs(mouth_ang - eye_angle_deg) - 7.5) / 40.0, 0.0, 0.35)) if face_eng == "YuNet" else 0.0

        # Per-Eye EyeGuard CNN
        p_cl = aic.predict_eye_closed_cnn(rgb, box_l)
        p_cr = aic.predict_eye_closed_cnn(rgb, box_r)
        if p_cl is not None or p_cr is not None:
            used_cnn = True

        def _fuse_single_eye(ep: Optional[float], cp: Optional[float], box_e: Tuple[int, int, int, int]) -> float:
            if ep is not None and cp is not None:
                return 0.48 * ep + 0.52 * cp
            if cp is not None:
                return cp
            if ep is not None:
                return ep
            return _builtin_single_eye_blink(gray, box_e)

        is_extreme_profile = (yaw_ratio > 0.72)
        is_looking_cam = (yaw_ratio <= 0.52 and gaze_offset <= 0.25 and pitch_down < 0.45)
        is_looking_down = (pitch_down >= 0.42) or (gaze_down >= 0.48) or (pitch_down >= 0.30 and gaze_down >= 0.32)

        if is_extreme_profile:
            bp_l, bp_r, bp = 0.0, 0.0, 0.0
        else:
            bp_l = _fuse_single_eye(ear_prob_l, p_cl, box_l)
            bp_r = _fuse_single_eye(ear_prob_r, p_cr, box_r)
            bp = 0.58 * min(bp_l, bp_r) + 0.42 * max(bp_l, bp_r)

        # Smile quality score (combines upward corner lift + mouth horizontal width!)
        smile_score = float(np.clip(
            0.65 * ((smile_lift - 0.012) / 0.068) + 0.35 * ((mouth_width_ratio - 0.385) / 0.115),
            0.0, 1.0,
        ))
        is_open_talking = (not is_extreme_profile) and (mar >= 0.33 and smile_lift < 0.045)
        is_smiling = (smile_score >= 0.34 or smile_lift >= 0.036) and (not is_open_talking)

        # 4-State Eye Classification (including "Mắt mở mắt nhắm" = wink!)
        half_bp_floor = 0.60 if is_smiling else 0.55
        half_ear_floor = 0.148 if is_smiling else 0.162
        is_wink = (not is_extreme_profile) and (max(bp_l, bp_r) >= 0.60 and min(bp_l, bp_r) <= 0.42 and abs(bp_l - bp_r) >= 0.24)
        both_closed = (bp >= 0.66) or (ear_prob_l is not None and ear_avg < 0.130 and min(bp_l, bp_r) >= 0.52)

        if both_closed and not is_wink:
            eye_state = "closed"
        elif is_wink:
            eye_state = "wink"
        elif bp >= half_bp_floor or (ear_prob_l is not None and ear_avg < half_ear_floor and min(bp_l, bp_r) >= 0.44):
            eye_state = "half_open"
        else:
            eye_state = "open"

        # 4-State Mouth Classification
        is_frontal_mouth = (yaw_ratio <= 0.38)
        if is_frontal_mouth and smile_asym >= 0.185 and smile_lift < 0.055:
            mouth_state = "awkward_smile"
        elif is_open_talking:
            mouth_state = "open_talking"
        elif is_smiling:
            mouth_state = "good_smile"
        else:
            mouth_state = "neutral"

        # Exposure, Sharpness & Head-Clip Check (for Check-in mode!)
        x1, y1 = max(0, int(fx)), max(0, int(fy))
        x2, y2 = min(w, int(fx + fw)), min(h, int(fy + fh))
        f_roi = gray[y1:y2, x1:x2]
        f_luma = float(np.mean(f_roi)) if f_roi.size > 16 else mean_luma

        eye_sh = []
        for bx1, by1, bx2, by2 in (eye_l_tight, eye_r_tight):
            re = gray[by1:by2, bx1:bx2]
            if re.size >= 48:
                eye_sh.append(_sharp_roi(re))
        f_sharp_raw = max(eye_sh) if eye_sh else (_sharp_roi(f_roi) if f_roi.size >= 48 else 0.0)
        f_sharp_100 = round(float(np.clip(18.0 + (f_sharp_raw / 42.0) * 78.0, 12.0, 99.0)), 1)

        # Head clipped at top edge (forehead/top of head cut off)
        is_head_clip = (fy < fh * 0.03) and (fw * fh >= (w * h) * 0.005)
        if is_head_clip:
            head_cut_penalty = max(head_cut_penalty, 22.0)

        face_details.append(FaceDetail(
            index=idx_f,
            box_norm=(fx / w, fy / h, fw / w, fh / h),
            eye_l_norm=(eye_l_tight[0] / w, eye_l_tight[1] / h, eye_l_tight[2] / w, eye_l_tight[3] / h),
            eye_r_norm=(eye_r_tight[0] / w, eye_r_tight[1] / h, eye_r_tight[2] / w, eye_r_tight[3] / h),
            mouth_norm=(mouth_box[0] / w, mouth_box[1] / h, mouth_box[2] / w, mouth_box[3] / h),
            eye_l_poly=eye_l_poly_n,
            eye_r_poly=eye_r_poly_n,
            mouth_poly=mouth_poly_n,
            iris_norm=iris_n,
            is_primary_subject=True,
            ear_l=round(ear_l, 3),
            ear_r=round(ear_r, 3),
            ear_avg=round(ear_avg, 3),
            blink_prob_l=round(bp_l, 3),
            blink_prob_r=round(bp_r, 3),
            blink_prob=round(bp, 3),
            eye_state=eye_state,
            is_closed=(eye_state == "closed"),
            is_half_open=(eye_state == "half_open"),
            is_one_eye_wink=(eye_state == "wink"),
            mar=round(mar, 3),
            smile_lift=round(smile_lift, 3),
            mouth_width_ratio=round(mouth_width_ratio, 3),
            smile_score=round(smile_score, 3),
            is_smiling=is_smiling,
            smile_asym=round(smile_asym, 3),
            mouth_state=mouth_state,
            is_awkward_smile=(mouth_state == "awkward_smile"),
            is_open_talking=is_open_talking,
            yaw_signed=round(yaw_signed, 3),
            yaw_ratio=round(yaw_ratio, 3),
            pitch_down=round(pitch_down, 3),
            gaze_offset=round(gaze_offset, 3),
            gaze_down=round(gaze_down, 3),
            head_tilt_deg=round(eye_angle_deg, 1),
            is_looking_camera=is_looking_cam,
            is_looking_down=is_looking_down,
            is_looking_at_center=False,
            is_head_clipped=is_head_clip,
            is_intentional_eye_pose=False,
            face_luma=round(f_luma, 1),
            face_sharp_raw=round(f_sharp_raw, 1),
            face_sharpness=f_sharp_100,
            det_score=round(float(f.get("score", 0.85)), 3),
        ))

    for new_i, fd in enumerate(face_details, 1):
        fd.index = new_i
    if used_fm:
        engines_used.append("FaceMesh478")
    if used_cnn:
        engines_used.append("EyeCNN")
    res.ai_engines = "+".join(engines_used)

    # --- Focus-Plane Separation ---
    if face_details:
        max_area = max(fd.box_norm[2] * fd.box_norm[3] for fd in face_details)
        max_fsharp = max(fd.face_sharp_raw for fd in face_details)
        for fd in face_details:
            area = fd.box_norm[2] * fd.box_norm[3]
            is_tiny_bg = (area < max_area * 0.14) and (fd.face_sharp_raw < max_fsharp * 0.62)
            is_extreme_blur_bg = (len(face_details) >= 2) and (area < max_area * 0.35) and (fd.face_sharp_raw < max_fsharp * 0.45)
            fd.is_primary_subject = not (is_tiny_bg or is_extreme_blur_bg)

    res.faces = face_details
    primary_faces = [fd for fd in face_details if fd.is_primary_subject]
    if not primary_faces and face_details:
        primary_faces = [max(face_details, key=lambda d: d.box_norm[2] * d.box_norm[3])]
        primary_faces[0].is_primary_subject = True
    res.primary_face_count = len(primary_faces)

    # --- Multi-Subject Geometry: Detect "Nhìn xuống nhân vật ở giữa" & Couple Closeness! ---
    if len(primary_faces) >= 2:
        # Center focal point = face closest to horizontal center 0.5 (or weighted center of primary faces)
        center_face = min(primary_faces, key=lambda d: abs((d.box_norm[0] + d.box_norm[2] * 0.5) - 0.50))
        cx_mid = center_face.box_norm[0] + center_face.box_norm[2] * 0.5
        cy_mid = center_face.box_norm[1] + center_face.box_norm[3] * 0.5

        for fd in primary_faces:
            if fd is center_face:
                continue
            cx_i = fd.box_norm[0] + fd.box_norm[2] * 0.5
            cy_i = fd.box_norm[1] + fd.box_norm[3] * 0.5
            dx = cx_mid - cx_i
            dy = cy_mid - cy_i  # > 0 means center person is LOWER than fd!

            turning_inward = (dx > 0.05 and fd.yaw_signed >= 0.13) or (dx < -0.05 and fd.yaw_signed <= -0.13)
            looking_down_toward_mid = (dy > 0.025) and (fd.pitch_down >= 0.25 or fd.gaze_down >= 0.30 or fd.is_looking_down)
            if (turning_inward and (fd.pitch_down >= 0.20 or fd.gaze_down >= 0.25 or abs(fd.yaw_signed) >= 0.22)) or looking_down_toward_mid:
                fd.is_looking_at_center = True

        if len(primary_faces) == 2:
            f1, f2 = primary_faces[0], primary_faces[1]
            c1x, c1y = f1.box_norm[0] + f1.box_norm[2] * 0.5, f1.box_norm[1] + f1.box_norm[3] * 0.5
            c2x, c2y = f2.box_norm[0] + f2.box_norm[2] * 0.5, f2.box_norm[1] + f2.box_norm[3] * 0.5
            avg_fw = max(0.04, 0.5 * (f1.box_norm[2] + f2.box_norm[2]))
            d_norm = math.hypot(c2x - c1x, c2y - c1y) / avg_fw
            res.couple_closeness = round(float(np.clip((3.6 - d_norm) / 2.4, 0.0, 1.0)), 3)
            # Also mark couple facing each other as center-focused!
            if (f1.yaw_signed >= 0.14 and f2.yaw_signed <= -0.14):
                f1.is_looking_at_center = True
                f2.is_looking_at_center = True

    # --- Scene & Subject Type Auto-Classification ---
    n_prim = len(primary_faces)
    if n_prim == 0:
        res.scene_type = "scene"
        res.scene_label_vi = "Bối cảnh / Chi tiết"
    elif n_prim == 1:
        res.scene_type = "solo_pose"
        res.scene_label_vi = "Chân dung Đơn · Tạo dáng"
    elif n_prim == 2:
        res.scene_type = "couple_pose"
        res.scene_label_vi = "Đôi Dâu Rể · Tạo dáng" if res.couple_closeness >= 0.25 else "Chụp Đôi · Tạo dáng"
    else:
        n_cf = sum(1 for fd in primary_faces if fd.is_looking_at_center or fd.is_looking_down)
        cf_ratio = n_cf / float(n_prim)
        if cf_ratio >= 0.42:
            res.scene_type = "candid_center"
            res.scene_label_vi = f"Hướng vào tâm / Nhìn xuống ({n_prim} người)"
        else:
            res.scene_type = "checkin"
            res.scene_label_vi = f"Ảnh Check-in ({n_prim} người)"

    # Face-First Lighting Score
    if primary_faces:
        mean_fluma = float(np.mean([fd.face_luma for fd in primary_faces]))
        res.face_darkness = round(float(np.clip((64.0 - min(fd.face_luma for fd in primary_faces)) / 42.0, 0.0, 1.0)), 3)
        f_dev = (72.0 - mean_fluma) * 1.15 if mean_fluma < 72.0 else ((mean_fluma - 218.0) * 1.60 if mean_fluma > 218.0 else 0.0)
        face_light_score = 96.0 - f_dev - max(0.0, res.bright_clip - 0.18) * 80.0
        res.lighting = round(float(np.clip(0.70 * face_light_score + 0.30 * global_light, 12.0, 99.0)), 1)
    else:
        res.lighting = round(float(np.clip(global_light, 12.0, 99.0)), 1)

    # Subject Sharpness
    if primary_faces:
        ws = sum(fd.box_norm[2] * fd.box_norm[3] for fd in primary_faces) + 1e-6
        sharp_raw = sum(fd.face_sharp_raw * (fd.box_norm[2] * fd.box_norm[3]) for fd in primary_faces) / ws
        sharp_raw = 0.65 * max(fd.face_sharp_raw for fd in primary_faces) + 0.35 * sharp_raw
    else:
        tiles = []
        th, tw = max(16, h // 4), max(16, w // 4)
        for r in range(4):
            for c in range(4):
                tiles.append(_sharp_roi(gray[r * th:(r + 1) * th, c * tw:(c + 1) * tw]))
        tiles.sort(reverse=True)
        sharp_raw = float(np.mean(tiles[:3]))

    res.sharpness_raw = round(sharp_raw, 1)
    res.sharpness = round(float(np.clip(18.0 + (sharp_raw / 42.0) * 78.0, 12.0, 98.0)), 1)

    # Pose & Subject Aggregate Metrics
    if primary_faces:
        res.max_blink_prob = max(fd.blink_prob for fd in primary_faces)
        res.max_smile_asym = max(fd.smile_asym for fd in primary_faces)
        res.max_mouth_mar = max(fd.mar for fd in primary_faces)
        res.max_smile_score = max(fd.smile_score for fd in primary_faces)
        res.max_pitch_down = max(fd.pitch_down for fd in primary_faces)
        res.max_head_tilt = round(max(abs(fd.head_tilt_deg) for fd in primary_faces), 1)
        res.center_focus_ratio = round(
            sum(1 for fd in primary_faces if fd.is_looking_at_center or fd.is_looking_down) / float(len(primary_faces)), 3
        )
        res.gaze_away_ratio = round(sum(1 for fd in primary_faces if not fd.is_looking_camera) / float(len(primary_faces)), 3)
        res.has_one_eye_wink = any(fd.is_one_eye_wink for fd in primary_faces)
        res.has_head_clipped = any(fd.is_head_clipped for fd in primary_faces)

    # Composition
    comp = 93.0 - head_cut_penalty
    if primary_faces:
        main_f = max(primary_faces, key=lambda d: d.box_norm[2] * d.box_norm[3])
        cx_f = main_f.box_norm[0] + main_f.box_norm[2] * 0.5
        if cx_f < 0.06 or cx_f > 0.94:
            comp -= 15.0
    res.composition = round(float(np.clip(comp, 20.0, 98.0)), 1)

    # Compute initial face_score & total_score (will be refined cleanly in apply_studio_cull_decisions!)
    _refresh_face_summaries_and_scores(res, smart_pose_mode=True, allow_pose_closed_eyes=True, ignore_looking_down=True)
    return res


def _is_intentional_solo_couple_eye_pose(
    fd: FaceDetail,
    res: PhotoCullResult,
    prim: List[FaceDetail],
    allow_pose_closed_eyes: bool,
) -> bool:
    """
    Determines whether closed / half-open / wink (1 open, 1 closed) eyes in a Solo or Couple
    photo is an INTENTIONAL aesthetic pose rather than an accidental blink:
      - Smiling mouth (cười đẹp / mỉm cười) + (nhắm mắt / mắt mở hé / mắt mở mắt nhắm) -> KEEP!
      - Couple romantic closeness (tựa sát nhau / hôn má) OR tilted artistic pose with serene closed lips -> KEEP!
      - Couple '1 người mở mắt · 1 người nhắm mắt cười' -> KEEP!
    """
    if not allow_pose_closed_eyes:
        return False
    if res.scene_type not in ("solo_pose", "couple_pose"):
        return False
    if fd.is_open_talking:
        return False

    has_eye_pose = (fd.is_closed or fd.is_half_open or fd.is_one_eye_wink)
    if not has_eye_pose:
        return False

    # Rule 1: Mouth is smiling (cười đẹp / mỉm cười) -> ALWAYS keep posed closed / half-open / wink!
    if fd.is_smiling or fd.smile_score >= 0.30:
        return True

    # Rule 2: Couple pose where the other partner is open-eyed OR smiling, or couple is standing close/leaning in
    if res.scene_type == "couple_pose":
        other_open = any((o is not fd) and (not o.is_closed) for o in prim)
        other_smiling = any((o is not fd) and o.is_smiling for o in prim)
        if res.couple_closeness >= 0.42 and fd.mar < 0.14:
            return True
        if other_open and (fd.mar < 0.14 or other_smiling):
            return True

    # Rule 3: Artistic tilted head pose (|tilt| >= 7.5 deg) with serene closed mouth
    if abs(fd.head_tilt_deg) >= 7.5 and fd.mar < 0.13:
        return True

    return False


def _refresh_face_summaries_and_scores(
    res: PhotoCullResult,
    smart_pose_mode: bool = True,
    allow_pose_closed_eyes: bool = True,
    ignore_looking_down: bool = True,
) -> None:
    prim = [fd for fd in res.faces if fd.is_primary_subject]
    is_pose_scene = smart_pose_mode and (res.scene_type in ("solo_pose", "couple_pose"))

    for fd in res.faces:
        fd.is_intentional_eye_pose = (
            _is_intentional_solo_couple_eye_pose(fd, res, prim, allow_pose_closed_eyes)
            if (is_pose_scene and fd.is_primary_subject) else False
        )
        protected_look = ignore_looking_down and (fd.is_looking_down or fd.is_looking_at_center)

        if protected_look and (fd.is_closed or fd.is_half_open):
            eye_lbl = "Nhìn vào giữa" if fd.is_looking_at_center else "Nhìn xuống"
        elif fd.is_intentional_eye_pose:
            if fd.is_one_eye_wink:
                eye_lbl = "Tạo dáng nháy mắt"
            elif fd.is_half_open:
                eye_lbl = "Tạo dáng mắt hé"
            else:
                eye_lbl = "Tạo dáng nhắm mắt"
        else:
            eye_lbl = {
                "closed": "Nhắm mắt",
                "half_open": "Mắt hé",
                "wink": "Mắt mở mắt nhắm",
                "open": "Mở mắt",
            }.get(fd.eye_state, "Mở mắt")

        mouth_lbl = {
            "awkward_smile": "Cười lệch",
            "open_talking": "Mở miệng nói",
            "good_smile": "Cười đẹp",
            "neutral": "Bình thường",
        }.get(fd.mouth_state, "Bình thường")

        if fd.is_looking_at_center:
            gaze_lbl = "Hướng vào tâm"
        elif fd.is_looking_down:
            gaze_lbl = "Cúi nhìn xuống"
        else:
            gaze_lbl = "Nhìn camera" if fd.is_looking_camera else "Nghiêng mặt"

        parts = [eye_lbl, mouth_lbl, gaze_lbl]
        if fd.is_head_clipped and res.scene_type == "checkin":
            parts.append("Cắt đầu")
        if fd.face_luma < 56.0:
            parts.append("Mặt tối")
        if not fd.is_primary_subject:
            parts.append("(Nền mờ)")
        fd.summary_vi = " · ".join(parts)

    # Recompute face_score & total_score respecting Pose & Gaze-Down protection!
    if prim:
        per_face_scores = []
        for fd in prim:
            protected_look = ignore_looking_down and (fd.is_looking_down or fd.is_looking_at_center)
            if fd.is_closed and (not protected_look) and (not fd.is_intentional_eye_pose):
                fs = max(0.0, 18.0 - (fd.blink_prob - 0.66) * 45.0)
            else:
                fs = 95.0
                if fd.is_intentional_eye_pose:
                    fs = 92.0 if fd.is_smiling else 86.0
                elif protected_look:
                    fs = 90.0 if fd.is_smiling else 86.0
                else:
                    if fd.is_half_open:
                        fs -= 14.0
                    if fd.is_one_eye_wink:
                        fs -= 18.0
                if fd.is_awkward_smile:
                    fs -= 14.0
                if fd.is_open_talking:
                    fs -= 22.0
                if fd.is_smiling:
                    fs = min(99.0, fs + 4.0)
                if fd.is_head_clipped and res.scene_type == "checkin":
                    fs -= 24.0
                if (not fd.is_looking_camera) and (not protected_look) and (not is_pose_scene):
                    fs -= 10.0
                if fd.face_luma < 56.0:
                    fs -= (56.0 - fd.face_luma) * 0.9
            per_face_scores.append(float(np.clip(fs, 0.0, 99.0)))
        res.face_score = round(min(per_face_scores) * 0.70 + float(np.mean(per_face_scores)) * 0.30, 1)
        tot = (
            0.22 * res.sharpness
            + 0.14 * res.lighting
            + 0.10 * res.color
            + 0.07 * res.cleanliness
            + 0.07 * res.dynamic_range
            + 0.30 * res.face_score
            + 0.10 * res.composition
        )
    else:
        res.face_score = round(min(92.0, res.sharpness * 0.55 + res.lighting * 0.45), 1)
        tot = (
            0.34 * res.sharpness
            + 0.20 * res.lighting
            + 0.14 * res.color
            + 0.10 * res.cleanliness
            + 0.12 * res.dynamic_range
            + 0.10 * res.composition
        )
    res.total_score = round(float(np.clip(tot, 5.0, 99.0)), 1)


# ---------------------------------------------------------------------------
# Burst Grouping + Pose/Subject Context-Aware Culling Decisions
# ---------------------------------------------------------------------------

def _is_similar_pair(a: PhotoCullResult, b: PhotoCullResult, sensitivity: str) -> bool:
    cos_thr = {"low": 0.90, "medium": 0.85, "high": 0.79}.get(sensitivity, 0.85)
    hist_thr = {"low": 0.93, "medium": 0.88, "high": 0.82}.get(sensitivity, 0.88)
    dham_thr = {"low": 6, "medium": 9, "high": 12}.get(sensitivity, 9)
    pham_thr = {"low": 7, "medium": 11, "high": 15}.get(sensitivity, 11)

    dt = abs(b.capture_ts - a.capture_ts) if (a.capture_ts > 0 and b.capture_ts > 0) else 0.0
    if dt > 90.0:
        cos_thr = min(0.96, cos_thr + 0.08)
        hist_thr = min(0.97, hist_thr + 0.07)
        dham_thr = max(4, dham_thr - 3)
        pham_thr = max(5, pham_thr - 4)

    sim = aic.cosine_similarity_fp16(a.embed, b.embed)
    if sim is not None:
        return sim >= cos_thr

    dham = (int(a.dhash) ^ int(b.dhash)).bit_count()
    pham = (int(a.phash) ^ int(b.phash)).bit_count()
    hist_sim = float(np.dot(a.color_hist, b.color_hist)) if (a.color_hist is not None and b.color_hist is not None) else 0.0
    return (dham <= dham_thr and pham <= pham_thr and hist_sim >= hist_thr)


def build_feature_vector(r: PhotoCullResult) -> List[float]:
    prim = [fd for fd in r.faces if fd.is_primary_subject]
    has_half = 1.0 if any(fd.is_half_open for fd in prim) else 0.0
    return [
        float(r.sharpness),
        float(r.lighting),
        float(r.color),
        float(r.cleanliness),
        float(r.dynamic_range),
        float(r.face_score),
        float(r.composition),
        float(r.max_blink_prob),
        has_half,
        1.0 if r.has_one_eye_wink else 0.0,
        float(r.max_smile_score),
        float(r.max_smile_asym),
        float(r.max_mouth_mar),
        float(r.max_pitch_down),
        float(r.center_focus_ratio),
        float(r.gaze_away_ratio),
        float(r.face_darkness),
        1.0 if r.scene_type == "solo_pose" else 0.0,
        1.0 if r.scene_type == "couple_pose" else 0.0,
        1.0 if r.scene_type == "checkin" else 0.0,
        float(r.couple_closeness),
        float(min(1.0, r.max_head_tilt / 30.0)),
        1.0 if r.has_head_clipped else 0.0,
        1.0 if (r.group_id >= 0 and not r.is_best_in_group) else 0.0,
    ]


def recompute_scene_after_faces_changed(
    res: PhotoCullResult,
    smart_pose_mode: bool = True,
    allow_pose_closed_eyes: bool = True,
    ignore_looking_down: bool = True,
) -> None:
    """Re-indexes faces, recalculates scene_type, couple closeness, face_score & total_score after removing a false face."""
    for new_i, fd in enumerate(res.faces, 1):
        fd.index = new_i
        fd.is_looking_at_center = False

    primary_faces = [fd for fd in res.faces if fd.is_primary_subject]
    if not primary_faces and res.faces:
        primary_faces = [max(res.faces, key=lambda d: d.box_norm[2] * d.box_norm[3])]
        primary_faces[0].is_primary_subject = True
    res.primary_face_count = len(primary_faces)
    res.couple_closeness = 0.0

    if len(primary_faces) >= 2:
        center_face = min(primary_faces, key=lambda d: abs((d.box_norm[0] + d.box_norm[2] * 0.5) - 0.50))
        cx_mid = center_face.box_norm[0] + center_face.box_norm[2] * 0.5
        cy_mid = center_face.box_norm[1] + center_face.box_norm[3] * 0.5
        for fd in primary_faces:
            if fd is center_face:
                continue
            cx_i = fd.box_norm[0] + fd.box_norm[2] * 0.5
            cy_i = fd.box_norm[1] + fd.box_norm[3] * 0.5
            dx = cx_mid - cx_i
            dy = cy_mid - cy_i
            turning_inward = (dx > 0.05 and fd.yaw_signed >= 0.13) or (dx < -0.05 and fd.yaw_signed <= -0.13)
            looking_down_toward_mid = (dy > 0.025) and (fd.pitch_down >= 0.25 or fd.gaze_down >= 0.30 or fd.is_looking_down)
            if (turning_inward and (fd.pitch_down >= 0.20 or fd.gaze_down >= 0.25 or abs(fd.yaw_signed) >= 0.22)) or looking_down_toward_mid:
                fd.is_looking_at_center = True
        if len(primary_faces) == 2:
            f1, f2 = primary_faces[0], primary_faces[1]
            c1x, c1y = f1.box_norm[0] + f1.box_norm[2] * 0.5, f1.box_norm[1] + f1.box_norm[3] * 0.5
            c2x, c2y = f2.box_norm[0] + f2.box_norm[2] * 0.5, f2.box_norm[1] + f2.box_norm[3] * 0.5
            avg_fw = max(0.04, 0.5 * (f1.box_norm[2] + f2.box_norm[2]))
            d_norm = math.hypot(c2x - c1x, c2y - c1y) / avg_fw
            res.couple_closeness = round(float(np.clip((3.6 - d_norm) / 2.4, 0.0, 1.0)), 3)
            if f1.yaw_signed >= 0.14 and f2.yaw_signed <= -0.14:
                f1.is_looking_at_center = True
                f2.is_looking_at_center = True

    n_prim = len(primary_faces)
    if n_prim == 0:
        res.scene_type = "scene"
        res.scene_label_vi = "Bối cảnh / Chi tiết"
        res.max_blink_prob = 0.0
        res.max_smile_asym = 0.0
        res.max_mouth_mar = 0.0
        res.max_smile_score = 0.0
        res.max_pitch_down = 0.0
        res.max_head_tilt = 0.0
        res.center_focus_ratio = 0.0
        res.gaze_away_ratio = 0.0
        res.has_one_eye_wink = False
        res.has_head_clipped = False
    else:
        if n_prim == 1:
            res.scene_type = "solo_pose"
            res.scene_label_vi = "Chân dung Đơn · Tạo dáng"
        elif n_prim == 2:
            res.scene_type = "couple_pose"
            res.scene_label_vi = "Đôi Dâu Rể · Tạo dáng" if res.couple_closeness >= 0.25 else "Chụp Đôi · Tạo dáng"
        else:
            n_cf = sum(1 for fd in primary_faces if fd.is_looking_at_center or fd.is_looking_down)
            if (n_cf / float(n_prim)) >= 0.42:
                res.scene_type = "candid_center"
                res.scene_label_vi = f"Hướng vào tâm / Nhìn xuống ({n_prim} người)"
            else:
                res.scene_type = "checkin"
                res.scene_label_vi = f"Ảnh Check-in ({n_prim} người)"
        res.max_blink_prob = max(fd.blink_prob for fd in primary_faces)
        res.max_smile_asym = max(fd.smile_asym for fd in primary_faces)
        res.max_mouth_mar = max(fd.mar for fd in primary_faces)
        res.max_smile_score = max(fd.smile_score for fd in primary_faces)
        res.max_pitch_down = max(fd.pitch_down for fd in primary_faces)
        res.max_head_tilt = round(max(abs(fd.head_tilt_deg) for fd in primary_faces), 1)
        res.center_focus_ratio = round(
            sum(1 for fd in primary_faces if fd.is_looking_at_center or fd.is_looking_down) / float(n_prim), 3
        )
        res.gaze_away_ratio = round(sum(1 for fd in primary_faces if not fd.is_looking_camera) / float(n_prim), 3)
        res.has_one_eye_wink = any(fd.is_one_eye_wink for fd in primary_faces)
        res.has_head_clipped = any(fd.is_head_clipped for fd in primary_faces)

    _refresh_face_summaries_and_scores(
        res,
        smart_pose_mode=smart_pose_mode,
        allow_pose_closed_eyes=allow_pose_closed_eyes,
        ignore_looking_down=ignore_looking_down,
    )
    res.feature_vec = build_feature_vector(res)


def apply_studio_cull_decisions(
    results: List[PhotoCullResult],
    sensitivity: str = "medium",
    check_dup: bool = True,
    check_blink: bool = True,
    check_mouth: bool = True,
    check_blur: bool = True,
    check_exposure: bool = True,
    check_color_cast: bool = False,
    smart_pose_mode: bool = True,
    allow_pose_closed_eyes: bool = True,
    ignore_looking_down: bool = True,
    learner: Optional["StudioAILearner"] = None,
) -> Tuple[List[CullGroup], Dict[str, Any]]:
    """
    Context-Aware Culling Decisions:
      - Re-evaluates face summaries & scores live whenever toggles change!
      - Check-in groups (>=3 facing camera): strictly checks Eyes, Mouth & Head clipping!
      - Looking down / toward center subject: NEVER falsely flagged as closed eyes!
      - Solo & Couple Bride/Groom poses (1-2 subjects): keeps intentional closed eyes, dreamy
        half-open eyes, and playful wink / 1-open-1-closed couple poses when smiling or posing!
    """
    # Refresh pose-aware face scores & badges first
    for r in results:
        if not r.error_msg:
            _refresh_face_summaries_and_scores(
                r,
                smart_pose_mode=smart_pose_mode,
                allow_pose_closed_eyes=allow_pose_closed_eyes,
                ignore_looking_down=ignore_looking_down,
            )

    all_sh = [r.sharpness for r in results if not r.error_msg]
    shoot_p70 = float(np.percentile(all_sh, 70)) if len(all_sh) >= 4 else 65.0
    rel_blur_mult = {"low": 0.44, "medium": 0.52, "high": 0.62}.get(sensitivity, 0.52)
    abs_blur_cap = {"low": 24.0, "medium": 30.0, "high": 38.0}.get(sensitivity, 30.0)
    blur_thr = min(abs_blur_cap, shoot_p70 * rel_blur_mult)

    blink_thr = {"low": 0.72, "medium": 0.66, "high": 0.56}.get(sensitivity, 0.66)
    half_thr = {"low": 0.63, "medium": 0.56, "high": 0.48}.get(sensitivity, 0.56)
    awk_thr = {"low": 0.240, "medium": 0.195, "high": 0.155}.get(sensitivity, 0.195)
    dark_thr = {"low": 30.0, "medium": 38.0, "high": 46.0}.get(sensitivity, 38.0)
    over_clip_thr = {"low": 0.34, "medium": 0.25, "high": 0.18}.get(sensitivity, 0.25)

    for r in results:
        r.group_id = -1
        r.group_size = 1
        r.is_best_in_group = False

    def _has_bad_blink(r: PhotoCullResult) -> bool:
        prim = [fd for fd in r.faces if fd.is_primary_subject]
        for fd in prim:
            if ignore_looking_down and (fd.is_looking_down or fd.is_looking_at_center):
                continue
            if fd.is_intentional_eye_pose:
                continue
            if fd.blink_prob >= blink_thr:
                return True
        return False

    # Step 1: Burst / Duplicate Grouping
    groups: List[CullGroup] = []
    n = len(results)
    dup_gid = 0
    single_num = 0

    if check_dup:
        i = 0
        while i < n:
            cluster = [i]
            j = i + 1
            while j < n and (j - i) <= 18:
                if _is_similar_pair(results[i], results[j], sensitivity):
                    cluster.append(j)
                else:
                    break
                j += 1

            if len(cluster) >= 2:
                for k in cluster:
                    results[k].group_id = dup_gid
                    results[k].group_size = len(cluster)
                best_k = max(
                    cluster,
                    key=lambda k: (
                        0 if (check_blink and _has_bad_blink(results[k])) else 1,
                        0 if (check_mouth and any(fd.is_open_talking for fd in results[k].faces if fd.is_primary_subject)) else 1,
                        0 if (check_blur and results[k].sharpness < blur_thr) else 1,
                        results[k].total_score,
                        results[k].max_smile_score,
                        results[k].sharpness,
                    ),
                )
                results[best_k].is_best_in_group = True
                groups.append(CullGroup(group_id=dup_gid, display_num=dup_gid + 1, is_duplicate_group=True, item_indices=cluster))
                dup_gid += 1
                i = cluster[-1] + 1
            else:
                single_num += 1
                groups.append(CullGroup(group_id=-single_num, display_num=single_num, is_duplicate_group=False, item_indices=[i]))
                i += 1
    else:
        for i in range(n):
            single_num += 1
            groups.append(CullGroup(group_id=-single_num, display_num=single_num, is_duplicate_group=False, item_indices=[i]))

    # Step 2: Context-Aware Decisions & Clear Vietnamese Reasons
    for r in results:
        r.feature_vec = build_feature_vector(r)
        defects: List[str] = []

        prim = [fd for fd in r.faces if fd.is_primary_subject]
        n_f = len(prim)
        is_pose_scene = smart_pose_mode and (r.scene_type in ("solo_pose", "couple_pose"))
        is_checkin = (r.scene_type == "checkin")
        is_dup_discard = (r.group_id >= 0 and not r.is_best_in_group)

        # Count REAL (non-protected, non-intentional) eye issues!
        bad_closed = 0
        bad_half = 0
        intentional_poses = []
        looking_down_cnt = 0

        for fd in prim:
            if ignore_looking_down and (fd.is_looking_down or fd.is_looking_at_center):
                looking_down_cnt += 1
                continue
            if fd.is_intentional_eye_pose:
                intentional_poses.append(fd)
                continue
            if fd.blink_prob >= blink_thr:
                bad_closed += 1
            elif (half_thr <= fd.blink_prob < blink_thr) or (fd.is_one_eye_wink and is_checkin):
                bad_half += 1

        n_awk = sum(1 for fd in prim if fd.yaw_ratio <= 0.38 and fd.smile_asym >= awk_thr and fd.smile_lift < 0.055)
        n_awk_severe = sum(1 for fd in prim if fd.yaw_ratio <= 0.38 and fd.smile_asym >= 0.245 and fd.smile_lift < 0.045)
        n_talk = sum(1 for fd in prim if fd.is_open_talking)
        n_dark_f = sum(1 for fd in prim if fd.face_luma < 50.0)
        n_head_clip = sum(1 for fd in prim if fd.is_head_clipped)

        if check_blink and n_f > 0:
            if bad_closed > 0:
                defects.append(f"{bad_closed}/{n_f} người nhắm mắt")
            elif bad_half > 0 and (is_dup_discard or (is_checkin and sensitivity == "high")):
                defects.append(f"{bad_half}/{n_f} người mắt hé")

        if check_mouth and n_f > 0:
            if n_talk > 0:
                defects.append(f"{n_talk}/{n_f} người mở miệng nói")
            elif (n_awk_severe > 0) or (n_awk > 0 and (is_dup_discard or (is_checkin and sensitivity != "low") or sensitivity == "high")):
                defects.append(f"{max(n_awk, n_awk_severe)}/{n_f} người cười lệch")

        # Strict Head-Clipping Check specifically for Check-in group photos!
        if is_checkin and n_head_clip > 0:
            defects.append(f"{n_head_clip}/{n_f} người bị cắt đầu")

        if check_blur and r.sharpness < blur_thr:
            defects.append("Ảnh bị mờ / mất nét")

        if check_exposure:
            if r.bright_clip > over_clip_thr or r.mean_luma > 228.0:
                defects.append("Ảnh cháy sáng")
            elif n_f > 0 and n_dark_f == n_f and r.lighting < dark_thr + 8.0:
                defects.append(f"{n_dark_f}/{n_f} khuôn mặt thiếu sáng")
            elif n_f == 0 and r.lighting < dark_thr:
                defects.append("Ảnh thiếu sáng")

        if check_color_cast and ("Ám màu" in r.sub_reasons or r.color < 50.0):
            defects.append("Có thể ám màu, cân bằng trắng lệch")

        # Positive Keep Reason (explains clearly WHY pose / looking-down shots were kept!)
        if is_dup_discard:
            ai_keep = False
            if defects:
                reason = "Theo kèm dưới giữ trong loạt; " + "; ".join(defects[:2])
            else:
                reason = "Trùng lặp — đã giữ ảnh đẹp hơn trong nhóm"
        elif defects:
            ai_keep = False
            if len(defects) == 1 and "nhắm mắt" in defects[0]:
                reason = f"Loại — chủ yếu do {defects[0]}"
            else:
                reason = "Loại — " + "; ".join(defects[:2])
        else:
            ai_keep = True
            if intentional_poses:
                if any(fd.is_one_eye_wink for fd in intentional_poses):
                    reason = "Tạo dáng nháy mắt / mắt mở mắt nhắm — Giữ"
                elif r.scene_type == "couple_pose" and any(not fd.is_closed for fd in prim):
                    reason = "Đôi dâu rể (tạo dáng 1 mở · 1 nhắm) — Giữ"
                elif any(fd.is_half_open for fd in intentional_poses):
                    reason = "Tạo dáng mắt mở hé · Cười đẹp — Giữ"
                else:
                    reason = "Tạo dáng nhắm mắt · Biểu cảm đẹp — Giữ"
            elif looking_down_cnt > 0 and any(fd.blink_prob >= 0.45 for fd in prim if fd.is_looking_down or fd.is_looking_at_center):
                reason = "Nhìn xuống / Hướng vào tâm — Giữ"
            elif r.is_best_in_group:
                reason = "Ảnh đẹp nhất nhóm — Giữ"
            else:
                reason = "Ảnh đạt chuẩn — Giữ"

        # Check Taught Unrejectable Moments Memory (Khoảnh khắc không thể loại!)
        if learner is not None and (not is_dup_discard) and (not ai_keep):
            matched_note = learner.match_protected_moment(r.embed)
            if matched_note:
                ai_keep = True
                reason = f"★ Khoảnh khắc đã dạy AI giữ: {matched_note}"

        # Apply Studio Learned Model weights (learns both Pose & Subject context!)
        if learner is not None and learner.is_trained():
            p_keep = learner.predict_keep_prob(r.feature_vec)
            if p_keep is not None:
                if (not is_dup_discard) and (not defects) and p_keep < 0.30:
                    ai_keep = False
                    reason = f"Loại theo gu Studio AI (v{learner.version} · {int(p_keep*100)}%)"
                elif (not is_dup_discard) and (len(defects) == 1) and p_keep > 0.75:
                    ai_keep = True
                    reason = f"Giữ theo gu Studio AI (v{learner.version} · {int(p_keep*100)}%)"

        r.ai_keep = ai_keep
        if not r.user_overridden:
            r.decision_keep = ai_keep
            r.reason_vi = reason

    n_keep = sum(1 for r in results if r.decision_keep)
    n_rej = len(results) - n_keep
    avg_score = round(float(np.mean([r.total_score for r in results])), 1) if results else 0.0
    reason_counts = Counter(r.reason_vi for r in results if not r.decision_keep)

    summary = {
        "total": len(results),
        "keep": n_keep,
        "reject": n_rej,
        "keep_pct": round((n_keep / max(1, len(results))) * 100.0, 1),
        "avg_score": avg_score,
        "dup_groups": dup_gid,
        "shoot_sharp_ref": round(shoot_p70, 1),
        "blur_thr_used": round(blur_thr, 1),
        "reason_counts": dict(reason_counts.most_common()),
    }
    return groups, summary


# ---------------------------------------------------------------------------
# Safe Non-Destructive Approve -> Move Rejected to <Folder>\Rejected (+ Undo!)
# ---------------------------------------------------------------------------

def approve_move_rejected(
    items: List[reng.PhotoItem],
    results: List[PhotoCullResult],
    base_folder: str,
    rejected_subfolder: str = "Rejected",
) -> Tuple[int, int, str, List[Tuple[str, str]]]:
    rej_dir = os.path.join(base_folder, rejected_subfolder)
    os.makedirs(rej_dir, exist_ok=True)
    moved_pairs: List[Tuple[str, str]] = []
    ok_c, fail_c = 0, 0

    for r in results:
        if r.decision_keep:
            continue
        if r.item_idx < 0 or r.item_idx >= len(items):
            continue
        it = items[r.item_idx]
        try:
            files = []
            if it.raw_path and os.path.isfile(it.raw_path):
                files.append(it.raw_path)
            if it.jpg_path and os.path.isfile(it.jpg_path):
                files.append(it.jpg_path)
            xp = os.path.splitext(it.primary_path)[0] + ".xmp"
            if os.path.isfile(xp):
                files.append(xp)

            any_moved = False
            for src in files:
                dst = os.path.join(rej_dir, os.path.basename(src))
                if os.path.exists(dst):
                    st, ex = os.path.splitext(dst)
                    dst = f"{st}_{uuid.uuid4().hex[:4]}{ex}"
                shutil.move(src, dst)
                moved_pairs.append((src, dst))
                any_moved = True
            if any_moved:
                ok_c += 1
        except Exception:
            fail_c += 1

    return ok_c, fail_c, rej_dir, moved_pairs


def undo_move_rejected(moved_pairs: List[Tuple[str, str]]) -> int:
    restored = 0
    for orig_src, cur_dst in reversed(moved_pairs):
        if os.path.isfile(cur_dst) and not os.path.exists(orig_src):
            try:
                os.makedirs(os.path.dirname(orig_src), exist_ok=True)
                shutil.move(cur_dst, orig_src)
                restored += 1
            except Exception:
                pass
    return restored


# ---------------------------------------------------------------------------
# Persistent Analytics & 24-Feature Pose+Subject Self-Learner ("AI học từ studio")
# ---------------------------------------------------------------------------

class StudioAILearner:
    def __init__(self, db_path: Optional[str] = None):
        self.portable_dir = reng.get_portable_ai_memory_dir()
        self.profile_dir = reng.get_profile_ai_memory_dir()
        if db_path is not None:
            self.db_path = db_path
            self.mirror_paths: List[str] = []
        else:
            self.db_path = os.path.join(self.portable_dir, "ai_studio_db.json")
            self.mirror_paths = [
                os.path.join(self.profile_dir, "ai_studio_db.json"),
                os.path.join(reng.get_app_data_dir(), "ai_studio_db.json"),
            ]
        self.data: Dict[str, Any] = self._load_and_sync_all()

    def _default_db(self) -> Dict[str, Any]:
        return {
            "sessions": [],
            "samples": [],
            "teach_notes": [],     # Hand-typed Vietnamese reasons & tags taught by the photographer!
            "false_faces": [],     # Learned non-face object visual signatures (flowers, hands, lace)
            "moments": [],         # Learned "Khoảnh khắc không thể loại" visual embeddings + notes
            "model": {
                "version": 0,
                "trained_samples": 0,
                "cv_accuracy": 0.0,
                "mean": [],
                "std": [],
                "weights": [],
                "bias": 0.0,
                "trained_at": "",
            },
        }

    def _read_db_file(self, path: str) -> Optional[Dict[str, Any]]:
        if not path or not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                base = self._default_db()
                base.update(raw)
                base["samples"] = [x for x in base.get("samples", []) if len(x.get("x", [])) == len(FEATURE_NAMES)]
                if len(base.get("model", {}).get("weights", [])) != len(FEATURE_NAMES):
                    base["model"] = self._default_db()["model"]
                for list_k in ("teach_notes", "false_faces", "moments", "sessions"):
                    if not isinstance(base.get(list_k), list):
                        base[list_k] = []
                return base
        except Exception:
            pass
        return None

    def _merge_dbs(self, dbs: List[Dict[str, Any]]) -> Dict[str, Any]:
        merged = self._default_db()
        if not dbs:
            return merged

        def _dedup_by_id(key: str, limit: int) -> List[Dict[str, Any]]:
            seen = set()
            out = []
            all_items = []
            for d in dbs:
                all_items.extend(d.get(key, []))
            all_items.sort(key=lambda it: float(it.get("ts", 0.0)), reverse=True)
            for it in all_items:
                uid = str(it.get("id") or "")
                if not uid:
                    uid = f"{it.get('filename','')}_{it.get('note','')}_{it.get('date_str','')}"
                if uid not in seen:
                    seen.add(uid)
                    out.append(it)
                    if len(out) >= limit:
                        break
            return out

        merged["sessions"] = _dedup_by_id("sessions", 100)
        merged["teach_notes"] = _dedup_by_id("teach_notes", 300)
        merged["false_faces"] = _dedup_by_id("false_faces", 250)
        merged["moments"] = _dedup_by_id("moments", 120)

        # Merge training samples deduplicated by (ts, y, note_id)
        seen_s = set()
        all_s = []
        for d in dbs:
            for s in d.get("samples", []):
                if len(s.get("x", [])) != len(FEATURE_NAMES):
                    continue
                skey = (round(float(s.get("ts", 0.0)), 3), int(s.get("y", 0)), str(s.get("note_id", "")), round(float(s["x"][0]), 2))
                if skey not in seen_s:
                    seen_s.add(skey)
                    all_s.append(s)
        all_s.sort(key=lambda s: float(s.get("ts", 0.0)))
        if len(all_s) > 15000:
            ov = [x for x in all_s if x.get("override")]
            nm = [x for x in all_s if not x.get("override")]
            all_s = ov[-5000:] + nm[-max(1000, 15000 - len(ov)):]
        merged["samples"] = all_s

        # Pick the highest-version / richest trained model across all copies!
        best_model = self._default_db()["model"]
        best_rank = (-1, -1)
        for d in dbs:
            m = d.get("model", {})
            if len(m.get("weights", [])) == len(FEATURE_NAMES):
                rank = (int(m.get("version", 0)), int(m.get("trained_samples", 0)))
                if rank > best_rank:
                    best_rank = rank
                    best_model = dict(m)
        merged["model"] = best_model
        return merged

    def _load_and_sync_all(self) -> Dict[str, Any]:
        candidates = [self.db_path] + list(self.mirror_paths)
        loaded: List[Dict[str, Any]] = []
        seen_real = set()
        for p in candidates:
            rp = os.path.normcase(os.path.abspath(p))
            if rp in seen_real:
                continue
            seen_real.add(rp)
            d = self._read_db_file(p)
            if d is not None:
                loaded.append(d)
        merged = self._merge_dbs(loaded) if loaded else self._default_db()
        # Immediately write merged AI memory to BOTH CNT_Pick_AI_Memory & AppData profile!
        self.data = merged
        self.save()
        return merged

    def create_backup_snapshot(self, label: str = "auto") -> str:
        """Saves a timestamped backup snapshot inside CNT_Pick_AI_Memory/backups/ (keeps latest 15)."""
        bdir = os.path.join(self.portable_dir, "backups")
        os.makedirs(bdir, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snap_path = os.path.join(bdir, f"ai_memory_{label}_{stamp}.json")
        try:
            reng._atomic_write_json(snap_path, self.data)
            snaps = sorted(
                [os.path.join(bdir, f) for f in os.listdir(bdir) if f.endswith(".json")],
                key=lambda x: os.path.getmtime(x),
                reverse=True,
            )
            for old_s in snaps[15:]:
                try:
                    os.remove(old_s)
                except Exception:
                    pass
        except Exception:
            pass
        return snap_path

    def save(self) -> None:
        targets = [self.db_path] + list(self.mirror_paths)
        seen_real = set()
        for p in targets:
            rp = os.path.normcase(os.path.abspath(p))
            if rp in seen_real:
                continue
            seen_real.add(rp)
            try:
                reng._atomic_write_json(p, self.data)
            except Exception:
                pass

    @property
    def version(self) -> int:
        return int(self.data.get("model", {}).get("version", 0))

    def is_trained(self) -> bool:
        m = self.data.get("model", {})
        return bool(m.get("version", 0) > 0 and len(m.get("weights", [])) == len(FEATURE_NAMES))

    # --- Taught False-Face Object Rejection ---
    def record_false_face(self, patch_sig: List[float], filename: str = "", note: str = "") -> None:
        if patch_sig and len(patch_sig) >= 16:
            ff = self.data.setdefault("false_faces", [])
            ff.insert(0, {
                "id": uuid.uuid4().hex[:8],
                "sig": patch_sig,
                "filename": filename,
                "note": note.strip() or "Vật thể không phải mặt người",
                "date_str": datetime.now().strftime("%d/%m/%Y %H:%M"),
            })
            self.data["false_faces"] = ff[:250]
            self.save()

    def is_known_false_face(self, patch_sig: List[float], thr: float = 0.915) -> bool:
        ff = self.data.get("false_faces", [])
        if not ff or not patch_sig:
            return False
        v = np.asarray(patch_sig, dtype=np.float32)
        vn = float(np.linalg.norm(v))
        if vn < 1e-6:
            return False
        v = v / vn
        for item in ff:
            s2 = item.get("sig")
            if s2 and len(s2) == len(patch_sig):
                u = np.asarray(s2, dtype=np.float32)
                if float(np.dot(v, u)) >= thr:
                    return True
        return False

    # --- Taught Protected Moments ("Khoảnh khắc không thể loại") ---
    def match_protected_moment(self, embed: Optional[np.ndarray], thr: float = 0.875) -> Optional[str]:
        if embed is None:
            return None
        moms = self.data.get("moments", [])
        if not moms:
            return None
        ev = embed.astype(np.float32)
        for m in moms:
            mv = m.get("embed")
            if mv and len(mv) == ev.size:
                sim = float(np.dot(ev, np.asarray(mv, dtype=np.float32)))
                if sim >= thr:
                    return str(m.get("note") or "Khoảnh khắc quan trọng")
        return None

    # --- Rich Hand-Typed Teach AI Recorder ---
    def record_taught_feedback(
        self,
        r: PhotoCullResult,
        tag: str,
        note_text: str,
        keep: bool,
        face_idx: int = 0,
        patch_sig: Optional[List[float]] = None,
    ) -> Dict[str, Any]:
        """
        Records a photographer's hand-typed AI lesson:
          tag in: 'unrejectable_moment', 'keep_override', 'reject_override',
                  'not_a_face', 'face_keep_pose', 'face_reject'
        Stores weighted 24-D training sample + human-readable note + optional false-face/moment memory!
        """
        clean_note = (note_text or "").strip()
        weight_map = {
            "unrejectable_moment": 6.0,
            "face_keep_pose": 5.5,
            "not_a_face": 5.0,
            "keep_override": 4.5,
            "reject_override": 4.5,
            "face_reject": 4.5,
        }
        w_val = float(weight_map.get(tag, 4.5))
        note_id = uuid.uuid4().hex[:10]
        now_str = datetime.now().strftime("%d/%m/%Y %H:%M")

        if len(r.feature_vec) == len(FEATURE_NAMES):
            self.data.setdefault("samples", []).append({
                "x": [round(float(v), 4) for v in r.feature_vec],
                "y": 1 if keep else 0,
                "override": True,
                "weight": w_val,
                "tag": tag,
                "note_id": note_id,
                "ts": time.time(),
            })

        if tag == "not_a_face" and patch_sig:
            self.record_false_face(patch_sig, filename=r.filename, note=clean_note)

        if tag == "unrejectable_moment" and r.embed is not None:
            moms = self.data.setdefault("moments", [])
            moms.insert(0, {
                "id": note_id,
                "filename": r.filename,
                "note": clean_note or "Khoảnh khắc không thể loại",
                "embed": [round(float(v), 4) for v in r.embed.astype(np.float32).tolist()],
                "date_str": now_str,
            })
            self.data["moments"] = moms[:120]

        entry = {
            "id": note_id,
            "filename": r.filename,
            "tag": tag,
            "keep": bool(keep),
            "face_idx": int(face_idx),
            "note": clean_note,
            "scene_label": r.scene_label_vi,
            "date_str": now_str,
            "ts": time.time(),
        }
        notes = self.data.setdefault("teach_notes", [])
        notes.insert(0, entry)
        self.data["teach_notes"] = notes[:300]
        self.save()
        return entry

    def delete_teach_note(self, note_id: str) -> None:
        self.data["teach_notes"] = [n for n in self.data.get("teach_notes", []) if n.get("id") != note_id]
        self.data["moments"] = [m for m in self.data.get("moments", []) if m.get("id") != note_id]
        self.data["samples"] = [x for x in self.data.get("samples", []) if x.get("note_id") != note_id]
        self.save()

    def record_session_and_feedback(self, folder: str, results: List[PhotoCullResult], summary: Dict[str, Any]) -> None:
        if not results:
            return
        sess_entry = {
            "id": uuid.uuid4().hex[:10],
            "folder": folder,
            "folder_name": os.path.basename(folder.rstrip("\/")) or folder,
            "ts": time.time(),
            "date_str": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "total": int(summary.get("total", len(results))),
            "keep": int(summary.get("keep", 0)),
            "reject": int(summary.get("reject", 0)),
            "avg_score": float(summary.get("avg_score", 0.0)),
            "reason_counts": dict(summary.get("reason_counts", {})),
            "overrides": sum(1 for r in results if r.user_overridden),
        }
        sessions = self.data.setdefault("sessions", [])
        if sessions and sessions[0].get("folder") == folder and (time.time() - float(sessions[0].get("ts", 0))) < 600:
            sessions[0] = sess_entry
        else:
            sessions.insert(0, sess_entry)
        self.data["sessions"] = sessions[:100]

        samples = self.data.setdefault("samples", [])
        now_ts = time.time()
        for r in results:
            if len(r.feature_vec) == len(FEATURE_NAMES):
                samples.append({
                    "x": [round(float(v), 4) for v in r.feature_vec],
                    "y": 1 if r.decision_keep else 0,
                    "override": bool(r.user_overridden),
                    "weight": 3.5 if r.user_overridden else 1.0,
                    "ts": now_ts,
                })
        if len(samples) > 15000:
            overrides = [x for x in samples if x.get("override")]
            normals = [x for x in samples if not x.get("override")]
            keep_n = max(1000, 15000 - len(overrides))
            self.data["samples"] = overrides[-5000:] + normals[-keep_n:]
        self.save()

    def record_single_override(self, r: PhotoCullResult) -> None:
        if len(r.feature_vec) != len(FEATURE_NAMES):
            return
        self.data.setdefault("samples", []).append({
            "x": [round(float(v), 4) for v in r.feature_vec],
            "y": 1 if r.decision_keep else 0,
            "override": True,
            "weight": 3.5,
            "ts": time.time(),
        })
        self.save()

    def get_aggregate_stats(self) -> Dict[str, Any]:
        sessions = self.data.get("sessions", [])
        n_sess = len(sessions)
        tot_photos = sum(int(x.get("total", 0)) for x in sessions)
        tot_keep = sum(int(x.get("keep", 0)) for x in sessions)
        tot_rej = sum(int(x.get("reject", 0)) for x in sessions)
        keep_rate = round((tot_keep / max(1, tot_photos)) * 100.0, 1) if tot_photos > 0 else 0.0
        avg_score = round(
            sum(float(x.get("avg_score", 0.0)) * int(x.get("total", 0)) for x in sessions) / max(1, tot_photos), 1
        ) if tot_photos > 0 else 0.0

        agg_reasons: Counter = Counter()
        for x in sessions:
            for k, v in (x.get("reason_counts") or {}).items():
                agg_reasons[k] += int(v)

        samples = self.data.get("samples", [])
        return {
            "sessions_count": n_sess,
            "total_photos": tot_photos,
            "total_keep": tot_keep,
            "total_reject": tot_rej,
            "keep_rate_pct": keep_rate,
            "avg_score": avg_score,
            "feedback_count": len(samples),
            "override_count": sum(1 for x in samples if x.get("override")),
            "teach_notes": list(self.data.get("teach_notes", [])),
            "false_faces_count": len(self.data.get("false_faces", [])),
            "moments_count": len(self.data.get("moments", [])),
            "reason_counts": agg_reasons.most_common(30),
            "model": self.data.get("model", {}),
        }

    def train_now(self) -> Tuple[bool, str, Dict[str, Any]]:
        samples = [x for x in self.data.get("samples", []) if len(x.get("x", [])) == len(FEATURE_NAMES)]
        if len(samples) < 12:
            return False, f"Cần tối thiểu 12 mẫu ảnh đã duyệt để huấn luyện (hiện có {len(samples)} mẫu).", self.data.get("model", {})

        X = np.array([x["x"] for x in samples], dtype=np.float64)
        y = np.array([float(x["y"]) for x in samples], dtype=np.float64)
        w_sample = np.array([float(x.get("weight", 3.5 if x.get("override") else 1.0)) for x in samples], dtype=np.float64)

        if np.min(y) == np.max(y):
            return False, "Cần có cả mẫu ảnh [Giữ] và mẫu ảnh [Loại] để AI học sự khác biệt.", self.data.get("model", {})

        mean = np.mean(X, axis=0)
        std = np.std(X, axis=0)
        std[std < 1e-6] = 1.0
        Xn = (X - mean) / std

        def _fit_logreg(X_tr: np.ndarray, y_tr: np.ndarray, sw_tr: np.ndarray, l2: float = 0.08, iters: int = 240):
            w = np.zeros(X_tr.shape[1], dtype=np.float64)
            b = 0.0
            sw_norm = sw_tr / (float(np.sum(sw_tr)) + 1e-9)
            lr = 0.45
            for _ in range(iters):
                z = np.clip(X_tr @ w + b, -25.0, 25.0)
                p = 1.0 / (1.0 + np.exp(-z))
                diff = (p - y_tr) * sw_norm
                w -= lr * (X_tr.T @ diff + l2 * w)
                b -= lr * float(np.sum(diff))
            return w, b

        n_all = len(y)
        idx = np.arange(n_all)
        np.random.default_rng(42).shuffle(idx)
        k_folds = min(5, max(2, n_all // 6))
        folds = np.array_split(idx, k_folds)
        correct = 0
        for f_i in range(k_folds):
            val_idx = folds[f_i]
            tr_idx = np.concatenate([folds[j] for j in range(k_folds) if j != f_i])
            if len(np.unique(y[tr_idx])) < 2:
                continue
            wf, bf = _fit_logreg(Xn[tr_idx], y[tr_idx], w_sample[tr_idx])
            pred = (1.0 / (1.0 + np.exp(-np.clip(Xn[val_idx] @ wf + bf, -25.0, 25.0)))) >= 0.5
            correct += int(np.sum(pred == (y[val_idx] >= 0.5)))

        cv_acc = round((correct / max(1, n_all)) * 100.0, 1)
        w_fin, b_fin = _fit_logreg(Xn, y, w_sample, l2=0.08, iters=320)
        new_ver = self.version + 1
        model_info = {
            "version": new_ver,
            "trained_samples": int(n_all),
            "cv_accuracy": cv_acc,
            "mean": [round(float(v), 5) for v in mean],
            "std": [round(float(v), 5) for v in std],
            "weights": [round(float(v), 5) for v in w_fin],
            "bias": round(float(b_fin), 5),
            "trained_at": datetime.now().strftime("%d/%m/%Y %H:%M"),
        }
        self.data["model"] = model_info
        self.save()
        self.create_backup_snapshot(label=f"v{new_ver}")
        return True, f"Đã huấn luyện xong mô hình Studio v{new_ver} (24 đặc trưng Dáng & Chủ thể · {n_all} mẫu · Độ khớp {cv_acc:.1f}%).", model_info

    def predict_keep_prob(self, feat_vec: List[float]) -> Optional[float]:
        if not self.is_trained() or len(feat_vec) != len(FEATURE_NAMES):
            return None
        m = self.data["model"]
        x = np.array(feat_vec, dtype=np.float64)
        mean = np.array(m["mean"], dtype=np.float64)
        std = np.array(m["std"], dtype=np.float64)
        w = np.array(m["weights"], dtype=np.float64)
        b = float(m["bias"])
        z = float(np.clip(np.dot((x - mean) / std, w) + b, -25.0, 25.0))
        return float(1.0 / (1.0 + math.exp(-z)))


# ---------------------------------------------------------------------------
# AI Culling Filter Preset Manager (Built-in + User Custom Presets)
# ---------------------------------------------------------------------------

BUILTIN_CULL_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "sys_wedding",
        "name": "Phóng sự cưới (Mặc định)",
        "builtin": True,
        "dup": True, "blink": True, "mouth": True, "blur": True, "exp": False, "cast": False,
        "smart_pose": True, "pose_eyes": True, "look_down": True, "sensitivity": "medium",
    },
    {
        "id": "sys_checkin",
        "name": "Check-in sân khấu / Tiệc",
        "builtin": True,
        "dup": True, "blink": True, "mouth": True, "blur": True, "exp": True, "cast": False,
        "smart_pose": True, "pose_eyes": False, "look_down": False, "sensitivity": "medium",
    },
    {
        "id": "sys_graduation",
        "name": "Kỷ yếu / Tập thể đông",
        "builtin": True,
        "dup": True, "blink": True, "mouth": False, "blur": True, "exp": True, "cast": False,
        "smart_pose": True, "pose_eyes": True, "look_down": True, "sensitivity": "low",
    },
    {
        "id": "sys_fast_eye_blur",
        "name": "Lọc nhanh (Chỉ Mắt + Mờ)",
        "builtin": True,
        "dup": False, "blink": True, "mouth": True, "blur": True, "exp": False, "cast": False,
        "smart_pose": True, "pose_eyes": True, "look_down": True, "sensitivity": "medium",
    },
]


class CullPresetManager:
    def __init__(self, path: Optional[str] = None):
        if path is not None:
            self.path = path
            self.mirror_paths: List[str] = []
        else:
            self.path = os.path.join(reng.get_portable_ai_memory_dir(), "ai_cull_presets.json")
            self.mirror_paths = [
                os.path.join(reng.get_profile_ai_memory_dir(), "ai_cull_presets.json"),
                os.path.join(reng.get_app_data_dir(), "ai_cull_presets.json"),
            ]

    def load_user_presets(self) -> List[Dict[str, Any]]:
        seen_names = set()
        merged: List[Dict[str, Any]] = []
        for p in [self.path] + self.mirror_paths:
            if not os.path.isfile(p):
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    for item in data:
                        nm = str(item.get("name", "")).strip().lower()
                        if nm and nm not in seen_names:
                            seen_names.add(nm)
                            merged.append(item)
            except Exception:
                pass
        if merged and not os.path.isfile(self.path):
            self.save_user_presets(merged)
        return merged

    def save_user_presets(self, presets: List[Dict[str, Any]]) -> None:
        seen_real = set()
        for p in [self.path] + self.mirror_paths:
            rp = os.path.normcase(os.path.abspath(p))
            if rp in seen_real:
                continue
            seen_real.add(rp)
            try:
                reng._atomic_write_json(p, presets)
            except Exception:
                pass

    def list_all(self) -> List[Dict[str, Any]]:
        return list(BUILTIN_CULL_PRESETS) + self.load_user_presets()

    def save_preset(self, name: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        clean = name.strip()
        user_p = [p for p in self.load_user_presets() if str(p.get("name", "")).strip().lower() != clean.lower()]
        entry = {
            "id": "usr_" + uuid.uuid4().hex[:8],
            "name": clean,
            "builtin": False,
            "dup": bool(cfg.get("dup", True)),
            "blink": bool(cfg.get("blink", True)),
            "mouth": bool(cfg.get("mouth", True)),
            "blur": bool(cfg.get("blur", True)),
            "exp": bool(cfg.get("exp", False)),
            "cast": bool(cfg.get("cast", False)),
            "smart_pose": bool(cfg.get("smart_pose", True)),
            "pose_eyes": bool(cfg.get("pose_eyes", True)),
            "look_down": bool(cfg.get("look_down", True)),
            "sensitivity": str(cfg.get("sensitivity", "medium")),
        }
        user_p.insert(0, entry)
        self.save_user_presets(user_p)
        return entry

    def delete_preset(self, preset_id: str) -> None:
        user_p = [p for p in self.load_user_presets() if p.get("id") != preset_id]
        self.save_user_presets(user_p)
