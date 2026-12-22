"""
Luồng xử lý khi khuôn mặt bị nhận diện TRÙNG với từ 2 nhân viên trở lên.

1. Quét tại kiosk (public_route): bộ so khớp phát hiện >= 2 nhân viên cùng đạt ngưỡng và gần như
   bằng điểm  →  report_duplicate() ghi nhận 1 "xung đột" (face_conflicts) cho nhóm nhân viên đó.
2. Cùng nhóm bị trùng nhiều lần (face_conflict_min_hits, mỗi lần cách nhau >= 30 giây, để một
   khung hình xấu không bị coi là trùng) → TẤT CẢ nhân viên trong nhóm bị đánh dấu
   face_reregister_required = True. Nhân viên thấy yêu cầu khi đăng nhập; admin thấy ở tab
   "Trùng khuôn mặt" và có thể yêu cầu ngay, bỏ qua, hoặc xóa khuôn mặt của một người.
3. Đăng ký lại (employee_route.register_face): bộ encoding mới được so với mọi nhân viên khác;
   nếu vẫn quá giống thì từ chối. Đăng ký thành công → on_face_registered() gỡ cờ và tự đóng
   xung đột khi không còn ai trong nhóm bị yêu cầu đăng ký lại.
"""
from datetime import datetime
from sqlalchemy.exc import IntegrityError
import models

HIT_COOLDOWN = 30          # giây: 2 lần trùng cách nhau ít hơn mức này chỉ tính là 1
DEFAULT_MIN_HITS = 3


# ── Tiện ích ──────────────────────────────────────────────────────────────────
def conflict_ids(conflict) -> list:
    return [int(x) for x in (conflict.employee_ids or "").split(",") if x.strip()]


def _min_hits(db) -> int:
    from routes.config_route import get_config
    try:
        return max(1, int(get_config(db, "face_conflict_min_hits")))
    except Exception:
        return DEFAULT_MIN_HITS


def _open_conflicts(db):
    return db.query(models.FaceConflict).filter(models.FaceConflict.status == "open").all()


def _employees(db, ids):
    if not ids:
        return []
    return db.query(models.Employee).filter(models.Employee.id.in_(ids)).all()


# ── Nâng cấp bộ nhận diện: nhân viên còn dùng mã hóa cũ (LBP) phải đăng ký lại ──
def flag_legacy_faces(db) -> int:
    """
    Gọi khi khởi động: nhân viên đang hoạt động có khuôn mặt mã hóa bằng bộ cũ (LBP) được yêu cầu đăng ký lại
    (lý do "upgrade"). Họ vẫn chấm công được bằng dữ liệu cũ cho tới khi đăng ký lại. Không làm gì nếu
    model học sâu chưa sẵn sàng. Trả về số nhân viên mới bị đánh dấu.
    """
    from ai.detector import encoding_engine, deep_available
    if not deep_available():
        return 0
    n = 0
    rows = db.query(models.Employee).filter(
        models.Employee.is_active == True,                 # noqa: E712
        models.Employee.face_encoding.isnot(None),
    ).all()
    for emp in rows:
        if encoding_engine(emp.face_encoding) == "legacy" and not emp.face_reregister_required:
            emp.face_reregister_required = True
            emp.face_reregister_reason = "upgrade"
            n += 1
    db.commit()
    return n


# ── Đánh dấu / gỡ cờ yêu cầu đăng ký lại ──────────────────────────────────────
def flag_employees(db, ids) -> list:
    """Đánh dấu yêu cầu đăng ký lại. Trả về danh sách nhân viên MỚI bị đánh dấu."""
    newly = []
    for emp in _employees(db, ids):
        if not emp.face_reregister_required:
            emp.face_reregister_required = True
            newly.append(emp)
        emp.face_reregister_reason = "duplicate"      # trùng khuôn mặt quan trọng hơn lý do nâng cấp
    return newly


def _release_flags(db, ids, keep_flag=()):
    """Gỡ cờ cho các nhân viên không còn nằm trong xung đột đang mở nào khác."""
    still_in_open = set()
    for c in _open_conflicts(db):
        still_in_open.update(conflict_ids(c))
    for emp in _employees(db, ids):
        if emp.id in keep_flag or emp.id in still_in_open:
            continue
        if emp.face_reregister_reason == "upgrade":
            continue                                   # yêu cầu nâng cấp không thuộc về xung đột nào
        emp.face_reregister_required = False
        emp.face_reregister_reason = None


# ── 1. Ghi nhận khi quét bị trùng ─────────────────────────────────────────────
def report_duplicate(db, candidates: list, now: datetime) -> dict:
    """
    candidates: [{"employee": Employee, "confidence": float}, ...] (>= 2 phần tử)
    Trả về {"conflict": FaceConflict, "required": bool, "newly_flagged": [Employee]}
    """
    ids = sorted({c["employee"].id for c in candidates})
    key = "-".join(str(i) for i in ids)
    best = max(c["confidence"] for c in candidates)

    conflict = db.query(models.FaceConflict).filter(models.FaceConflict.key == key).first()
    if conflict is None:
        conflict = models.FaceConflict(
            key=key, employee_ids=",".join(str(i) for i in ids), best_confidence=best,
            hit_count=1, status="open", source="checkin", first_seen=now, last_seen=now,
        )
        db.add(conflict)
        try:
            db.flush()
        except IntegrityError:          # 2 request cùng tạo 1 nhóm → dùng bản ghi đã có
            db.rollback()
            conflict = db.query(models.FaceConflict).filter(models.FaceConflict.key == key).first()
    elif conflict.status == "resolved":                 # đã xử lý nhưng lại trùng → mở lại
        conflict.status = "open"
        conflict.hit_count = 1
        conflict.first_seen = now
        conflict.last_seen = now
        conflict.best_confidence = best
        conflict.resolved_at = None
        conflict.resolved_note = None
    elif conflict.status == "open":
        if conflict.last_seen is None or (now - conflict.last_seen).total_seconds() >= HIT_COOLDOWN:
            conflict.hit_count = (conflict.hit_count or 0) + 1
            conflict.last_seen = now
        conflict.best_confidence = max(conflict.best_confidence or 0.0, best)
    # status == "dismissed": admin đã bỏ qua → không đếm, không đánh dấu

    required = conflict.status == "open" and (conflict.hit_count or 0) >= _min_hits(db)
    newly = flag_employees(db, ids) if required else []
    db.commit()
    db.refresh(conflict)
    return {"conflict": conflict, "required": required, "newly_flagged": newly}


# ── 2. Admin xử lý ────────────────────────────────────────────────────────────
def request_reregister(db, conflict) -> list:
    """Admin yêu cầu ngay tất cả nhân viên trong nhóm đăng ký lại."""
    newly = flag_employees(db, conflict_ids(conflict))
    db.commit()
    return newly


def dismiss(db, conflict, note: str = None):
    """Admin xác nhận không phải lỗi (hoặc chấp nhận) → bỏ qua, gỡ cờ."""
    conflict.status = "dismissed"
    conflict.resolved_at = datetime.now().astimezone()
    conflict.resolved_note = note or "Quản trị viên bỏ qua"
    db.flush()
    _release_flags(db, conflict_ids(conflict))
    db.commit()


# ── 3. Tự đóng xung đột khi dữ liệu thay đổi ──────────────────────────────────
def _close(db, conflict, note: str):
    conflict.status = "resolved"
    conflict.resolved_at = datetime.now().astimezone()
    conflict.resolved_note = note


def on_face_registered(db, employee_id: int) -> list:
    """
    Gọi sau khi nhân viên đăng ký khuôn mặt thành công (đã qua kiểm tra trùng).
    Gỡ cờ của nhân viên; đóng các xung đột mà không còn ai bị yêu cầu đăng ký lại.
    Trả về danh sách xung đột vừa được đóng.
    """
    emp = db.query(models.Employee).filter(models.Employee.id == employee_id).first()
    if emp:
        emp.face_reregister_required = False
        emp.face_reregister_reason = None
        db.flush()
    closed = []
    for c in _open_conflicts(db):
        ids = conflict_ids(c)
        if employee_id not in ids:
            continue
        if not any(e.face_reregister_required for e in _employees(db, ids)):
            _close(db, c, "Đã đăng ký lại khuôn mặt")
            closed.append(c)
    db.commit()
    return closed


def close_for_employee(db, employee_id: int, note: str, keep_flag: bool = False) -> list:
    """
    Nhân viên bị xóa / bị xóa khuôn mặt → mọi xung đột đang mở có họ không còn ý nghĩa.
    keep_flag=True: giữ cờ yêu cầu đăng ký lại cho chính nhân viên đó (xóa mặt rồi vẫn phải đăng ký lại).
    """
    closed, members = [], set()
    for c in _open_conflicts(db):
        ids = conflict_ids(c)
        if employee_id in ids:
            _close(db, c, note)
            closed.append(c)
            members.update(ids)
    db.flush()
    _release_flags(db, members, keep_flag=(employee_id,) if keep_flag else ())
    db.commit()
    return closed


# ── Dữ liệu trả về cho API ────────────────────────────────────────────────────
def serialize(db, conflict) -> dict:
    ids = conflict_ids(conflict)
    emps = {e.id: e for e in _employees(db, ids)}
    return {
        "id": conflict.id,
        "status": conflict.status,
        "hit_count": conflict.hit_count,
        "best_confidence": conflict.best_confidence,
        "first_seen": conflict.first_seen.isoformat() if conflict.first_seen else None,
        "last_seen": conflict.last_seen.isoformat() if conflict.last_seen else None,
        "resolved_at": conflict.resolved_at.isoformat() if conflict.resolved_at else None,
        "resolved_note": conflict.resolved_note,
        "employees": [
            {
                "id": i,
                "employee_code": emps[i].employee_code,
                "full_name": emps[i].full_name,
                "department": emps[i].department,
                "has_face": emps[i].has_face,
                "face_reregister_required": bool(emps[i].face_reregister_required),
                "face_reregister_reason": emps[i].face_reregister_reason,
            } if i in emps else {"id": i, "employee_code": "?", "full_name": "(đã xóa)", "department": None,
                                  "has_face": False, "face_reregister_required": False}
            for i in ids
        ],
    }
