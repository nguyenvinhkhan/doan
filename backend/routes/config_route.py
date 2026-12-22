from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from database import get_db
from auth import get_current_user, require_admin, require_staff
import models

router = APIRouter()

# Cấu hình mặc định
DEFAULT_CONFIGS = [
    {
        "key": "work_start",
        "value": "07:30",
        "label": "Giờ bắt đầu làm việc",
    },
    {
        "key": "work_end",
        "value": "17:30",
        "label": "Giờ kết thúc làm việc",
    },
    {
        "key": "late_hour",
        "value": "7",
        "label": "Mốc đi trễ — Giờ (0-23)",
    },
    {
        "key": "late_minute",
        "value": "35",
        "label": "Mốc đi trễ — Phút (0-59)",
    },
    {
        "key": "lunch_start",
        "value": "12:00",
        "label": "Giờ bắt đầu nghỉ trưa (không tính công)",
    },
    {
        "key": "lunch_end",
        "value": "13:00",
        "label": "Giờ kết thúc nghỉ trưa",
    },
    {
        "key": "early_leave_grace",
        "value": "0",
        "label": "Cho phép về sớm tối đa (phút) — trong mức này không bị tính về sớm",
    },
    {
        "key": "missing_checkout_credit",
        "value": "0.5",
        "label": "Công khi quên check-out (0 - 1)",
    },
    {
        "key": "ot_min_minutes",
        "value": "30",
        "label": "Tăng ca: ở lại sau giờ tan ca tối thiểu bao nhiêu phút mới tính (phút)",
    },
    {
        "key": "ot_max_minutes",
        "value": "240",
        "label": "Tăng ca: tối đa mỗi ngày (phút)",
    },
    {
        "key": "face_conflict_min_hits",
        "value": "3",
        "label": "Số lần quét bị trùng khuôn mặt (cách nhau ≥ 30 giây) trước khi tự yêu cầu đăng ký lại",
    },
    {
        "key": "face_match_threshold",
        "value": "0.45",
        "label": "Ngưỡng nhận diện khuôn mặt — bộ học sâu (0.30 - 0.80, càng cao càng chặt)",
    },
    {
        "key": "face_threshold",
        "value": "0.75",
        "label": "Ngưỡng nhận diện — bộ LBP cũ (chỉ cho nhân viên chưa đăng ký lại)",
    },
    {
        "key": "device_restriction",
        "value": "false",
        "label": "Chỉ cho phép thiết bị đã được cấp phép nhận diện khuôn mặt (true / false)",
    },
]

# Cấu hình đã bỏ — xóa khỏi DB khi khởi động
OBSOLETE_CONFIG_KEYS = ["allowed_ips"]


def init_default_configs(db: Session):
    """Tạo cấu hình mặc định nếu chưa có."""
    for cfg in DEFAULT_CONFIGS:
        exists = db.query(models.SystemConfig).filter(
            models.SystemConfig.key == cfg["key"]
        ).first()
        if not exists:
            db.add(models.SystemConfig(**cfg))
    db.query(models.SystemConfig).filter(
        models.SystemConfig.key.in_(OBSOLETE_CONFIG_KEYS)
    ).delete(synchronize_session=False)
    db.commit()


def get_config(db: Session, key: str) -> str:
    """Lấy giá trị cấu hình theo key, trả về giá trị mặc định nếu chưa có."""
    record = db.query(models.SystemConfig).filter(
        models.SystemConfig.key == key
    ).first()
    if record:
        return record.value
    # Tìm trong DEFAULT_CONFIGS
    for cfg in DEFAULT_CONFIGS:
        if cfg["key"] == key:
            return cfg["value"]
    return ""


@router.get("/")
def list_configs(
    db: Session = Depends(get_db),
    _=Depends(require_staff),
):
    """Lấy toàn bộ cấu hình hệ thống."""
    init_default_configs(db)
    configs = db.query(models.SystemConfig).all()
    return [
        {
            "id": c.id,
            "key": c.key,
            "value": c.value,
            "label": c.label,
            "updated_at": c.updated_at,
        }
        for c in configs
    ]


@router.put("/{key}")
def update_config(
    key: str,
    payload: dict,
    db: Session = Depends(get_db),
    _=Depends(require_admin),
):
    """Cập nhật giá trị cấu hình theo key."""
    value = payload.get("value")
    if value is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=400, detail="Thiếu giá trị value")
    
    # Validate giá trị
    from fastapi import HTTPException
    if key == "late_hour":
        try:
            v = int(value)
            if not (0 <= v <= 23):
                raise HTTPException(status_code=400, detail="Giờ phải từ 0 đến 23")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Giờ phải là số nguyên (0-23)")
    if key == "late_minute":
        try:
            v = int(value)
            if not (0 <= v <= 59):
                raise HTTPException(status_code=400, detail="Phút phải từ 0 đến 59")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Phút phải là số nguyên (0-59)")
    if key == "face_match_threshold":
        try:
            v = float(value)
            if not (0.30 <= v <= 0.80):
                raise HTTPException(status_code=400, detail="Ngưỡng phải từ 0.30 đến 0.80")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Ngưỡng phải là số thực")
    if key == "face_threshold":
        try:
            v = float(value)
            if not (0.0 <= v <= 1.0):
                raise HTTPException(status_code=400, detail="Ngưỡng phải từ 0.0 đến 1.0")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Ngưỡng phải là số thực")
    if key == "early_leave_grace":
        try:
            v = int(value)
            if not (0 <= v <= 240):
                raise HTTPException(status_code=400, detail="Số phút phải từ 0 đến 240")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Số phút phải là số nguyên (0-240)")
    if key == "device_restriction":
        if str(value).strip().lower() not in ("true", "false"):
            raise HTTPException(status_code=400, detail="Giá trị phải là true hoặc false")
        value = str(value).strip().lower()
    if key == "face_conflict_min_hits":
        try:
            v = int(value)
            if not (1 <= v <= 20):
                raise HTTPException(status_code=400, detail="Số lần phải từ 1 đến 20")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Số lần phải là số nguyên (1-20)")
    if key in ("ot_min_minutes", "ot_max_minutes"):
        try:
            v = int(value)
            if not (0 <= v <= 720):
                raise HTTPException(status_code=400, detail="Số phút phải từ 0 đến 720")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Số phút phải là số nguyên (0-720)")
    if key == "missing_checkout_credit":
        try:
            v = float(value)
            if not (0.0 <= v <= 1.0):
                raise HTTPException(status_code=400, detail="Công phải từ 0 đến 1")
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Công phải là số thực (0 - 1)")
    if key in ("work_start", "work_end", "lunch_start", "lunch_end"):
        import re
        if not re.match(r"^\d{2}:\d{2}$", str(value)):
            raise HTTPException(status_code=400, detail="Định dạng giờ phải là HH:MM (vd: 08:00)")

    record = db.query(models.SystemConfig).filter(
        models.SystemConfig.key == key
    ).first()

    if record:
        record.value = str(value)
    else:
        # Tìm label mặc định
        label = next((c["label"] for c in DEFAULT_CONFIGS if c["key"] == key), key)
        db.add(models.SystemConfig(key=key, value=str(value), label=label))

    db.commit()
    if record:
        db.refresh(record)
    return {
        "message": "Cập nhật thành công",
        "key": key,
        "value": str(value),
        "updated_at": record.updated_at if record else None
    }