"""
Quy tắc tính giờ trễ / về sớm / giờ làm / công.

Dùng chung cho: check-in, check-out (public_route), danh sách + báo cáo tháng
(attendance_route) và xuất Excel (export_route). Các hàm tính toán là hàm thuần,
không đụng DB nên dễ test.

Quy ước (tất cả tính theo giờ Việt Nam, làm tròn xuống phút):
  - Đi trễ      : check-in từ mốc "late_hour:late_minute" trở đi.
                  Số phút trễ = check-in - work_start. Trong khoảng châm chước
                  (work_start → mốc trễ) thì không tính trễ.
  - Về sớm      : check-out trước work_end. Số phút về sớm = work_end - check-out.
                  Về sớm <= early_leave_grace phút thì được bỏ qua.
  - Giờ làm     : từ max(check-in, work_start) đến min(check-out, work_end),
                  trừ giờ nghỉ trưa. Làm sau work_end (tăng ca) không tính vào công.
  - Công / ngày : min(1, giờ làm / giờ chuẩn). Giờ chuẩn = work_end - work_start - nghỉ trưa.
  - Tăng ca     : thời gian ở lại sau work_end. Chỉ tính khi vượt ot_min phút
                  (ví dụ 30 phút) và tối đa ot_max phút mỗi ngày; khi đủ điều kiện
                  tính từ work_end. Tăng ca KHÔNG cộng vào công, được tách riêng.
  - Quên check-out (hệ thống tự checkout lúc 00:05): không biết giờ về thật nên
    lấy công cố định = missing_checkout_credit và gắn cờ để admin rà soát.
"""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Optional

VN_TZ = timezone(timedelta(hours=7))
AUTO_CHECKOUT_MARK = "Auto checkout"   # main.auto_end_of_day ghi vào note


def to_vn(dt: Optional[datetime]) -> Optional[datetime]:
    """Chuyển datetime (UTC hoặc naive-UTC) sang giờ Việt Nam."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(VN_TZ)


def _minute_of_day(dt: datetime) -> int:
    dt = to_vn(dt)
    return dt.hour * 60 + dt.minute


def _parse_hhmm(value, default: int) -> int:
    try:
        h, m = str(value).strip().split(":")[:2]
        h, m = int(h), int(m)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        pass
    return default


def _parse_int(value, default: int) -> int:
    try:
        return int(float(value))
    except Exception:
        return default


def _parse_float(value, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return default


def fmt_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def fmt_duration(minutes: Optional[int]) -> str:
    """90 -> '1 giờ 30 phút', 45 -> '45 phút'."""
    if not minutes:
        return "0 phút"
    h, m = divmod(int(minutes), 60)
    if h and m:
        return f"{h} giờ {m:02d} phút"
    if h:
        return f"{h} giờ"
    return f"{m} phút"


@dataclass
class WorkRules:
    work_start: int = 7 * 60 + 30       # 07:30
    work_end: int = 17 * 60 + 30        # 17:30
    late_from: int = 7 * 60 + 35        # từ 07:35 trở đi là đi trễ
    lunch_start: int = 12 * 60          # 12:00
    lunch_end: int = 13 * 60            # 13:00
    early_grace: int = 0                # phút về sớm được bỏ qua
    missing_checkout_credit: float = 0.5
    ot_min: int = 30                    # ở lại sau work_end ít nhất bấy nhiêu phút mới tính tăng ca
    ot_max: int = 240                   # tối đa phút tăng ca mỗi ngày

    def lunch_overlap(self, a: int, b: int) -> int:
        """Số phút nghỉ trưa nằm trong khoảng [a, b]."""
        return max(0, min(b, self.lunch_end) - max(a, self.lunch_start))

    @property
    def standard_minutes(self) -> int:
        """Số phút làm việc chuẩn của 1 ngày (= 1 công)."""
        total = self.work_end - self.work_start
        return max(1, total - self.lunch_overlap(self.work_start, self.work_end))

    def as_dict(self) -> dict:
        return {
            "work_start": fmt_hhmm(self.work_start),
            "work_end": fmt_hhmm(self.work_end),
            "late_from": fmt_hhmm(self.late_from),
            "lunch_start": fmt_hhmm(self.lunch_start),
            "lunch_end": fmt_hhmm(self.lunch_end),
            "early_grace": self.early_grace,
            "missing_checkout_credit": self.missing_checkout_credit,
            "ot_min": self.ot_min,
            "ot_max": self.ot_max,
            "standard_minutes": self.standard_minutes,
        }


def load_rules(db) -> WorkRules:
    """Đọc cấu hình từ bảng system_configs (rơi về mặc định nếu thiếu / sai định dạng)."""
    from routes.config_route import get_config   # import muộn để tránh vòng lặp import
    d = WorkRules()
    late_h = _parse_int(get_config(db, "late_hour"), d.late_from // 60)
    late_m = _parse_int(get_config(db, "late_minute"), d.late_from % 60)
    return WorkRules(
        work_start=_parse_hhmm(get_config(db, "work_start"), d.work_start),
        work_end=_parse_hhmm(get_config(db, "work_end"), d.work_end),
        late_from=late_h * 60 + late_m,
        lunch_start=_parse_hhmm(get_config(db, "lunch_start"), d.lunch_start),
        lunch_end=_parse_hhmm(get_config(db, "lunch_end"), d.lunch_end),
        early_grace=max(0, _parse_int(get_config(db, "early_leave_grace"), d.early_grace)),
        missing_checkout_credit=min(1.0, max(0.0, _parse_float(
            get_config(db, "missing_checkout_credit"), d.missing_checkout_credit))),
        ot_min=max(0, _parse_int(get_config(db, "ot_min_minutes"), d.ot_min)),
        ot_max=max(0, _parse_int(get_config(db, "ot_max_minutes"), d.ot_max)),
    )


def is_late(check_in: datetime, rules: WorkRules) -> bool:
    """Giữ đúng logic cũ: từ mốc late_hour:late_minute trở đi là trễ."""
    return _minute_of_day(check_in) >= rules.late_from


def calc_day(
    check_in: Optional[datetime],
    check_out: Optional[datetime],
    rules: WorkRules,
    note: Optional[str] = None,
    is_today: bool = False,
) -> dict:
    """
    Tính số liệu của 1 ngày công.

    Trả về:
      late_minutes     số phút đi trễ (0 nếu đúng giờ / trong khoảng châm chước)
      early_minutes    số phút về sớm (0 nếu chưa checkout / về đúng giờ)
      work_minutes     số phút làm việc tính công (None nếu chưa xác định được)
      work_credit      công trong ngày, 0..1 (None nếu đang làm)
      overtime_minutes số phút tăng ca (sau work_end, đã áp dụng ngưỡng tối thiểu / tối đa)
      in_progress      đã check-in, chưa check-out và vẫn là hôm nay
      missing_checkout quên check-out (hệ thống tự checkout / ngày cũ không có checkout)
    """
    out = {
        "late_minutes": 0,
        "early_minutes": 0,
        "work_minutes": 0,
        "work_credit": 0.0,
        "overtime_minutes": 0,
        "in_progress": False,
        "missing_checkout": False,
    }

    # Vắng mặt: không có check-in → 0 công
    if check_in is None:
        return out

    # ── Đi trễ ────────────────────────────────────────────────────────────────
    ci = _minute_of_day(check_in)
    late = ci >= rules.late_from
    if late:
        out["late_minutes"] = max(0, ci - rules.work_start)
    # Trễ  : giờ làm tính từ lúc check-in thật.
    # Không trễ: tính từ work_start (đến sớm không cộng thêm, trong khoảng châm chước không bị trừ).
    start = max(ci, rules.work_start) if late else rules.work_start

    # ── Chưa check-out ────────────────────────────────────────────────────────
    auto_checkout = AUTO_CHECKOUT_MARK in (note or "")
    if check_out is None and is_today:
        out.update(in_progress=True, work_minutes=None, work_credit=None)
        return out
    if check_out is None or auto_checkout:
        # Quên check-out → không biết giờ về thật
        out.update(missing_checkout=True, work_minutes=None,
                   work_credit=rules.missing_checkout_credit)
        return out

    # ── Về sớm ────────────────────────────────────────────────────────────────
    if to_vn(check_out).date() > to_vn(check_in).date():
        co = 24 * 60                      # checkout qua ngày hôm sau → coi như đã ở lại hết ca
    else:
        co = _minute_of_day(check_out)

    early = rules.work_end - co
    end = min(co, rules.work_end)         # làm quá giờ không tính thêm công

    # Tăng ca: ở lại sau giờ tan ca đủ ngưỡng tối thiểu → tính từ work_end, có trần mỗi ngày
    overtime = co - rules.work_end
    if overtime > 0 and overtime >= rules.ot_min:
        out["overtime_minutes"] = min(overtime, rules.ot_max)
    if early > rules.early_grace:
        out["early_minutes"] = early
    elif early > 0:
        end = rules.work_end              # về sớm trong mức cho phép → không bị trừ

    # ── Giờ làm + công ────────────────────────────────────────────────────────
    if end <= start:
        work = 0
    else:
        work = end - start - rules.lunch_overlap(start, end)
    out["work_minutes"] = max(0, work)
    out["work_credit"] = min(1.0, round(out["work_minutes"] / rules.standard_minutes, 2))
    return out


# ── Tổng hợp theo tháng ──────────────────────────────────────────────────────
def new_summary() -> dict:
    return {
        "days_on_time": 0,
        "days_late": 0,
        "days_absent": 0,
        "days_early_leave": 0,
        "days_missing_checkout": 0,
        "days_overtime": 0,
        "total_late_minutes": 0,
        "total_early_minutes": 0,
        "total_overtime_minutes": 0,
        "total_work_minutes": 0,
        "total_credit": 0.0,
    }


def accumulate(summary: dict, status: str, calc: dict) -> None:
    if status == "absent":
        summary["days_absent"] += 1
    elif status == "late":
        summary["days_late"] += 1
    else:
        summary["days_on_time"] += 1

    if calc["early_minutes"] > 0:
        summary["days_early_leave"] += 1
    if calc["missing_checkout"]:
        summary["days_missing_checkout"] += 1

    if calc["overtime_minutes"] > 0:
        summary["days_overtime"] += 1
    summary["total_overtime_minutes"] += calc["overtime_minutes"]

    summary["total_late_minutes"] += calc["late_minutes"]
    summary["total_early_minutes"] += calc["early_minutes"]
    summary["total_work_minutes"] += calc["work_minutes"] or 0
    summary["total_credit"] += calc["work_credit"] or 0.0


def finalize_summary(summary: dict) -> dict:
    summary["total_credit"] = round(summary["total_credit"], 2)
    summary["total_work_hours"] = round(summary["total_work_minutes"] / 60, 2)
    summary["total_overtime_hours"] = round(summary["total_overtime_minutes"] / 60, 2)
    return summary
