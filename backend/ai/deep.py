"""
Nhận diện khuôn mặt bằng mô hình học sâu (ONNX, chạy bằng cv2.dnn — không cần thêm thư viện).

Quy trình cho mỗi ảnh:
  1. Phát hiện mặt  : SCRFD (det_500m.onnx) → khung mặt + 5 điểm mốc (2 mắt, mũi, 2 khóe miệng)
  2. Kiểm tra chất lượng: kích thước mặt, độ mờ, mặt có nhìn thẳng không
  3. Căn chỉnh      : xoay / co giãn theo 5 điểm mốc về khuôn mẫu ArcFace 112×112
  4. Mã hóa         : ArcFace MobileFaceNet (w600k_mbf.onnx) → vector 512 chiều đã chuẩn hóa L2
                      (cộng thêm ảnh lật ngang để ổn định hơn)
  5. So khớp        : cosine similarity — điểm trung bình của vài mẫu giống nhất của mỗi nhân viên

So với LBP + Haar cascade cũ: nhận diện đúng mặt nghiêng / thiếu sáng / đeo kính hơn nhiều và phân biệt
được người giống nhau. Model: InsightFace "buffalo_sc" (chỉ dùng cho mục đích phi thương mại).
"""
import os
import threading
from typing import List, Optional

import cv2
import numpy as np

MODEL_DIR = os.environ.get("FACE_MODEL_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
DET_FILE  = "det_500m_640.onnx"
REC_FILE  = "w600k_mbf.onnx"
EMBED_DIM = 512

DET_SIZE   = 640
DET_THRESH = 0.5
NMS_THRESH = 0.4

# ── Ngưỡng mặc định cho cosine similarity của ArcFace (xem README mục "Độ chính xác") ──
MATCH_THRESHOLD = 0.45     # điểm tối thiểu để nhận ra 1 nhân viên (config face_match_threshold)
MATCH_MARGIN    = 0.06     # điểm phải cao hơn người giống thứ 2 ít nhất mức này
DUP_MARGIN      = 0.06     # 2+ nhân viên cùng đạt ngưỡng và chênh nhau < mức này → trùng khuôn mặt

# ── Ngưỡng chất lượng ảnh ──
MIN_FACE_PX   = 80         # cạnh ngắn của khung mặt (px) — ảnh gửi lên đã thu về tối đa 640px
MIN_SHARPNESS = 20.0       # phương sai Laplacian của ảnh mặt đã căn chỉnh 112×112
MAX_YAW       = 0.50       # |độ lệch mũi so với giữa 2 mắt| / khoảng cách 2 mắt
MAX_ROLL_DEG  = 35.0       # nghiêng đầu tối đa (độ)
SECOND_FACE_RATIO = 0.55   # mặt thứ 2 có diện tích >= 55% mặt lớn nhất → coi là nhiều người trong khung

# Khuôn mẫu 5 điểm mốc ArcFace 112×112 (mắt trái, mắt phải, mũi, miệng trái, miệng phải)
ARCFACE_DST = np.array([
    [38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
    [41.5493, 92.3655], [70.7299, 92.2041],
], dtype=np.float32)

_lock = threading.Lock()          # cv2.dnn.Net không an toàn khi gọi từ nhiều luồng
_det = None
_rec = None
_load_error: Optional[str] = None


def _paths():
    return os.path.join(MODEL_DIR, DET_FILE), os.path.join(MODEL_DIR, REC_FILE)


def _ensure_loaded() -> bool:
    global _det, _rec, _load_error
    if _det is not None and _rec is not None:
        return True
    if _load_error is not None:
        return False
    with _lock:
        if _det is not None and _rec is not None:
            return True
        det_path, rec_path = _paths()
        try:
            if not (os.path.isfile(det_path) and os.path.isfile(rec_path)):
                raise FileNotFoundError(f"Thiếu model trong {MODEL_DIR} ({DET_FILE}, {REC_FILE})")
            _det = cv2.dnn.readNetFromONNX(det_path)
            _rec = cv2.dnn.readNetFromONNX(rec_path)
            print(f"[AI] Đã nạp model học sâu từ {MODEL_DIR}")
            return True
        except Exception as e:                     # noqa: BLE001
            _det = _rec = None
            _load_error = str(e)
            print(f"[AI] KHÔNG nạp được model học sâu — dùng LBP cũ: {e}")
            return False


def available() -> bool:
    """True nếu model học sâu đã sẵn sàng (đủ file và nạp được)."""
    return _ensure_loaded()


def load_error() -> Optional[str]:
    return _load_error


# ── 1. Phát hiện mặt (SCRFD) ──────────────────────────────────────────────────
def _distance2bbox(points, distance):
    return np.stack([points[:, 0] - distance[:, 0], points[:, 1] - distance[:, 1],
                     points[:, 0] + distance[:, 2], points[:, 1] + distance[:, 3]], axis=-1)


def _distance2kps(points, distance):
    out = []
    for i in range(0, distance.shape[1], 2):
        out.append(points[:, 0] + distance[:, i])
        out.append(points[:, 1] + distance[:, i + 1])
    return np.stack(out, axis=-1)


def detect(bgr: np.ndarray, thresh: float = DET_THRESH) -> List[dict]:
    """Trả về danh sách mặt: {'bbox': (x1,y1,x2,y2), 'score': float, 'kps': ndarray(5,2)} (tọa độ ảnh gốc)."""
    if not _ensure_loaded():
        return []
    h, w = bgr.shape[:2]
    scale = DET_SIZE / max(h, w)
    nh, nw = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
    canvas = np.zeros((DET_SIZE, DET_SIZE, 3), dtype=np.uint8)
    canvas[:nh, :nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
    blob = cv2.dnn.blobFromImage(canvas, 1.0 / 128.0, (DET_SIZE, DET_SIZE), (127.5, 127.5, 127.5), swapRB=True)

    with _lock:
        _det.setInput(blob)
        outs = _det.forward(_det.getUnconnectedOutLayersNames())

    # Gom đầu ra theo loại (số cột) rồi sắp xếp theo stride 8 → 16 → 32 (nhiều anchor nhất trước)
    flat = [o.reshape(-1, o.shape[-1]) if o.ndim > 1 else o.reshape(-1, 1) for o in outs]
    scores = sorted([o for o in flat if o.shape[1] == 1], key=lambda o: -o.shape[0])
    boxes  = sorted([o for o in flat if o.shape[1] == 4], key=lambda o: -o.shape[0])
    kpss   = sorted([o for o in flat if o.shape[1] == 10], key=lambda o: -o.shape[0])
    if not (len(scores) == len(boxes) == len(kpss) == 3):
        return []

    all_boxes, all_scores, all_kps = [], [], []
    for stride, sc, bb, kp in zip((8, 16, 32), scores, boxes, kpss):
        g = DET_SIZE // stride
        centers = np.stack(np.mgrid[:g, :g][::-1], axis=-1).astype(np.float32).reshape(-1, 2) * stride
        centers = np.repeat(centers, 2, axis=0)                 # 2 anchor mỗi ô
        if centers.shape[0] != sc.shape[0]:
            return []
        keep = np.where(sc[:, 0] >= thresh)[0]
        if keep.size == 0:
            continue
        all_boxes.append(_distance2bbox(centers[keep], bb[keep] * stride))
        all_kps.append(_distance2kps(centers[keep], kp[keep] * stride).reshape(-1, 5, 2))
        all_scores.append(sc[keep, 0])
    if not all_boxes:
        return []

    boxes_a = np.concatenate(all_boxes) / scale
    kps_a   = np.concatenate(all_kps) / scale
    scores_a = np.concatenate(all_scores)
    xywh = [[float(b[0]), float(b[1]), float(b[2] - b[0]), float(b[3] - b[1])] for b in boxes_a]
    idx = cv2.dnn.NMSBoxes(xywh, scores_a.tolist(), thresh, NMS_THRESH)
    idx = np.array(idx).reshape(-1)
    faces = [{"bbox": tuple(float(v) for v in boxes_a[i]), "score": float(scores_a[i]), "kps": kps_a[i].astype(np.float32)}
             for i in idx]
    faces.sort(key=lambda f: -(f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]))
    return faces


# ── 2-4. Căn chỉnh + mã hóa ────────────────────────────────────────────────────
def align(bgr: np.ndarray, kps: np.ndarray) -> np.ndarray:
    M, _ = cv2.estimateAffinePartial2D(kps, ARCFACE_DST, method=cv2.LMEDS)
    if M is None:
        raise ValueError("Không căn chỉnh được khuôn mặt")
    return cv2.warpAffine(bgr, M, (112, 112), borderValue=0.0)


def _embed_aligned(aligned: np.ndarray) -> np.ndarray:
    blob = cv2.dnn.blobFromImage(aligned, 1.0 / 127.5, (112, 112), (127.5, 127.5, 127.5), swapRB=True)
    with _lock:
        _rec.setInput(blob)
        out = _rec.forward()
    v = out.reshape(-1).astype(np.float32)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def embed(aligned: np.ndarray, flip: bool = True) -> np.ndarray:
    """Vector 512 chiều (L2=1). flip=True: cộng thêm đặc trưng của ảnh lật ngang cho ổn định."""
    v = _embed_aligned(aligned)
    if flip:
        v = v + _embed_aligned(cv2.flip(aligned, 1))
        n = np.linalg.norm(v)
        v = v / n if n > 0 else v
    return v.astype(np.float32)


def sharpness(aligned: np.ndarray) -> float:
    return float(cv2.Laplacian(cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


def pose(kps: np.ndarray) -> dict:
    """Ước lượng tư thế đơn giản từ 5 điểm mốc: yaw (quay trái/phải), roll (nghiêng đầu, độ)."""
    le, re, nose = kps[0], kps[1], kps[2]
    eye_dist = float(np.linalg.norm(re - le)) or 1.0
    mid = (le + re) / 2.0
    yaw = float((nose[0] - mid[0]) / eye_dist)
    roll = float(np.degrees(np.arctan2(re[1] - le[1], re[0] - le[0])))
    return {"yaw": yaw, "roll": roll, "eye_dist": eye_dist}


# ── Phân tích 1 ảnh: phát hiện + kiểm tra chất lượng + mã hóa ──────────────────
def analyze(bgr: np.ndarray, check_quality: bool = True) -> dict:
    """
    Trả về {"ok": True, "embedding": ndarray(512), "face": {...}, "quality": {...}}
    hoặc  {"ok": False, "code": ..., "msg": ...} với code: NO_FACE | FACE_TOO_SMALL | MULTIPLE_FACES
                                                         | NOT_FRONTAL | BLURRY | ENGINE_ERROR
    """
    if not _ensure_loaded():
        return {"ok": False, "code": "ENGINE_ERROR", "msg": "Chưa nạp được model nhận diện."}
    faces = detect(bgr)
    if not faces:
        return {"ok": False, "code": "NO_FACE",
                "msg": "Không phát hiện khuôn mặt. Nhìn thẳng vào camera và đảm bảo đủ ánh sáng."}
    main = faces[0]
    x1, y1, x2, y2 = main["bbox"]
    fw, fh = x2 - x1, y2 - y1
    if check_quality:
        if min(fw, fh) < MIN_FACE_PX:
            return {"ok": False, "code": "FACE_TOO_SMALL", "msg": "Khuôn mặt quá nhỏ. Hãy đứng gần camera hơn."}
        if len(faces) > 1:
            sx1, sy1, sx2, sy2 = faces[1]["bbox"]
            if (sx2 - sx1) * (sy2 - sy1) >= SECOND_FACE_RATIO * fw * fh:
                return {"ok": False, "code": "MULTIPLE_FACES",
                        "msg": "Có nhiều người trong khung hình. Chỉ một người đứng trước camera."}
        p = pose(main["kps"])
        if abs(p["yaw"]) > MAX_YAW or abs(p["roll"]) > MAX_ROLL_DEG:
            return {"ok": False, "code": "NOT_FRONTAL", "msg": "Hãy nhìn thẳng vào camera, không quay mặt hoặc nghiêng đầu."}
    aligned = align(bgr, main["kps"])
    sharp = sharpness(aligned)
    if check_quality and sharp < MIN_SHARPNESS:
        return {"ok": False, "code": "BLURRY", "msg": "Ảnh bị mờ. Giữ yên, đủ sáng và thử lại."}
    return {"ok": True, "embedding": embed(aligned), "face": main,
            "quality": {"sharpness": sharp, "face_px": min(fw, fh), **pose(main["kps"])}}


# ── So khớp ────────────────────────────────────────────────────────────────────
def score(templates: List[np.ndarray], probe: np.ndarray, top_k: int = 3) -> float:
    """Điểm của 1 nhân viên: trung bình cosine của top_k mẫu giống nhất (ổn định hơn lấy max)."""
    sims = [float(np.dot(t, probe)) for t in templates if t.shape == probe.shape]
    if not sims:
        return 0.0
    sims.sort(reverse=True)
    return round(float(np.mean(sims[:min(top_k, len(sims))])), 4)
