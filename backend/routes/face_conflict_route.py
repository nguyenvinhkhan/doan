"""
Quản lý các trường hợp khuôn mặt bị nhận diện trùng nhiều nhân viên (admin / viewer xem, admin xử lý).
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from database import get_db
from auth import require_admin, require_staff
import face_conflict as fc
import models

router = APIRouter()


def _get_or_404(db: Session, conflict_id: int) -> models.FaceConflict:
    conflict = db.query(models.FaceConflict).filter(models.FaceConflict.id == conflict_id).first()
    if not conflict:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi trùng khuôn mặt")
    return conflict


@router.get("/summary")
def summary(db: Session = Depends(get_db), _=Depends(require_staff)):
    """Số nhóm đang trùng khuôn mặt và số nhân viên đang bị yêu cầu đăng ký lại (hiển thị cảnh báo)."""
    open_count = db.query(models.FaceConflict).filter(models.FaceConflict.status == "open").count()
    flagged = db.query(models.Employee).filter(
        models.Employee.face_reregister_required == True,   # noqa: E712
        models.Employee.is_active == True,                  # noqa: E712
    ).all()
    upgrade = sum(1 for e in flagged if e.face_reregister_reason == "upgrade")
    return {"open": open_count,
            "employees_pending": len(flagged) - upgrade,    # được yêu cầu vì trùng khuôn mặt
            "upgrade_pending": upgrade}                     # được yêu cầu để chuyển sang bộ nhận diện mới


@router.get("/")
def list_conflicts(
    status: str = Query("open", pattern="^(open|resolved|dismissed|all)$"),
    db: Session = Depends(get_db),
    _=Depends(require_staff),
):
    q = db.query(models.FaceConflict)
    if status != "all":
        q = q.filter(models.FaceConflict.status == status)
    rows = q.order_by(models.FaceConflict.last_seen.desc()).limit(200).all()
    return [fc.serialize(db, c) for c in rows]


@router.post("/{conflict_id}/request-reregister")
def request_reregister(conflict_id: int, db: Session = Depends(get_db), _=Depends(require_admin)):
    """Yêu cầu ngay tất cả nhân viên trong nhóm đăng ký lại khuôn mặt (không chờ đủ số lần trùng)."""
    conflict = _get_or_404(db, conflict_id)
    if conflict.status != "open":
        raise HTTPException(status_code=400, detail="Bản ghi này đã được xử lý")
    newly = fc.request_reregister(db, conflict)
    return {"message": "Đã yêu cầu đăng ký lại khuôn mặt", "newly_flagged": len(newly),
            "conflict": fc.serialize(db, conflict)}


@router.post("/{conflict_id}/dismiss")
def dismiss(conflict_id: int, payload: dict = None, db: Session = Depends(get_db), _=Depends(require_admin)):
    """Bỏ qua (ví dụ hai người giống nhau thật và admin chấm công thủ công). Gỡ yêu cầu đăng ký lại."""
    conflict = _get_or_404(db, conflict_id)
    if conflict.status != "open":
        raise HTTPException(status_code=400, detail="Bản ghi này đã được xử lý")
    fc.dismiss(db, conflict, (payload or {}).get("note"))
    return {"message": "Đã bỏ qua", "conflict": fc.serialize(db, conflict)}
