"""
Quản lý thiết bị được phép nhận diện khuôn mặt (admin tạo / bật tắt / cấp mã ghép nối / xóa).
Việc ghép nối từ phía thiết bị nằm ở public_route (/public/devices/pair).
"""
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from database import get_db
from auth import require_admin, require_staff
import device_auth as da
import models

router = APIRouter()


def _serialize(d: models.Device, show_code: bool) -> dict:
    now = da.now_utc()
    code_valid = bool(d.pairing_code and d.pairing_expires and d.pairing_expires > now)
    if not d.is_active:
        status = "disabled"
    elif d.token_hash:
        status = "paired"
    elif code_valid:
        status = "pending"       # đang chờ nhập mã
    else:
        status = "unpaired"      # chưa ghép nối và mã đã hết hạn
    return {
        "id": d.id,
        "name": d.name,
        "status": status,
        "is_active": d.is_active,
        "online": bool(d.last_seen and now - d.last_seen < da.ONLINE_WINDOW),
        "paired": bool(d.token_hash),
        "paired_at": d.paired_at.isoformat() if d.paired_at else None,
        "last_seen": d.last_seen.isoformat() if d.last_seen else None,
        "last_ip": d.last_ip,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        "pairing_code": d.pairing_code if (show_code and code_valid) else None,
        "pairing_expires": d.pairing_expires.isoformat() if (show_code and code_valid) else None,
    }


def _get_or_404(db: Session, device_id: int) -> models.Device:
    d = db.query(models.Device).filter(models.Device.id == device_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Không tìm thấy thiết bị")
    return d


@router.get("/")
def list_devices(db: Session = Depends(get_db), user=Depends(require_staff)):
    """Danh sách thiết bị + trạng thái giới hạn thiết bị. Mã ghép nối chỉ admin mới thấy."""
    is_admin = user.role == "admin"
    devices = db.query(models.Device).order_by(models.Device.id).all()
    return {
        "restriction": da.restriction_enabled(db),
        "devices": [_serialize(d, is_admin) for d in devices],
    }


@router.post("/")
def create_device(payload: dict, db: Session = Depends(get_db), _=Depends(require_admin)):
    """Tạo thiết bị mới và cấp ngay mã ghép nối (hiệu lực 10 phút)."""
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Vui lòng nhập tên thiết bị")
    if len(name) > 100:
        raise HTTPException(status_code=400, detail="Tên thiết bị tối đa 100 ký tự")
    d = models.Device(name=name, is_active=True)
    db.add(d)
    db.commit()
    db.refresh(d)
    da.issue_pairing_code(db, d)
    db.refresh(d)
    return _serialize(d, True)


@router.post("/{device_id}/pairing-code")
def new_pairing_code(device_id: int, db: Session = Depends(get_db), _=Depends(require_admin)):
    """Cấp mã ghép nối mới (dùng để ghép nối lại, ví dụ đổi máy). Token cũ vẫn dùng được tới khi ghép nối xong."""
    d = _get_or_404(db, device_id)
    if not d.is_active:
        raise HTTPException(status_code=400, detail="Thiết bị đang bị tắt, hãy bật lại trước")
    da.issue_pairing_code(db, d)
    db.refresh(d)
    return _serialize(d, True)


@router.patch("/{device_id}")
def update_device(device_id: int, payload: dict, db: Session = Depends(get_db), _=Depends(require_admin)):
    d = _get_or_404(db, device_id)
    if "name" in payload:
        name = str(payload["name"] or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Tên thiết bị không được để trống")
        d.name = name[:100]
    if "is_active" in payload:
        d.is_active = bool(payload["is_active"])
        if not d.is_active:           # tắt thiết bị → hủy luôn mã ghép nối đang chờ
            d.pairing_code = None
            d.pairing_expires = None
    db.commit()
    db.refresh(d)
    return _serialize(d, True)


@router.delete("/{device_id}")
def delete_device(device_id: int, db: Session = Depends(get_db), _=Depends(require_admin)):
    d = _get_or_404(db, device_id)
    db.delete(d)
    db.commit()
    return {"message": "Đã xóa thiết bị"}
