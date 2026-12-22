"""
Route công khai — không cần JWT.
Dùng cho trang điểm danh realtime (màn hình kiosk/tablet).
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from datetime import datetime, timezone, timedelta, date
import time
import threading
import asyncio

VN_TZ = timezone(timedelta(hours=7))
from database import get_db
from ai.detector import unified_face_match
from routes.config_route import get_config
from attendance_calc import load_rules, calc_day, is_late, fmt_hhmm
from face_conflict import report_duplicate
import device_auth
from schemas import FaceCheckIn, DevicePairRequest
from websocket import notify_attendance
import models

router = APIRouter()


# ── Rate Limiter đơn giản (in-memory, per-IP) ─────────────────────────────────
_rate_data: dict = {}
_rate_lock = threading.Lock()
MAX_CALLS   = 5
TIME_WINDOW = 10

def _check_rate_limit(ip: str):
    now = time.time()
    with _rate_lock:
        timestamps = _rate_data.get(ip, [])
        timestamps = [t for t in timestamps if now - t < TIME_WINDOW]
        if len(timestamps) >= MAX_CALLS:
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "RATE_LIMIT",
                    "msg": f"Quá nhiều yêu cầu. Vui lòng chờ {TIME_WINDOW} giây rồi thử lại.",
                }
            )
        timestamps.append(now)
        _rate_data[ip] = timestamps


# ── Cooldown per-employee ─────────────────────────────────────────────────────
_emp_cooldown: dict = {}
_cooldown_lock = threading.Lock()
EMP_COOLDOWN = 30  # giây

def _check_employee_cooldown(emp_id: int):
    now = time.time()
    with _cooldown_lock:
        last = _emp_cooldown.get(emp_id, 0)
        remaining = EMP_COOLDOWN - (now - last)
        if remaining > 0:
            raise HTTPException(status_code=429, detail={
                "code": "EMPLOYEE_COOLDOWN",
                "msg":  f"Vừa điểm danh xong. Vui lòng chờ {int(remaining)} giây.",
            })
        _emp_cooldown[emp_id] = now


# ── Endpoints ─────────────────────────────────────────────────────────────────

def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.get("/device-status")
def device_status(request: Request, db: Session = Depends(get_db)):
    """
    Trang điểm danh gọi khi mở để biết thiết bị có được phép nhận diện không.
    restricted: hệ thống đang bật giới hạn thiết bị; allowed: thiết bị này được phép.
    """
    restricted = device_auth.restriction_enabled(db)
    device = device_auth.find_device(db, device_auth.token_from_request(request)) if restricted else None
    return {
        "restricted": restricted,
        "allowed": (not restricted) or device is not None,
        "name": device.name if device else None,
    }


@router.post("/devices/pair")
def pair_device(payload: DevicePairRequest, request: Request, db: Session = Depends(get_db)):
    """Thiết bị nhập mã ghép nối do admin cấp → nhận token để lưu trong trình duyệt."""
    device, token = device_auth.pair_device(db, payload.code, _client_ip(request))
    return {"token": token, "name": device.name}


@router.post("/face-checkin")
async def public_face_checkin(
    request: Request,
    payload: FaceCheckIn,
    db: Session = Depends(get_db),
):
    """Điểm danh công khai — không cần token."""

    # Rate limit + giới hạn thiết bị được phép nhận diện
    client_ip = _client_ip(request)
    _check_rate_limit(client_ip)
    device_auth.require_allowed_device(request, db, client_ip)

    now   = datetime.now(VN_TZ)
    today = now.date().isoformat()

    employees = db.query(models.Employee).filter(
        models.Employee.is_active == True,
        models.Employee.face_encoding.isnot(None),
    ).all()

    if not employees:
        raise HTTPException(status_code=404, detail={
            "code": "NO_EMPLOYEES",
            "msg": "Chưa có nhân viên nào đăng ký khuôn mặt",
        })

    threshold = float(get_config(db, "face_threshold"))                    # ngưỡng bộ LBP cũ
    deep_threshold = float(get_config(db, "face_match_threshold"))         # ngưỡng bộ học sâu

    # ── Nhận diện bằng hàm dùng chung ────────────────────────────────────────
    result = unified_face_match(employees, payload.image_base64, threshold, deep_threshold)

    if not result["matched"]:
        # Từ 2 nhân viên trở lên cùng khớp → ghi nhận xung đột, yêu cầu đăng ký lại khi lặp lại nhiều lần.
        # Không trả tên các nhân viên liên quan ra màn hình công khai.
        if result.get("error_code") == "DUPLICATE_FACE":
            info = report_duplicate(db, result["candidates"], now)
            raise HTTPException(status_code=409, detail={
                "code":       "DUPLICATE_FACE",
                "msg":        "Khuôn mặt khớp với nhiều nhân viên nên không thể xác định danh tính. "
                              "Hệ thống đã ghi nhận và sẽ yêu cầu các nhân viên liên quan đăng ký lại khuôn mặt.",
                "confidence": result["confidence"],
                "reregister_requested": info["required"],
            })
        raise HTTPException(status_code=404, detail={
            "code":       result["error_code"],
            "msg":        result["error_msg"],
            "confidence": result["confidence"],
        })

    best_emp = result["employee"]
    best_sim = result["confidence"]

    # ── Cooldown per-employee (chặn check-in/out liên tiếp cùng người) ────────
    _check_employee_cooldown(best_emp.id)

    # ── Ghi chấm công ─────────────────────────────────────────────────────────
    record = db.query(models.Attendance).filter(
        models.Attendance.employee_id == best_emp.id,
        models.Attendance.date == today,
    ).first()
    rules = load_rules(db)   # giờ làm, mốc trễ, nghỉ trưa, ... (bảng system_configs)

    if record:
        if record.check_out:
            raise HTTPException(status_code=400, detail={
                "code": "ALREADY_CHECKED_OUT",
                "msg":  f"{best_emp.full_name} đã điểm danh ra ca rồi.",
            })
        # Tính số liệu ngày công tại thời điểm check-out
        calc = calc_day(record.check_in, now, rules, record.note, is_today=True)
        record.check_out = now
        db.commit()
        event = {
            "action":         "check_out",
            "employee":       best_emp.full_name,
            "employee_code":  best_emp.employee_code,
            "department":     best_emp.department,
            "confidence":     best_sim,
            "confidence_pct": f"{best_sim*100:.1f}%",
            "time":           now.isoformat(),
            # Về sớm: early_minutes > 0 nghĩa là check-out trước giờ kết thúc ca
            "early_leave":    calc["early_minutes"] > 0,
            "early_minutes":  calc["early_minutes"],
            "late_minutes":   calc["late_minutes"],
            "work_minutes":   calc["work_minutes"],
            "work_credit":    calc["work_credit"],
            "overtime_minutes": calc["overtime_minutes"],
            "work_end":       fmt_hhmm(rules.work_end),
        }
        # Broadcast realtime đến tất cả màn hình kiosk đang mở
        asyncio.create_task(notify_attendance(event))
        return event
    else:
        status = "late" if is_late(now, rules) else "present"
        calc   = calc_day(now, None, rules, is_today=True)

        db.add(models.Attendance(
            employee_id=best_emp.id,
            check_in=now,
            date=today,
            status=status,
            confidence=best_sim,
        ))
        db.commit()
        event = {
            "action":          "check_in",
            "employee":        best_emp.full_name,
            "employee_code":   best_emp.employee_code,
            "department":      best_emp.department,
            "confidence":      best_sim,
            "confidence_pct":  f"{best_sim*100:.1f}%",
            "status":          status,
            "late_threshold":  fmt_hhmm(rules.late_from),
            "work_start":      fmt_hhmm(rules.work_start),
            "late_minutes":    calc["late_minutes"],   # số phút trễ so với giờ bắt đầu làm
            "time":            now.isoformat(),
        }
        # Broadcast realtime đến tất cả màn hình kiosk đang mở
        asyncio.create_task(notify_attendance(event))
        return event


@router.get("/today-feed")
def get_today_feed(db: Session = Depends(get_db)):
    """Lấy nhật ký chấm công hôm nay — public, dùng cho trang kiosk."""
    today = datetime.now(VN_TZ).date().isoformat()
    records = db.query(models.Attendance, models.Employee).join(
        models.Employee, models.Attendance.employee_id == models.Employee.id
    ).filter(
        models.Attendance.date == today
    ).order_by(models.Attendance.check_in.desc()).all()

    rules = load_rules(db)
    feed = []
    for att, emp in records:
        calc = calc_day(att.check_in, att.check_out, rules, att.note, is_today=True)
        if att.check_out:
            feed.append({
                "action": "check_out",
                "employee": emp.full_name,
                "employee_code": emp.employee_code,
                "department": emp.department,
                "confidence": att.confidence,
                "status": att.status,
                "time": att.check_out.isoformat() if att.check_out else None,
                "early_minutes": calc["early_minutes"],
                "overtime_minutes": calc["overtime_minutes"],
                "work_credit": calc["work_credit"],
            })
        if att.check_in:
            feed.append({
                "action": "check_in",
                "employee": emp.full_name,
                "employee_code": emp.employee_code,
                "department": emp.department,
                "confidence": att.confidence,
                "status": att.status,
                "time": att.check_in.isoformat() if att.check_in else None,
                "late_minutes": calc["late_minutes"],
            })
    feed.sort(key=lambda x: x["time"] or "", reverse=True)
    return feed[:50]


@router.get("/debug/encoding-info")
def debug_encoding_info(db: Session = Depends(get_db)):
    """Endpoint tạm — kiểm tra encoding dimension trong DB."""
    import json
    employees = db.query(models.Employee).filter(
        models.Employee.face_encoding.isnot(None)
    ).all()
    result = []
    for emp in employees:
        try:
            stored = json.loads(emp.face_encoding)
            if isinstance(stored[0], list):
                dim = len(stored[0])
                count = len(stored)
            else:
                dim = len(stored)
                count = 1
            result.append({"name": emp.full_name, "encodings": count, "dim": dim})
        except Exception as e:
            result.append({"name": emp.full_name, "error": str(e)})
    return {"employees": result}