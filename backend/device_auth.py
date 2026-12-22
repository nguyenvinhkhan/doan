"""
Giới hạn thiết bị được phép nhận diện khuôn mặt.

Khi cấu hình `device_restriction` = true, chỉ những thiết bị đã được quản trị viên cấp phép mới gọi
được /public/face-checkin. Quy trình:

1. Admin tạo thiết bị ở  Quản Trị → Thiết bị  →  nhận MÃ GHÉP NỐI (8 ký tự, hết hạn sau 10 phút).
2. Trên thiết bị (mở trang điểm danh), nhập mã  →  POST /public/devices/pair  →  nhận TOKEN ngẫu nhiên,
   trình duyệt lưu vào localStorage. DB chỉ lưu sha256 của token (lộ DB cũng không dùng lại được).
3. Mỗi lần quét, trình duyệt gửi header  X-Device-Token. Thiết bị bị tắt / xóa / ghép nối lại
   sang trình duyệt khác thì token cũ mất hiệu lực ngay.

Token nằm trong trình duyệt nên khác với lọc IP: không phụ thuộc mạng, và không bị sai khi backend
chạy sau proxy (Render, Nginx...) vốn làm mọi request có cùng một IP.
"""
import hashlib
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

import models
from routes.config_route import get_config

PAIRING_TTL     = timedelta(minutes=10)
_CODE_ALPHABET  = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # bỏ I, O, 0, 1 cho dễ đọc
ONLINE_WINDOW   = timedelta(minutes=5)
TOUCH_INTERVAL  = 60                                      # giây: tối thiểu giữa 2 lần ghi last_seen

# Chống dò mã ghép nối: tối đa 5 lần sai / 60 giây / IP
_pair_fail: dict = {}
_pair_lock = threading.Lock()
PAIR_MAX_FAIL, PAIR_WINDOW = 5, 60


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def restriction_enabled(db) -> bool:
    return str(get_config(db, "device_restriction") or "").strip().lower() == "true"


def token_from_request(request: Request) -> str:
    return (request.headers.get("X-Device-Token") or "").strip()


def find_device(db, token: str):
    """Thiết bị đang bật ứng với token, hoặc None."""
    if not token:
        return None
    return db.query(models.Device).filter(
        models.Device.token_hash == hash_token(token),
        models.Device.is_active == True,       # noqa: E712
    ).first()


def touch(db, device, ip: str) -> None:
    """Ghi lần hoạt động gần nhất (không ghi quá dày để không tốn DB mỗi lần quét)."""
    if device.last_seen is None or (now_utc() - device.last_seen).total_seconds() >= TOUCH_INTERVAL:
        device.last_seen = now_utc()
        device.last_ip = ip
        db.commit()


def require_allowed_device(request: Request, db, client_ip: str):
    """Gọi trước khi nhận diện. Không bật giới hạn → cho qua. Bật mà thiết bị chưa cấp phép → 403."""
    if not restriction_enabled(db):
        return None
    device = find_device(db, token_from_request(request))
    if device is None:
        raise HTTPException(status_code=403, detail={
            "code": "DEVICE_NOT_ALLOWED",
            "msg":  "Thiết bị này chưa được cấp phép nhận diện khuôn mặt. "
                    "Hãy ghép nối thiết bị bằng mã do quản trị viên cung cấp.",
        })
    touch(db, device, client_ip)
    return device


# ── Mã ghép nối ───────────────────────────────────────────────────────────────
def issue_pairing_code(db, device) -> str:
    """Cấp mã ghép nối mới (mã cũ mất hiệu lực). Không trùng với mã đang chờ của thiết bị khác."""
    while True:
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
        taken = db.query(models.Device).filter(models.Device.pairing_code == code).first()
        if not taken:
            break
    device.pairing_code = code
    device.pairing_expires = now_utc() + PAIRING_TTL
    db.commit()
    return code


def _normalize_code(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch.isalnum())


def _pair_rate_check(ip: str) -> None:
    now = time.time()
    with _pair_lock:
        recent = [t for t in _pair_fail.get(ip, []) if now - t < PAIR_WINDOW]
        _pair_fail[ip] = recent
        if len(recent) >= PAIR_MAX_FAIL:
            raise HTTPException(status_code=429, detail={
                "code": "TOO_MANY_ATTEMPTS",
                "msg":  "Nhập sai mã quá nhiều lần. Vui lòng thử lại sau 1 phút.",
            })


def _pair_record_fail(ip: str) -> None:
    with _pair_lock:
        _pair_fail.setdefault(ip, []).append(time.time())


def pair_device(db, raw_code: str, ip: str):
    """Đổi mã ghép nối lấy token. Trả về (device, token)."""
    _pair_rate_check(ip)
    code = _normalize_code(raw_code)
    device = None
    if code:
        device = db.query(models.Device).filter(
            models.Device.pairing_code == code,
            models.Device.is_active == True,                    # noqa: E712
        ).first()
    if device is None or device.pairing_expires is None or device.pairing_expires < now_utc():
        _pair_record_fail(ip)
        raise HTTPException(status_code=400, detail={
            "code": "INVALID_PAIRING_CODE",
            "msg":  "Mã ghép nối không đúng hoặc đã hết hạn. Hãy nhờ quản trị viên cấp mã mới.",
        })

    token = secrets.token_urlsafe(32)
    device.token_hash = hash_token(token)       # token cũ (nếu ghép nối lại) mất hiệu lực
    device.pairing_code = None
    device.pairing_expires = None
    device.paired_at = now_utc()
    device.last_seen = now_utc()
    device.last_ip = ip
    db.commit()
    return device, token
