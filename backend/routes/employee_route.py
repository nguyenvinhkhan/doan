from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import or_
from typing import List, Optional
from database import get_db
from schemas import EmployeeCreate, EmployeeUpdate, EmployeeOut
from auth import get_current_user, require_admin, hash_password
from ai.detector import (get_face_encoding, get_face_encodings_multi, cache_update, cache_delete,
                         find_similar_employees, deep_available, register_encodings_deep, MIN_REG_PHOTOS)
from routes.config_route import get_config
import face_conflict
import models
import json

router = APIRouter()


@router.get("/meta/departments")
def get_departments(db: Session = Depends(get_db), _=Depends(get_current_user)):
    rows = db.query(models.Employee.department).distinct().all()
    return [r[0] for r in rows if r[0]]


@router.get("/me/profile")
def get_my_profile(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Nhân viên xem thông tin của chính mình."""
    if current_user.role != "employee":
        raise HTTPException(status_code=403, detail="Chỉ dành cho nhân viên")
    if not current_user.employee_id:
        raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ nhân viên")
    emp = db.query(models.Employee).filter(
        models.Employee.id == current_user.employee_id
    ).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên")
    return {
        "id": emp.id,
        "employee_code": emp.employee_code,
        "full_name": emp.full_name,
        "department": emp.department,
        "position": emp.position,
        "has_face": emp.has_face,
        "face_reregister_required": bool(emp.face_reregister_required),
        "face_reregister_reason": emp.face_reregister_reason,
    }


@router.get("/", response_model=List[EmployeeOut])
def list_employees(
    search: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    is_active: Optional[bool] = Query(None),
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    _=Depends(get_current_user),
):
    q = db.query(models.Employee)
    if search:
        q = q.filter(or_(
            models.Employee.full_name.ilike(f"%{search}%"),
            models.Employee.employee_code.ilike(f"%{search}%"),
            models.Employee.email.ilike(f"%{search}%"),
        ))
    if department:
        q = q.filter(models.Employee.department == department)
    if is_active is not None:
        q = q.filter(models.Employee.is_active == is_active)
    return q.offset(skip).limit(limit).all()


@router.post("/", response_model=EmployeeOut, status_code=201)
def create_employee(
    payload: EmployeeCreate,
    db: Session = Depends(get_db),
    _=Depends(require_admin),
):
    if db.query(models.Employee).filter(
        models.Employee.employee_code == payload.employee_code
    ).first():
        raise HTTPException(status_code=400, detail="Mã nhân viên đã tồn tại")

    emp_data = payload.model_dump()
    employee = models.Employee(**emp_data)
    db.add(employee)
    db.flush()  # để lấy employee.id

    # Tự động tạo tài khoản cho nhân viên
    # username = mã nhân viên (viết thường), password mặc định = mã nhân viên
    username = payload.employee_code.lower()
    emp_email = payload.email or f"{username}@faceattend.local"

    # Kiểm tra username chưa tồn tại
    existing_user = db.query(models.User).filter(models.User.username == username).first()
    if not existing_user:
        emp_user = models.User(
            username=username,
            email=emp_email,
            password=hash_password("123456"),  # mật khẩu mặc định
            role="employee",
            is_active=True,
            employee_id=employee.id,
        )
        db.add(emp_user)

    db.commit()
    db.refresh(employee)
    return employee


@router.get("/{employee_id}", response_model=EmployeeOut)
def get_employee(
    employee_id: int,
    db: Session = Depends(get_db),
    _=Depends(get_current_user),
):
    emp = db.query(models.Employee).filter(models.Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên")
    return emp


@router.put("/{employee_id}", response_model=EmployeeOut)
def update_employee(
    employee_id: int,
    payload: EmployeeUpdate,
    db: Session = Depends(get_db),
    _=Depends(require_admin),
):
    emp = db.query(models.Employee).filter(models.Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(emp, field, value)
    db.commit()
    db.refresh(emp)
    return emp


@router.delete("/{employee_id}", status_code=204)
def delete_employee(
    employee_id: int,
    db: Session = Depends(get_db),
    _=Depends(require_admin),
):
    emp = db.query(models.Employee).filter(models.Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên")
    # Nhân viên bị xóa → các xung đột trùng khuôn mặt có họ không còn ý nghĩa
    face_conflict.close_for_employee(db, employee_id, f"Nhân viên {emp.employee_code} đã bị xóa")
    cache_delete(employee_id)
    # Xóa theo đúng thứ tự để tránh foreign key violation:
    # 1. Attendance (tham chiếu employee)
    db.query(models.Attendance).filter(
        models.Attendance.employee_id == employee_id
    ).delete(synchronize_session=False)
    # 2. User có employee_id trỏ vào nhân viên này
    db.query(models.User).filter(
        models.User.employee_id == employee_id
    ).delete(synchronize_session=False)
    # 3. Sau đó mới xóa employee
    db.delete(emp)
    db.commit()


@router.post("/{employee_id}/register-face")
def register_face(
    employee_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Đăng ký khuôn mặt.
    - Admin: đăng ký cho bất kỳ nhân viên nào (qua trang /register-face)
    - Employee: chỉ đăng ký khuôn mặt của chính mình (qua trang /register-face-employee)
    """
    if current_user.role == "employee" and current_user.employee_id != employee_id:
        raise HTTPException(status_code=403, detail="Bạn chỉ có thể đăng ký khuôn mặt của chính mình")
    if current_user.role == "viewer":
        raise HTTPException(status_code=403, detail="Viewer không có quyền đăng ký khuôn mặt")
    emp = db.query(models.Employee).filter(models.Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên")

    # Hỗ trợ cả 1 ảnh (image_base64) lẫn nhiều ảnh (images_base64)
    images = payload.get("images_base64") or []
    single = payload.get("image_base64")
    if single and single not in images:
        images.insert(0, single)

    if not images:
        raise HTTPException(status_code=400, detail="Thiếu ảnh khuôn mặt")

    # Debug log
    print(f"[DEBUG] Nhận {len(images)} ảnh")
    for i, img in enumerate(images):
        prefix = img[:30] if img else "EMPTY"
        print(f"[DEBUG] Ảnh {i+1}: len={len(img)}, prefix={prefix}")

    use_deep = deep_available()
    rejected = []
    if use_deep:
        # Mô hình học sâu: kiểm tra chất lượng từng ảnh, cần tối thiểu MIN_REG_PHOTOS ảnh đạt
        reg = register_encodings_deep(images)
        encodings, rejected = reg["encodings"], reg["rejected"]
        print(f"[DEBUG] Ảnh đạt: {len(encodings)} / {len(images)} | loại: {[(r['index'], r['code']) for r in rejected]}")
        if len(encodings) < MIN_REG_PHOTOS:
            only_no_face = not encodings and rejected and all(r["code"] == "NO_FACE" for r in rejected)
            by_reason = {}
            for r in rejected:
                by_reason.setdefault(r["msg"], []).append(str(r["index"]))
            reasons = "; ".join(f"ảnh {', '.join(ix)}: {msg}" for msg, ix in by_reason.items())
            raise HTTPException(status_code=422, detail={
                "code": "NO_FACE_DETECTED" if only_no_face else "NOT_ENOUGH_GOOD_PHOTOS",
                "msg": (f"Không phát hiện khuôn mặt trong {len(images)} ảnh. Đảm bảo: khuôn mặt rõ, đủ sáng, không đeo khẩu trang, nhìn thẳng vào camera."
                        if only_no_face else
                        f"Chỉ {len(encodings)}/{len(images)} ảnh đạt chất lượng, cần ít nhất {MIN_REG_PHOTOS}. "
                        f"{reasons.capitalize()}."),
                "rejected": rejected,
            })
    else:
        encodings = get_face_encodings_multi(images)
        found = len(encodings) if encodings else 0
        print(f"[DEBUG] Encodings tìm được: {found} / {len(images)} ảnh")
        if not encodings:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "NO_FACE_DETECTED",
                    "msg": f"Không phát hiện khuôn mặt trong {len(images)} ảnh. Đảm bảo: khuôn mặt rõ, đủ sáng, không đeo khẩu trang, nhìn thẳng vào camera.",
                }
            )

    # ── Kiểm tra trùng: khuôn mặt mới không được quá giống nhân viên khác ──────
    # (nếu không, khi chấm công sẽ bị nhận diện trùng và không xác định được danh tính)
    threshold = float(get_config(db, "face_match_threshold" if use_deep else "face_threshold"))
    others = db.query(models.Employee).filter(
        models.Employee.is_active == True,
        models.Employee.face_encoding.isnot(None),
        models.Employee.id != emp.id,
    ).all()
    similar = find_similar_employees(encodings, others, emp.id, threshold)
    if similar:
        is_admin = current_user.role == "admin"
        if is_admin:
            names = ", ".join(f"{e.employee_code} - {e.full_name} ({s*100:.0f}%)" for e, s in similar)
            msg = (f"Khuôn mặt này quá giống nhân viên khác: {names}. "
                   "Không thể đăng ký vì sẽ bị nhận diện trùng khi chấm công.")
        else:
            msg = ("Khuôn mặt vừa chụp quá giống một nhân viên khác trong hệ thống nên không thể xác định danh tính. "
                   "Hãy chụp lại (nhìn thẳng, đủ sáng, bỏ khẩu trang/kính) hoặc liên hệ quản trị viên.")
        detail = {"code": "FACE_DUPLICATE", "msg": msg}
        if is_admin:   # tên người trùng chỉ hiển thị cho admin
            detail["similar"] = [{"id": e.id, "employee_code": e.employee_code, "full_name": e.full_name,
                                  "confidence": s} for e, s in similar]
        raise HTTPException(status_code=409, detail=detail)

    # Lưu list of encodings (định dạng mới, tương thích ngược)
    was_required = bool(emp.face_reregister_required)
    emp.face_encoding = json.dumps(encodings)
    cache_update(emp.id, emp.face_encoding)
    db.add(emp)
    db.commit()
    db.refresh(emp)
    # Gỡ yêu cầu đăng ký lại, tự đóng các xung đột không còn ai bị yêu cầu
    closed = face_conflict.on_face_registered(db, emp.id)
    print(f"[OK] Đã lưu {len(encodings)} encoding cho {emp.full_name}")
    return {
        "message": "Đăng ký khuôn mặt thành công",
        "employee_id": employee_id,
        "encodings_count": len(encodings),
        "total_images": len(images),
        "reregistered": was_required,
        "conflicts_closed": len(closed),
        "engine": "deep" if use_deep else "legacy",
        "rejected": rejected,
    }


@router.delete("/{employee_id}/face")
def delete_face(
    employee_id: int,
    db: Session = Depends(get_db),
    _=Depends(require_admin),
):
    """
    Xóa khuôn mặt đã đăng ký của 1 nhân viên (admin).
    Dùng khi 2 nhân viên bị trùng khuôn mặt do 1 người đăng ký sai: xóa mặt người đăng ký sai
    để người còn lại không bị chặn khi đăng ký lại. Nhân viên bị xóa mặt phải đăng ký lại.
    """
    emp = db.query(models.Employee).filter(models.Employee.id == employee_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên")
    emp.face_encoding = None
    db.commit()
    cache_delete(employee_id)
    closed = face_conflict.close_for_employee(
        db, employee_id, f"Đã xóa khuôn mặt của {emp.employee_code}", keep_flag=True)
    return {"message": "Đã xóa khuôn mặt", "conflicts_closed": len(closed)}