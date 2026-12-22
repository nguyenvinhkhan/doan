"""
FaceAttend AI

Có 2 bộ nhận diện chạy song song để nâng cấp không gián đoạn:
  • HỌC SÂU (ai/deep.py: SCRFD + ArcFace, vector 512 chiều) — dùng cho nhân viên đăng ký bản mới.
    Chính xác hơn rất nhiều: xem README mục "Độ chính xác nhận diện".
  • LBP (mô tả bên dưới, vector 1475 chiều) — chỉ còn để nhân viên đã đăng ký bằng bản cũ vẫn chấm công
    được cho tới khi họ đăng ký lại. Khi không còn nhân viên nào dùng LBP, nhánh này tự không chạy.

— LBP nâng cấp toàn diện (bản cũ)
Encoding: 1475 chiều (Uniform LBP 5×5 grid × 59 bins)
Threshold: 0.68
Cải tiến:
  - CLAHE chuẩn hóa ánh sáng
  - Blur filter loại ảnh mờ
  - Center crop 10% border bỏ nhiễu tóc/tai
  - Uniform LBP (59 bins) — rotation invariant
  - Normalize vector trước cosine
  - Weighted voting thay top-3 đơn giản
  - Cache encodings RAM
  - EXIF rotation fix cho mobile
  - Multi-image + augmentation khi đăng ký
"""
import base64
import json
import numpy as np
from io import BytesIO
from PIL import Image, ImageOps
from typing import Optional, Tuple
import cv2
import threading
from . import deep as _deep

_CASCADE_FRONTAL = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
_CASCADE_ALT     = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_alt2.xml")
_CASCADE_PROFILE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")

THRESHOLD   = 0.68
DUP_MARGIN  = 0.02     # 2+ nhân viên cùng đạt ngưỡng và chênh nhau < mức này → trùng khuôn mặt
BLUR_THRESH = 50.0
MIN_FACE_PX = 60
N_BINS      = 59

# ── Uniform LBP lookup table ──────────────────────────────────────────────────
def _build_uniform_lbp_table():
    table = np.zeros(256, dtype=np.int32)
    uniform_idx = 0
    for i in range(256):
        bits = format(i, '08b')
        transitions = sum(bits[j] != bits[(j+1) % 8] for j in range(8))
        if transitions <= 2:
            table[i] = uniform_idx
            uniform_idx += 1
        else:
            table[i] = 58
    return table

_UNIFORM_TABLE = _build_uniform_lbp_table()

# ── Cache RAM ─────────────────────────────────────────────────────────────────
_cache_lock = threading.Lock()
_cache: dict = {}

def cache_update(emp_id: int, encodings_json: str):
    try:
        stored = json.loads(encodings_json)
        vecs = [np.array(e, dtype=np.float32) for e in stored] \
               if isinstance(stored[0], list) else [np.array(stored, dtype=np.float32)]
        with _cache_lock:
            _cache[emp_id] = vecs
    except Exception:
        pass

def cache_delete(emp_id: int):
    with _cache_lock:
        _cache.pop(emp_id, None)

def cache_load_all(employees: list):
    with _cache_lock:
        _cache.clear()
        for emp in employees:
            try:
                stored = json.loads(emp.face_encoding)
                vecs = [np.array(e, dtype=np.float32) for e in stored] \
                       if isinstance(stored[0], list) else [np.array(stored, dtype=np.float32)]
                _cache[emp.id] = vecs
            except Exception:
                pass
    print(f"[CACHE] Loaded {len(_cache)} nhân viên vào RAM")

# ── Tiện ích ──────────────────────────────────────────────────────────────────
def _base64_to_bgr(image_base64: str) -> np.ndarray:
    if "," in image_base64:
        image_base64 = image_base64.split(",")[1]
    img = Image.open(BytesIO(base64.b64decode(image_base64)))
    img = ImageOps.exif_transpose(img).convert("RGB")
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

def _preprocess_gray(bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    gray = clahe.apply(gray)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    return gray

def _is_blurry(face_gray: np.ndarray) -> bool:
    return cv2.Laplacian(face_gray, cv2.CV_64F).var() < BLUR_THRESH

# ── Phát hiện mặt ─────────────────────────────────────────────────────────────
def _detect_faces(gray: np.ndarray):
    for scale in [1.05, 1.1, 1.15, 1.2]:
        for neighbors in [3, 4, 5]:
            faces = _CASCADE_FRONTAL.detectMultiScale(
                gray, scaleFactor=scale, minNeighbors=neighbors,
                minSize=(MIN_FACE_PX, MIN_FACE_PX), flags=cv2.CASCADE_SCALE_IMAGE)
            if len(faces) > 0:
                return faces
    faces = _CASCADE_ALT.detectMultiScale(gray, 1.1, 3, minSize=(MIN_FACE_PX, MIN_FACE_PX))
    if len(faces) > 0:
        return faces
    faces = _CASCADE_PROFILE.detectMultiScale(gray, 1.1, 3, minSize=(MIN_FACE_PX, MIN_FACE_PX))
    if len(faces) > 0:
        return faces
    return []

def _get_best_face(bgr: np.ndarray):
    h, w = bgr.shape[:2]
    if w > 640:
        scale = 640 / w
        bgr = cv2.resize(bgr, (640, int(h * scale)), interpolation=cv2.INTER_AREA)
    attempts = [
        bgr,
        cv2.convertScaleAbs(bgr, alpha=1.5, beta=30),
        cv2.convertScaleAbs(bgr, alpha=0.7, beta=0),
        cv2.flip(bgr, 1),
    ]
    for img in attempts:
        gray = _preprocess_gray(img)
        faces = _detect_faces(gray)
        if len(faces) > 0:
            largest = max(faces, key=lambda f: f[2] * f[3])
            return _preprocess_gray(bgr), largest
    return None, None

# ── Uniform LBP encoding (1475 chiều) ─────────────────────────────────────────
def _extract_uniform_lbp(gray: np.ndarray, face_rect) -> Optional[np.ndarray]:
    x, y, w, h = face_rect
    cx = int(w * 0.10); cy = int(h * 0.10)
    x1 = max(0, x + cx);  y1 = max(0, y + cy)
    x2 = min(gray.shape[1], x + w - cx)
    y2 = min(gray.shape[0], y + h - cy)
    face_roi = gray[y1:y2, x1:x2]
    if face_roi.size == 0:
        return None
    if _is_blurry(face_roi):
        return None
    face_roi = cv2.resize(face_roi, (100, 100))

    lbp_image = np.zeros((100, 100), dtype=np.int32)
    for i in range(1, 99):
        for j in range(1, 99):
            center = int(face_roi[i, j])
            binary = (
                (int(face_roi[i-1, j-1]) >= center) << 7 |
                (int(face_roi[i-1, j  ]) >= center) << 6 |
                (int(face_roi[i-1, j+1]) >= center) << 5 |
                (int(face_roi[i,   j+1]) >= center) << 4 |
                (int(face_roi[i+1, j+1]) >= center) << 3 |
                (int(face_roi[i+1, j  ]) >= center) << 2 |
                (int(face_roi[i+1, j-1]) >= center) << 1 |
                (int(face_roi[i,   j-1]) >= center) << 0
            )
            lbp_image[i, j] = _UNIFORM_TABLE[binary]

    grid = 5
    h_cell = 100 // grid
    w_cell = 100 // grid
    hist_full = []
    for r in range(grid):
        for c in range(grid):
            cell = lbp_image[r*h_cell:(r+1)*h_cell, c*w_cell:(c+1)*w_cell]
            hist = np.bincount(cell.flatten(), minlength=N_BINS).astype(np.float32)
            s = hist.sum()
            if s > 0:
                hist /= s
            hist_full.extend(hist.tolist())

    vec = np.array(hist_full, dtype=np.float32)
    n = np.linalg.norm(vec)
    if n > 0:
        vec = vec / n
    return vec

# ── Augmentation ──────────────────────────────────────────────────────────────
def _augment_bgr(bgr: np.ndarray) -> list:
    return [
        cv2.convertScaleAbs(bgr, alpha=0.80, beta=0),
        cv2.convertScaleAbs(bgr, alpha=0.90, beta=0),
        cv2.convertScaleAbs(bgr, alpha=1.10, beta=0),
        cv2.convertScaleAbs(bgr, alpha=1.20, beta=0),
    ]

# ── Public API ────────────────────────────────────────────────────────────────
def get_face_encoding(image_base64: str) -> Optional[list]:
    try:
        bgr = _base64_to_bgr(image_base64)
    except Exception:
        return None
    gray, face = _get_best_face(bgr)
    if face is None:
        return None
    vec = _extract_uniform_lbp(gray, face)
    return vec.tolist() if vec is not None else None

def get_face_encodings_multi(images_base64: list) -> Optional[list]:
    encodings = []
    for idx, img_b64 in enumerate(images_base64):
        try:
            bgr = _base64_to_bgr(img_b64)
        except Exception as e:
            print(f"[WARN] Ảnh {idx+1} decode lỗi: {e}"); continue
        gray, face = _get_best_face(bgr)
        if face is None:
            print(f"[WARN] Ảnh {idx+1}: không phát hiện mặt"); continue
        vec = _extract_uniform_lbp(gray, face)
        if vec is None:
            print(f"[WARN] Ảnh {idx+1}: ảnh mờ, bỏ qua"); continue
        encodings.append(vec.tolist())
        for aug_bgr in _augment_bgr(bgr):
            gray_aug, face_aug = _get_best_face(aug_bgr)
            if face_aug is not None:
                vec_aug = _extract_uniform_lbp(gray_aug, face_aug)
                if vec_aug is not None:
                    encodings.append(vec_aug.tolist())
        print(f"[INFO] Ảnh {idx+1}: OK — tổng {len(encodings)} encodings")
    return encodings if encodings else None

# ── Scoring ───────────────────────────────────────────────────────────────────
def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))

def _weighted_score(known_vecs: list, unknown_vec: np.ndarray) -> float:
    sims = [_cosine_similarity(kv, unknown_vec)
            for kv in known_vecs if kv.shape == unknown_vec.shape]
    if not sims:
        return 0.0
    top5 = np.sort(sims)[::-1][:5]
    weights = np.maximum(top5, 0)
    total_w = weights.sum()
    return round(float(np.dot(top5, weights) / total_w), 4) if total_w > 0 else 0.0

# ── Match ─────────────────────────────────────────────────────────────────────
DEEP_DIM        = _deep.EMBED_DIM
LEGACY_BLOCK    = 0.30    # mặt giống 1 nhân viên đã đăng ký bản mới tới mức này → không thử lại bằng LBP
_DEEP_QUALITY   = ("NO_FACE", "FACE_TOO_SMALL", "MULTIPLE_FACES", "NOT_FRONTAL", "BLURRY")


def _known_vectors(employees: list) -> list:
    """[(employee, [vector, ...])] — lấy từ cache RAM nếu có, không thì đọc từ DB."""
    with _cache_lock:
        snapshot = dict(_cache) if len(_cache) > 0 else None
    out = []
    if snapshot is not None:
        emp_map = {emp.id: emp for emp in employees}
        for emp_id, vecs in snapshot.items():
            emp = emp_map.get(emp_id)
            if emp is not None and vecs:
                out.append((emp, vecs))
        return out
    for emp in employees:
        try:
            stored = json.loads(emp.face_encoding)
            vecs = [np.array(e, dtype=np.float32) for e in stored] \
                if isinstance(stored[0], list) else [np.array(stored, dtype=np.float32)]
            out.append((emp, vecs))
        except Exception:
            continue
    return out


def encoding_engine(encoding_json) -> Optional[str]:
    """'deep' (512 chiều) | 'legacy' (LBP) | None nếu chưa đăng ký / dữ liệu hỏng."""
    try:
        stored = json.loads(encoding_json)
        first = stored[0] if isinstance(stored[0], list) else stored
        return "deep" if len(first) == DEEP_DIM else "legacy"
    except Exception:
        return None


def _match_deep(deep_known: list, bgr: np.ndarray, threshold: float) -> dict:
    """So khớp bằng mô hình học sâu với các nhân viên đã đăng ký bản mới."""
    r = _deep.analyze(bgr)
    if not r["ok"]:
        return {"matched": False, "employee": None, "confidence": 0.0,
                "error_code": r["code"], "error_msg": r["msg"], "engine": "deep"}
    probe = r["embedding"]
    scores = sorted(((emp, _deep.score(vecs, probe)) for emp, vecs in deep_known), key=lambda x: x[1], reverse=True)
    best_emp, best = scores[0]
    second = scores[1][1] if len(scores) > 1 else 0.0
    margin = best - second
    print(f"[AI-deep] best={best:.3f} second={second:.3f} margin={margin:.3f} thr={threshold:.2f} "
          f"yaw={r['quality']['yaw']:.2f} sharp={r['quality']['sharpness']:.0f}")

    if best >= threshold and (len(scores) == 1 or margin >= _deep.MATCH_MARGIN):
        return {"matched": True, "employee": best_emp, "confidence": round(best, 4),
                "error_code": None, "error_msg": None, "engine": "deep", "quality": r["quality"]}

    dup = [(e, s) for e, s in scores if s >= threshold and best - s < _deep.DUP_MARGIN]
    if len(dup) >= 2:
        return {"matched": False, "employee": None, "confidence": round(best, 4), "engine": "deep",
                "error_code": "DUPLICATE_FACE",
                "error_msg": "Khuôn mặt khớp với nhiều nhân viên nên không thể xác định danh tính.",
                "candidates": [{"employee": e, "confidence": round(s, 4)} for e, s in dup]}
    if best >= threshold:
        code, msg = "AMBIGUOUS", f"Khuôn mặt chưa rõ ràng ({best*100:.0f}%). Nhìn thẳng và thử lại."
    elif best >= threshold * 0.8:
        code, msg = "LOW_CONFIDENCE", f"Gần khớp ({best*100:.0f}%) nhưng chưa đủ tin cậy. Nhìn thẳng, đủ sáng và thử lại."
    else:
        code, msg = "NOT_REGISTERED", "Khuôn mặt chưa đăng ký hoặc quá khác biệt. Liên hệ quản trị viên."
    return {"matched": False, "employee": None, "confidence": round(best, 4),
            "error_code": code, "error_msg": msg, "engine": "deep"}


def unified_face_match(employees: list, unknown_image_base64: str,
                       threshold: float = THRESHOLD, deep_threshold: Optional[float] = None) -> dict:
    """
    Nhận diện 1 ảnh với danh sách nhân viên.
      threshold       : ngưỡng cho bộ LBP cũ (config face_threshold)
      deep_threshold  : ngưỡng cosine cho bộ học sâu (config face_match_threshold)
    """
    deep_thr = _deep.MATCH_THRESHOLD if deep_threshold is None else deep_threshold
    known = _known_vectors(employees)
    if not known:
        return {"matched": False, "employee": None, "confidence": 0.0,
                "error_code": "NO_EMPLOYEE", "error_msg": "Chưa có nhân viên nào đăng ký."}

    deep_known   = [(e, v) for e, v in known if v[0].shape[0] == DEEP_DIM]
    legacy_known = [(e, v) for e, v in known if v[0].shape[0] != DEEP_DIM]

    deep_res = None
    if deep_known and _deep.available():
        try:
            bgr = _base64_to_bgr(unknown_image_base64)
        except Exception:
            return {"matched": False, "employee": None, "confidence": 0.0,
                    "error_code": "NO_FACE", "error_msg": "Ảnh không hợp lệ."}
        deep_res = _match_deep(deep_known, bgr, deep_thr)
        if deep_res["matched"] or deep_res["error_code"] == "DUPLICATE_FACE":
            return deep_res
        # Không còn nhân viên bản cũ, hoặc mặt này giống 1 người đã đăng ký bản mới → kết luận luôn
        if not legacy_known or deep_res["confidence"] >= LEGACY_BLOCK:
            return deep_res

    if legacy_known:
        res = _match_legacy(legacy_known, unknown_image_base64, threshold)
        if res["matched"] or res.get("error_code") == "DUPLICATE_FACE":
            return res
        # Lỗi chất lượng của bộ học sâu (mờ, nhiều người, quá nhỏ...) chính xác hơn lỗi của LBP
        if deep_res is not None and deep_res["error_code"] in _DEEP_QUALITY:
            return deep_res
        return res
    return deep_res


def _match_legacy(legacy_known: list, unknown_image_base64: str, threshold: float) -> dict:
    """Bộ nhận diện LBP cũ — chỉ cho nhân viên chưa đăng ký lại."""
    unknown_enc = get_face_encoding(unknown_image_base64)
    if unknown_enc is None:
        return {"matched": False, "employee": None, "confidence": 0.0,
                "error_code": "NO_FACE",
                "error_msg": "Không phát hiện khuôn mặt. Nhìn thẳng vào camera và đảm bảo đủ ánh sáng."}

    unknown_vec = np.array(unknown_enc, dtype=np.float32)
    scores = [(emp, _weighted_score(vecs, unknown_vec)) for emp, vecs in legacy_known]

    scores.sort(key=lambda x: x[1], reverse=True)
    best_emp, best_sim = scores[0]
    second_sim = scores[1][1] if len(scores) > 1 else 0.0
    margin = best_sim - second_sim
    is_match = best_sim >= threshold and (len(scores) == 1 or margin >= 0.02)

    print(f"[AI-lbp] best={best_sim:.3f} second={second_sim:.3f} margin={margin:.3f}")

    if not is_match:
        # ── Trùng khuôn mặt: từ 2 nhân viên trở lên cùng đạt ngưỡng và gần như bằng điểm ──
        dup = [(e, s) for e, s in scores if s >= threshold and best_sim - s < DUP_MARGIN]
        if len(dup) >= 2:
            return {"matched": False, "employee": None, "confidence": round(best_sim, 4),
                    "error_code": "DUPLICATE_FACE",
                    "error_msg": "Khuôn mặt khớp với nhiều nhân viên nên không thể xác định danh tính.",
                    "candidates": [{"employee": e, "confidence": round(s, 4)} for e, s in dup]}

        if best_sim >= threshold and margin < 0.03:
            code, msg = "AMBIGUOUS", f"Khuôn mặt không rõ ràng ({best_sim*100:.0f}%). Nhìn thẳng và chụp lại."
        elif best_sim >= threshold * 0.85:
            code, msg = "LOW_CONFIDENCE", f"Gần khớp ({best_sim*100:.0f}%) nhưng chưa đủ tin cậy. Cải thiện ánh sáng."
        elif best_sim >= threshold * 0.65:
            code, msg = "POOR_LIGHT", "Không nhận diện được. Kiểm tra ánh sáng và nhìn thẳng vào camera."
        else:
            code, msg = "NOT_REGISTERED", "Khuôn mặt chưa đăng ký hoặc quá khác biệt. Liên hệ quản trị viên."
        return {"matched": False, "employee": None, "confidence": round(best_sim, 4),
                "error_code": code, "error_msg": msg}

    return {"matched": True, "employee": best_emp, "confidence": round(best_sim, 4),
            "error_code": None, "error_msg": None}

MIN_REG_PHOTOS    = 3      # số ảnh đạt chất lượng tối thiểu để đăng ký
REG_SAME_PERSON   = 0.25   # ảnh có điểm trung bình với các ảnh còn lại thấp hơn mức này → không cùng 1 người


def deep_available() -> bool:
    return _deep.available()


def register_encodings_deep(images_base64: list) -> dict:
    """
    Mã hóa ảnh đăng ký bằng mô hình học sâu, kiểm tra từng ảnh:
      - phát hiện mặt, đủ lớn, nhìn thẳng, không mờ, chỉ 1 người trong khung
      - các ảnh phải cùng 1 người (loại ảnh lọt người khác vào khung)
    Trả về {"encodings": [list 512 số], "rejected": [{"index", "code", "msg"}], "total": n}
    """
    good, rejected = [], []
    for idx, img_b64 in enumerate(images_base64):
        try:
            bgr = _base64_to_bgr(img_b64)
        except Exception:
            rejected.append({"index": idx + 1, "code": "BAD_IMAGE", "msg": "Ảnh không hợp lệ"}); continue
        r = _deep.analyze(bgr)
        if r["ok"]:
            good.append((idx + 1, r["embedding"]))
        else:
            rejected.append({"index": idx + 1, "code": r["code"], "msg": r["msg"]})

    # Loại ảnh không cùng người với phần còn lại (lặp lại: bỏ ảnh lệch nhất mỗi vòng)
    while len(good) >= 3:
        mat = np.stack([v for _, v in good])
        sims = mat @ mat.T
        mean_other = (sims.sum(axis=1) - 1.0) / (len(good) - 1)
        worst = int(np.argmin(mean_other))
        if mean_other[worst] >= REG_SAME_PERSON:
            break
        rejected.append({"index": good[worst][0], "code": "DIFFERENT_PERSON",
                         "msg": "Ảnh không giống các ảnh còn lại (có thể có người khác trong khung)"})
        good.pop(worst)

    return {"encodings": [np.round(v, 5).tolist() for _, v in good],
            "rejected": sorted(rejected, key=lambda x: x["index"]), "total": len(images_base64)}


def find_similar_employees(new_encodings: list, employees: list, exclude_id: int,
                           threshold: float = THRESHOLD) -> list:
    """
    Dùng lúc đăng ký khuôn mặt: tìm nhân viên KHÁC đã có khuôn mặt quá giống bộ encoding mới
    (điểm trung bình >= threshold) → đăng ký xong sẽ bị nhận diện trùng khi chấm công.
    Trả về [(employee, score)] sắp xếp giảm dần theo điểm.
    """
    new_vecs = [np.array(e, dtype=np.float32) for e in new_encodings]
    if not new_vecs:
        return []
    is_deep = new_vecs[0].shape[0] == DEEP_DIM
    found = []
    for emp in employees:
        if emp.id == exclude_id or not emp.face_encoding:
            continue
        try:
            stored = json.loads(emp.face_encoding)
            known_vecs = [np.array(e, dtype=np.float32) for e in stored] \
                if isinstance(stored[0], list) else [np.array(stored, dtype=np.float32)]
        except Exception:
            continue
        if known_vecs[0].shape != new_vecs[0].shape:
            continue            # khác loại mã hóa (nhân viên bản cũ) → chưa so sánh được
        if is_deep:
            score = float(np.mean([_deep.score(known_vecs, v) for v in new_vecs]))
        else:
            score = float(np.mean([_weighted_score(known_vecs, v) for v in new_vecs]))
        if score >= threshold:
            found.append((emp, round(score, 4)))
    found.sort(key=lambda x: x[1], reverse=True)
    return found


def compare_faces(known_encoding_json: str, unknown_image_base64: str,
                  threshold: float = THRESHOLD) -> Tuple[bool, float]:
    unknown_enc = get_face_encoding(unknown_image_base64)
    if unknown_enc is None:
        return False, 0.0
    unknown_vec = np.array(unknown_enc, dtype=np.float32)
    stored = json.loads(known_encoding_json)
    known_vecs = [np.array(e, dtype=np.float32) for e in stored] \
        if isinstance(stored[0], list) else [np.array(stored, dtype=np.float32)]
    score = _weighted_score(known_vecs, unknown_vec)
    return score >= threshold, score

def detect_faces_in_image(image_base64: str) -> int:
    try:
        bgr = _base64_to_bgr(image_base64)
        gray = _preprocess_gray(bgr)
        return len(_detect_faces(gray))
    except Exception:
        return 0