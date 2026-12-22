from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import List, Optional
from datetime import datetime, date, timezone, timedelta

VN_TZ = timezone(timedelta(hours=7))  # UTC+7
from database import get_db
from schemas import AttendanceOut
from auth import get_current_user, require_admin, require_staff
from routes.config_route import get_config
from attendance_calc import (
    load_rules, calc_day, new_summary, accumulate, finalize_summary, to_vn,
)
import models

router = APIRouter()

# Route /face-checkin đã được chuyển sang public_route.py (không cần token).
# attendance_route.py chỉ giữ các route quản lý dữ liệu điểm danh.


@router.get("/", response_model=List[AttendanceOut])
def list_attendance(
    date_str: Optional[str] = Query(None, alias="date"),
    employee_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    skip: int = 0,
    limit: int = 200,
    db: Session = Depends(get_db),
    _=Depends(require_staff),
):
    q = db.query(models.Attendance)
    if date_str:
        q = q.filter(models.Attendance.date == date_str)
    if employee_id:
        q = q.filter(models.Attendance.employee_id == employee_id)
    if status:
        q = q.filter(models.Attendance.status == status)
    rows = q.order_by(models.Attendance.date.desc(), models.Attendance.check_in.desc()).offset(skip).limit(limit).all()

    rules = load_rules(db)
    today = datetime.now(VN_TZ).date().isoformat()
    result = []
    for rec in rows:
        item = AttendanceOut.model_validate(rec)
        calc = calc_day(rec.check_in, rec.check_out, rules, rec.note, is_today=(rec.date == today))
        item.late_minutes     = calc["late_minutes"]
        item.early_minutes    = calc["early_minutes"]
        item.work_minutes     = calc["work_minutes"]
        item.work_credit      = calc["work_credit"]
        item.overtime_minutes = calc["overtime_minutes"]
        item.in_progress      = calc["in_progress"]
        item.missing_checkout = calc["missing_checkout"]
        result.append(item)
    return result


@router.get("/stats/summary")
def attendance_summary(
    month: Optional[int] = Query(None),
    year: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    _=Depends(require_staff),
):
    now   = datetime.now(VN_TZ)
    today = now.date()
    m = month or today.month
    y = year or today.year
    prefix = f"{y}-{m:02d}"

    total_employees = db.query(func.count(models.Employee.id)).filter(
        models.Employee.is_active == True).scalar()
    present = db.query(func.count(models.Attendance.id)).filter(
        models.Attendance.date.like(f"{prefix}%"),
        models.Attendance.status == "present").scalar()
    late = db.query(func.count(models.Attendance.id)).filter(
        models.Attendance.date.like(f"{prefix}%"),
        models.Attendance.status == "late").scalar()
    absent = db.query(func.count(models.Attendance.id)).filter(
        models.Attendance.date.like(f"{prefix}%"),
        models.Attendance.status == "absent").scalar()
    today_count = db.query(func.count(models.Attendance.id)).filter(
        models.Attendance.date == today.isoformat()).scalar()

    # Đọc giờ trễ hiện tại
    late_hour   = get_config(db, "late_hour")
    late_minute = get_config(db, "late_minute")

    return {
        "total_employees": total_employees,
        "month": m,
        "year": y,
        "present": present,
        "late": late,
        "absent": absent,
        "today_count": today_count,
        "late_threshold": f"{int(late_hour):02d}:{int(late_minute):02d}",
    }


@router.get("/stats/monthly")
def monthly_timesheet(
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2000, le=2100),
    employee_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    _=Depends(require_staff),
):
    """
    Bảng công tháng của từng nhân viên: số ngày đúng giờ / trễ / vắng / về sớm / quên
    check-out, tổng phút trễ, tổng phút về sớm, tổng giờ làm, giờ tăng ca và TỔNG CÔNG.

    Truyền employee_id để lấy thêm chi tiết từng ngày (`days`).
    """
    today_dt = datetime.now(VN_TZ).date()
    m = month or today_dt.month
    y = year or today_dt.year
    prefix = f"{y}-{m:02d}"
    today = today_dt.isoformat()

    rules = load_rules(db)

    q = db.query(models.Attendance).filter(models.Attendance.date.like(f"{prefix}%"))
    if employee_id:
        q = q.filter(models.Attendance.employee_id == employee_id)
    records = q.order_by(models.Attendance.date, models.Attendance.check_in).all()

    emp_q = db.query(models.Employee)
    if employee_id:
        emp_q = emp_q.filter(models.Employee.id == employee_id)
    employees = {e.id: e for e in emp_q.all()}

    # Nhân viên đang hoạt động luôn có dòng (kể cả chưa có bản ghi); nhân viên đã nghỉ
    # chỉ hiện khi có bản ghi trong tháng.
    summaries = {eid: new_summary() for eid, e in employees.items() if e.is_active}
    days_by_emp = {}
    for rec in records:
        if rec.employee_id not in employees:
            continue
        s = summaries.setdefault(rec.employee_id, new_summary())
        calc = calc_day(rec.check_in, rec.check_out, rules, rec.note, is_today=(rec.date == today))
        accumulate(s, rec.status, calc)
        if employee_id:
            days_by_emp.setdefault(rec.employee_id, []).append({
                "date": rec.date,
                "status": rec.status,
                "check_in": to_vn(rec.check_in).strftime("%H:%M") if rec.check_in else None,
                "check_out": to_vn(rec.check_out).strftime("%H:%M") if rec.check_out else None,
                **calc,
            })

    rows = []
    for eid, s in summaries.items():
        e = employees[eid]
        row = {
            "employee_id": eid,
            "employee_code": e.employee_code,
            "full_name": e.full_name,
            "department": e.department,
            "is_active": e.is_active,
            **finalize_summary(s),
        }
        if employee_id:
            row["days"] = days_by_emp.get(eid, [])
        rows.append(row)
    rows.sort(key=lambda r: (r["full_name"] or "").lower())

    return {"month": m, "year": y, "rules": rules.as_dict(), "employees": rows}


@router.get("/me")
def my_attendance(
    month: Optional[int] = Query(None, ge=1, le=12),
    year: Optional[int] = Query(None, ge=2000, le=2100),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """
    Lịch sử chấm công CỦA CHÍNH MÌNH trong tháng (dành cho nhân viên đã đăng nhập).
    Nhân viên được xác định từ token, không nhận employee_id từ client nên không xem được người khác.
    """
    if not current_user.employee_id:
        raise HTTPException(status_code=403, detail="Tài khoản này chưa gắn với nhân viên nào")

    data = monthly_timesheet(month=month, year=year, employee_id=current_user.employee_id, db=db, _=None)

    if data["employees"]:
        row = data["employees"][0]
    else:
        # Nhân viên đã bị vô hiệu hóa và không có bản ghi trong tháng
        emp = db.query(models.Employee).filter(models.Employee.id == current_user.employee_id).first()
        if not emp:
            raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên")
        row = {
            "employee_id": emp.id, "employee_code": emp.employee_code, "full_name": emp.full_name,
            "department": emp.department, "is_active": emp.is_active,
            **finalize_summary(new_summary()), "days": [],
        }

    days = row.pop("days", [])
    emp_obj = db.query(models.Employee).filter(models.Employee.id == current_user.employee_id).first()
    return {
        "month": data["month"], "year": data["year"], "rules": data["rules"],
        "employee": row, "days": days,
        # Khuôn mặt bị nhận diện trùng nhân viên khác → nhân viên phải đăng ký lại
        "face_reregister_required": bool(emp_obj and emp_obj.face_reregister_required),
        "face_reregister_reason": emp_obj.face_reregister_reason if emp_obj else None,
        "has_face": bool(emp_obj and emp_obj.has_face),
    }


@router.get("/stats/daily")
def daily_stats(
    days: int = Query(30, le=90),
    db: Session = Depends(get_db),
    _=Depends(require_staff),
):
    rows = (
        db.query(models.Attendance.date, func.count(models.Attendance.id).label("count"))
        .group_by(models.Attendance.date)
        .order_by(models.Attendance.date.desc())
        .limit(days)
        .all()
    )
    return [{"date": r.date, "count": r.count} for r in reversed(rows)]


@router.delete("/{attendance_id}")
def delete_attendance(
    attendance_id: int,
    db: Session = Depends(get_db),
    _=Depends(require_admin),
):
    """Xóa bản ghi điểm danh (chỉ admin)."""
    record = db.query(models.Attendance).filter(
        models.Attendance.id == attendance_id
    ).first()
    if not record:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi")
    db.delete(record)
    db.commit()
    return {"message": f"Đã xóa bản ghi #{attendance_id}"}