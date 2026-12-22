from sqlalchemy import Column, Integer, String, Boolean, DateTime, Float, ForeignKey, Text, text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base


class User(Base):
    __tablename__ = "users"

    id          = Column(Integer, primary_key=True, index=True)
    username    = Column(String(50), unique=True, nullable=False, index=True)
    email       = Column(String(100), unique=True, nullable=False)
    password    = Column(String(255), nullable=False)
    role        = Column(String(20), default="admin")   # admin | viewer | employee
    is_active   = Column(Boolean, default=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=True)
    created_at  = Column(DateTime(timezone=True), server_default=func.now())

    employee = relationship("Employee", foreign_keys=[employee_id])


class Employee(Base):
    __tablename__ = "employees"

    id            = Column(Integer, primary_key=True, index=True)
    employee_code = Column(String(20), unique=True, nullable=False, index=True)
    full_name     = Column(String(100), nullable=False)
    email         = Column(String(100), unique=True)
    department    = Column(String(100))
    position      = Column(String(100))
    phone         = Column(String(20))
    avatar_url    = Column(Text)
    face_encoding = Column(Text)
    is_active     = Column(Boolean, default=True)
    # True khi khuôn mặt bị nhận diện trùng với nhân viên khác → phải đăng ký lại
    face_reregister_required = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    # Lý do yêu cầu: "duplicate" (trùng khuôn mặt) | "upgrade" (nâng cấp bộ nhận diện mới)
    face_reregister_reason   = Column(String(20))
    created_at    = Column(DateTime(timezone=True), server_default=func.now())
    updated_at    = Column(DateTime(timezone=True), onupdate=func.now())

    attendances = relationship("Attendance", back_populates="employee", cascade="all, delete-orphan")

    @property
    def has_face(self) -> bool:
        return self.face_encoding is not None


class Attendance(Base):
    __tablename__ = "attendances"

    id          = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id"), nullable=False)
    check_in    = Column(DateTime(timezone=True))
    check_out   = Column(DateTime(timezone=True))
    date        = Column(String(10), nullable=False, index=True)
    status      = Column(String(20), default="present")
    confidence  = Column(Float)
    note        = Column(Text)
    created_at  = Column(DateTime(timezone=True), server_default=func.now())

    employee = relationship("Employee", back_populates="attendances")


class SystemConfig(Base):
    __tablename__ = "system_configs"

    id         = Column(Integer, primary_key=True, index=True)
    key        = Column(String(100), unique=True, nullable=False, index=True)
    value      = Column(String(255), nullable=False)
    label      = Column(String(200))
    updated_at = Column(DateTime(timezone=True), onupdate=func.now(), server_default=func.now())


class Device(Base):
    """
    Thiết bị (máy tính bảng / máy tính kiosk) được phép nhận diện khuôn mặt.
    Thiết bị ghép nối bằng mã dùng 1 lần, nhận về 1 token lưu ở trình duyệt; DB chỉ lưu hash của token.
    """
    __tablename__ = "devices"

    id              = Column(Integer, primary_key=True, index=True)
    name            = Column(String(100), nullable=False)
    token_hash      = Column(String(64), unique=True, index=True)      # sha256 của token; NULL = chưa ghép nối
    pairing_code    = Column(String(16), index=True)                   # mã ghép nối dùng 1 lần
    pairing_expires = Column(DateTime(timezone=True))
    is_active       = Column(Boolean, nullable=False, default=True)
    paired_at       = Column(DateTime(timezone=True))
    last_seen       = Column(DateTime(timezone=True))
    last_ip         = Column(String(64))
    created_at      = Column(DateTime(timezone=True), server_default=func.now())


class FaceConflict(Base):
    """
    Một nhóm (từ 2 nhân viên trở lên) bị nhận diện trùng khuôn mặt:
    khi quét, điểm khớp của các nhân viên này đều đạt ngưỡng và chênh nhau rất ít.
    """
    __tablename__ = "face_conflicts"

    id              = Column(Integer, primary_key=True, index=True)
    key             = Column(String(120), unique=True, nullable=False, index=True)   # "3-7" (id đã sắp xếp)
    employee_ids    = Column(Text, nullable=False)                                    # "3,7"
    best_confidence = Column(Float)                                                   # điểm khớp cao nhất từng ghi nhận
    hit_count       = Column(Integer, default=1)                                      # số lần quét bị trùng
    status          = Column(String(20), default="open", index=True)                  # open | resolved | dismissed
    source          = Column(String(20), default="checkin")                           # checkin | admin
    first_seen      = Column(DateTime(timezone=True), server_default=func.now())
    last_seen       = Column(DateTime(timezone=True), server_default=func.now())
    resolved_at     = Column(DateTime(timezone=True))
    resolved_note   = Column(Text)