import { useState, useEffect, useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { employeeApi } from "../api/axios";
import { fmtMin, fmtCredit } from "../utils/format";

const WEEKDAYS = ["CN", "T2", "T3", "T4", "T5", "T6", "T7"];
const STATUS = {
  present: { label: "Đúng giờ", bg: "rgba(0,255,136,0.15)", color: "#00ff88" },
  late:    { label: "Đi trễ",   bg: "rgba(255,214,0,0.15)", color: "#ffd600" },
  absent:  { label: "Vắng",     bg: "rgba(255,92,92,0.15)", color: "#ff5c5c" },
};

function fmtDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const wd = WEEKDAYS[new Date(y, m - 1, d).getDay()];
  return `${wd}, ${String(d).padStart(2, "0")}/${String(m).padStart(2, "0")}`;
}

export default function MyAttendance() {
  const navigate = useNavigate();
  const now = new Date();
  const [month, setMonth] = useState(now.getMonth() + 1);
  const [year, setYear]   = useState(now.getFullYear());
  const [data, setData]   = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState("");

  const isCurrentMonth = month === now.getMonth() + 1 && year === now.getFullYear();

  // Chỉ tài khoản nhân viên (đăng nhập ở /employee-login) mới vào được trang này
  useEffect(() => {
    const token = localStorage.getItem("employee_token");
    const userStr = localStorage.getItem("employee_user");
    if (!token || !userStr) { navigate("/employee-login"); return; }
    try {
      const user = JSON.parse(userStr);
      if (user.role !== "employee" || !user.employee_id) navigate("/employee-login");
    } catch { navigate("/employee-login"); }
  }, [navigate]);

  useEffect(() => {
    if (!localStorage.getItem("employee_token")) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    employeeApi.get(`/attendance/me?month=${month}&year=${year}`)
      .then(r => { if (!cancelled) setData(r.data); })
      .catch(err => {
        if (!cancelled && err.response?.status !== 401) {
          setError(err.response?.data?.detail || "Không tải được dữ liệu chấm công.");
        }
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [month, year]);

  const shiftMonth = (delta) => {
    let m = month + delta, y = year;
    if (m < 1)  { m = 12; y -= 1; }
    if (m > 12) { m = 1;  y += 1; }
    setMonth(m); setYear(y);
  };

  const logout = () => {
    localStorage.removeItem("employee_token");
    localStorage.removeItem("employee_user");
    navigate("/employee-login");
  };

  const emp  = data?.employee;
  const days = useMemo(() => [...(data?.days || [])].reverse(), [data]);   // mới nhất lên đầu

  const cards = emp ? [
    { label: "Tổng công",  value: fmtCredit(emp.total_credit), sub: `${emp.total_work_hours} giờ làm`, color: "#00e5ff" },
    { label: "Đi trễ",     value: emp.days_late,       sub: emp.total_late_minutes ? fmtMin(emp.total_late_minutes) : "không trễ", color: "#ffd600" },
    { label: "Về sớm",     value: emp.days_early_leave, sub: emp.total_early_minutes ? fmtMin(emp.total_early_minutes) : "không về sớm", color: "#ff9f5c" },
    { label: "Tăng ca",    value: `${emp.total_overtime_hours} h`, sub: `${emp.days_overtime} ngày`, color: "#00ff88" },
    { label: "Vắng",       value: emp.days_absent,     sub: "ngày", color: "#ff5c5c" },
  ] : [];

  return (
    <div style={S.page}>
      {/* Header */}
      <div style={S.header}>
        <div style={S.headerLeft}>
          <div style={S.avatar}>{emp?.full_name?.[0] || "👤"}</div>
          <div>
            <div style={S.headerTitle}>Chấm công của tôi</div>
            {emp && (
              <div style={S.headerSub}>
                {emp.full_name} • {emp.employee_code}{emp.department ? ` • ${emp.department}` : ""}
              </div>
            )}
          </div>
        </div>
        <div style={S.headerBtns}>
          <button onClick={() => navigate("/register-face-employee")} style={S.btnGhost}>🪪 Đăng ký khuôn mặt</button>
          <button onClick={() => navigate("/checkin")} style={S.btnGhost}>📷 Trang chấm công</button>
          <button onClick={logout} style={S.btnRed}>Đăng xuất</button>
        </div>
      </div>

      <div style={S.body}>
        {/* Khuôn mặt bị nhận diện trùng nhân viên khác → yêu cầu đăng ký lại */}
        {data?.face_reregister_required && (
          <div style={S.faceAlert}>
            <div style={{ flex: 1, minWidth: "220px" }}>
              <div style={{ fontWeight: 700, marginBottom: "4px" }}>
                {data.face_reregister_reason === "upgrade" ? "🔄 Nên đăng ký lại khuôn mặt" : "⚠ Cần đăng ký lại khuôn mặt"}
              </div>
              <div style={{ fontSize: "13px", lineHeight: 1.5, color: "rgba(255,255,255,0.7)" }}>
                {data.face_reregister_reason === "upgrade"
                  ? "Hệ thống đã nâng cấp bộ nhận diện chính xác hơn. Hãy đăng ký lại khuôn mặt (khoảng 1 phút). Trong lúc chưa đăng ký lại bạn vẫn chấm công được, nhưng độ chính xác thấp hơn."
                  : "Khuôn mặt của bạn bị hệ thống nhận diện trùng với nhân viên khác nên không thể xác định đúng người khi chấm công. Hãy đăng ký lại ở nơi đủ sáng, nhìn thẳng camera, bỏ khẩu trang / kính."}
              </div>
            </div>
            <button onClick={() => navigate("/register-face-employee")} style={S.btnAlert}>Đăng ký lại ngay</button>
          </div>
        )}

        {/* Chọn tháng */}
        <div style={S.monthBar}>
          <button style={S.navBtn} onClick={() => shiftMonth(-1)} aria-label="Tháng trước">‹</button>
          <div style={S.monthLabel}>Tháng {month}/{year}</div>
          <button style={{ ...S.navBtn, opacity: isCurrentMonth ? 0.3 : 1 }} disabled={isCurrentMonth}
                  onClick={() => shiftMonth(1)} aria-label="Tháng sau">›</button>
        </div>

        {error && <div style={S.error}>{error}</div>}

        {/* Tổng hợp tháng */}
        <div style={S.cards}>
          {loading && !emp && <div style={S.empty}>Đang tải...</div>}
          {cards.map(c => (
            <div key={c.label} style={{ ...S.card, borderColor: c.color + "33" }}>
              <div style={S.cardLabel}>{c.label}</div>
              <div style={{ ...S.cardValue, color: c.color }}>{c.value}</div>
              <div style={S.cardSub}>{c.sub}</div>
            </div>
          ))}
        </div>

        {data?.rules && (
          <p style={S.rules}>
            Ca {data.rules.work_start}–{data.rules.work_end}, nghỉ trưa {data.rules.lunch_start}–{data.rules.lunch_end}.
            {" "}1 công = {fmtMin(data.rules.standard_minutes)} làm việc. Đi trễ tính từ {data.rules.late_from}.
            {" "}Ở lại quá {data.rules.work_end} từ {data.rules.ot_min} phút được tính tăng ca (không cộng vào công).
          </p>
        )}

        {emp?.days_missing_checkout > 0 && (
          <div style={S.notice}>
            ⚠ Có {emp.days_missing_checkout} ngày quên check-out, mỗi ngày được tính {fmtCredit(data.rules.missing_checkout_credit)} công.
            Nếu số liệu chưa đúng, hãy báo quản lý để điều chỉnh.
          </div>
        )}

        {/* Lịch sử từng ngày */}
        <div style={S.tableWrap}>
          <table style={S.table}>
            <thead>
              <tr>
                {["Ngày", "Vào", "Ra", "Trạng thái", "Trễ", "Về sớm", "Tăng ca", "Giờ làm", "Công"].map((h, i) => (
                  <th key={h} style={{ ...S.th, textAlign: i >= 4 ? "right" : "left" }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {!loading && days.length === 0 && (
                <tr><td colSpan={9} style={S.empty}>Chưa có dữ liệu chấm công trong tháng {month}/{year}</td></tr>
              )}
              {days.map(d => {
                const st = STATUS[d.status] || STATUS.present;
                return (
                  <tr key={d.date} style={S.tr}>
                    <td style={S.td}>{fmtDate(d.date)}</td>
                    <td style={S.td}>{d.check_in || "—"}</td>
                    <td style={S.td}>
                      {d.in_progress ? <span style={{ color: "#00e5ff" }}>Đang làm</span>
                        : d.missing_checkout ? <span style={{ color: "#ffd600" }}>⚠ Quên check-out</span>
                        : d.check_out || "—"}
                    </td>
                    <td style={S.td}><span style={{ ...S.badge, background: st.bg, color: st.color }}>{st.label}</span></td>
                    <td style={{ ...S.td, ...S.num, color: d.late_minutes ? "#ffd600" : undefined }}>{d.late_minutes ? fmtMin(d.late_minutes) : "—"}</td>
                    <td style={{ ...S.td, ...S.num, color: d.early_minutes ? "#ff9f5c" : undefined }}>{d.early_minutes ? fmtMin(d.early_minutes) : "—"}</td>
                    <td style={{ ...S.td, ...S.num, color: d.overtime_minutes ? "#00ff88" : undefined }}>{d.overtime_minutes ? fmtMin(d.overtime_minutes) : "—"}</td>
                    <td style={{ ...S.td, ...S.num }}>{d.work_minutes == null || d.status === "absent" ? "—" : fmtMin(d.work_minutes)}</td>
                    <td style={{ ...S.td, ...S.num, color: "#00e5ff", fontWeight: 700 }}>{d.in_progress ? "—" : fmtCredit(d.work_credit)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;600;700&display=swap');
        * { box-sizing: border-box; }
        button:disabled { cursor: not-allowed; }
      `}</style>
    </div>
  );
}

const S = {
  page: { minHeight: "100vh", background: "linear-gradient(135deg, #0a0e1a 0%, #0d1628 50%, #0a1020 100%)", fontFamily: "'Space Grotesk', sans-serif", color: "#fff" },
  header: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "12px", flexWrap: "wrap", padding: "16px 24px", background: "#0a0e1a", borderBottom: "1px solid rgba(0,229,255,0.1)" },
  headerLeft: { display: "flex", alignItems: "center", gap: "12px" },
  avatar: { width: "40px", height: "40px", borderRadius: "50%", background: "#00e5ff", color: "#0a0e1a", display: "flex", alignItems: "center", justifyContent: "center", fontWeight: 700, fontSize: "16px", flexShrink: 0 },
  headerTitle: { fontWeight: 700, fontSize: "17px" },
  headerSub: { color: "rgba(255,255,255,0.45)", fontSize: "13px", marginTop: "2px" },
  headerBtns: { display: "flex", gap: "8px", flexWrap: "wrap" },
  btnGhost: { background: "rgba(0,229,255,0.1)", color: "#00e5ff", border: "1px solid rgba(0,229,255,0.3)", borderRadius: "8px", padding: "8px 14px", fontSize: "13px", fontWeight: 600, cursor: "pointer", fontFamily: "inherit" },
  btnRed: { background: "rgba(255,92,92,0.1)", color: "#ff5c5c", border: "1px solid rgba(255,92,92,0.3)", borderRadius: "8px", padding: "8px 14px", fontSize: "13px", fontWeight: 600, cursor: "pointer", fontFamily: "inherit" },
  body: { maxWidth: "1000px", margin: "0 auto", padding: "24px 16px 48px" },
  monthBar: { display: "flex", alignItems: "center", justifyContent: "center", gap: "20px", marginBottom: "20px" },
  navBtn: { width: "38px", height: "38px", borderRadius: "10px", background: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.12)", color: "#fff", fontSize: "20px", cursor: "pointer", fontFamily: "inherit", lineHeight: 1 },
  monthLabel: { fontSize: "20px", fontWeight: 700, minWidth: "150px", textAlign: "center" },
  faceAlert: { display: "flex", alignItems: "center", gap: "14px", flexWrap: "wrap", background: "rgba(255,92,92,0.08)", border: "1px solid rgba(255,92,92,0.35)", borderRadius: "12px", padding: "14px 16px", marginBottom: "20px", color: "#ff8a8a" },
  btnAlert: { background: "#ff5c5c", color: "#0a0e1a", border: "none", borderRadius: "8px", padding: "10px 18px", fontSize: "14px", fontWeight: 700, cursor: "pointer", fontFamily: "inherit" },
  error: { background: "rgba(255,92,92,0.1)", border: "1px solid rgba(255,92,92,0.3)", borderRadius: "10px", padding: "10px 14px", color: "#ff5c5c", fontSize: "14px", marginBottom: "16px" },
  cards: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: "12px", marginBottom: "16px" },
  card: { background: "rgba(255,255,255,0.04)", border: "1px solid", borderRadius: "14px", padding: "16px" },
  cardLabel: { color: "rgba(255,255,255,0.5)", fontSize: "13px" },
  cardValue: { fontSize: "28px", fontWeight: 700, margin: "6px 0 2px", fontVariantNumeric: "tabular-nums" },
  cardSub: { color: "rgba(255,255,255,0.4)", fontSize: "12px" },
  rules: { color: "rgba(255,255,255,0.4)", fontSize: "12px", lineHeight: 1.6, margin: "0 0 16px" },
  notice: { background: "rgba(255,214,0,0.07)", border: "1px solid rgba(255,214,0,0.25)", borderRadius: "10px", padding: "10px 14px", color: "#ffd600", fontSize: "13px", marginBottom: "16px" },
  tableWrap: { background: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.07)", borderRadius: "14px", overflowX: "auto" },
  table: { width: "100%", borderCollapse: "collapse", minWidth: "640px" },
  th: { color: "rgba(255,255,255,0.4)", fontSize: "12px", padding: "12px 14px", fontWeight: 600, borderBottom: "1px solid rgba(255,255,255,0.07)", whiteSpace: "nowrap" },
  tr: { borderBottom: "1px solid rgba(255,255,255,0.04)" },
  td: { color: "rgba(255,255,255,0.85)", fontSize: "14px", padding: "11px 14px", whiteSpace: "nowrap" },
  num: { textAlign: "right", fontVariantNumeric: "tabular-nums" },
  badge: { padding: "3px 10px", borderRadius: "20px", fontSize: "12px", fontWeight: 600 },
  empty: { color: "rgba(255,255,255,0.35)", textAlign: "center", padding: "28px", fontSize: "14px", gridColumn: "1 / -1" },
};
