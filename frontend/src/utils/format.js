// Định dạng số phút → "2 giờ 30 phút" / "45 phút" / "—"
export function fmtMin(minutes) {
  if (minutes === null || minutes === undefined) return "—";
  const m = Math.round(minutes);
  if (m <= 0) return "0 phút";
  const h = Math.floor(m / 60);
  const r = m % 60;
  if (h && r) return `${h} giờ ${String(r).padStart(2, "0")} phút`;
  if (h) return `${h} giờ`;
  return `${r} phút`;
}

// Công trong ngày / tháng: 0.67 → "0.67"
export function fmtCredit(v) {
  if (v === null || v === undefined) return "—";
  return Number(v).toFixed(2);
}
