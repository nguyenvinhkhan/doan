# FaceAttend — Hệ Thống Điểm Danh Khuôn Mặt

Hệ thống chấm công nhận diện khuôn mặt thời gian thực, xây dựng bằng FastAPI + React + OpenCV. Hỗ trợ đăng ký khuôn mặt, điểm danh tự động qua webcam/mobile, báo cáo xuất Excel và quản lý nhân viên đầy đủ.

**Demo:** https://doan-pi.vercel.app

---

## Tính năng

- Nhận diện khuôn mặt realtime qua webcam (PC & mobile) bằng **mô hình học sâu** (SCRFD + ArcFace) — xem mục *Độ chính xác nhận diện*
- Đăng ký khuôn mặt với 5 ảnh + augmentation (tối đa 25 encodings/nhân viên)
- Check-in / Check-out tự động, ghi nhận đúng giờ / trễ / vắng
- Tính số phút đi trễ, số phút về sớm, giờ làm, **giờ tăng ca** và **tổng công trong tháng** cho từng nhân viên
- **Giới hạn thiết bị** được phép nhận diện: chỉ thiết bị đã ghép nối bằng mã do admin cấp mới điểm danh được
- Phát hiện **trùng khuôn mặt** (từ 2 nhân viên trở lên cùng khớp khi quét): ghi nhận, yêu cầu các nhân viên liên quan **đăng ký lại khuôn mặt**
- Nhân viên đăng nhập tại `/employee-login` để xem **lịch sử chấm công của chính mình** (`/my-attendance`) theo từng tháng
- WebSocket broadcast kết quả điểm danh realtime
- Auto checkout + mark vắng lúc 00:05 hàng ngày (có catch-up khi server restart)
- Dashboard thống kê theo tháng + biểu đồ
- Xuất báo cáo Excel
- Quản lý nhân viên, tài khoản, cấu hình hệ thống
- JWT authentication (admin + nhân viên)
- Rate limiting trên endpoint điểm danh

---

## Quy tắc chấm công

Tất cả cấu hình ở **Quản Trị → Cấu hình hệ thống → Quy tắc giờ giấc**. Mọi phép tính nằm trong `backend/attendance_calc.py`.

| Cấu hình | Mặc định | Ý nghĩa |
|---|---|---|
| `work_start` / `work_end` | 07:30 / 17:30 | Giờ vào ca / tan ca |
| `late_hour:late_minute` | 07:35 | Check-in từ mốc này trở đi bị đánh dấu **đi trễ** (trước đó là khoảng châm chước) |
| `lunch_start` / `lunch_end` | 12:00 / 13:00 | Giờ nghỉ trưa, không tính công |
| `early_leave_grace` | 0 phút | Về sớm không quá số phút này thì bỏ qua |
| `missing_checkout_credit` | 0.5 | Công cho ngày quên check-out |
| `ot_min_minutes` | 30 phút | Ở lại sau `work_end` ít nhất bấy nhiêu phút mới tính tăng ca |
| `ot_max_minutes` | 240 phút | Tăng ca tối đa mỗi ngày |

**Đi trễ** — nếu check-in ≥ mốc trễ: `phút trễ = check-in − work_start`; ngược lại là 0.

**Về sớm** — check-out trước `work_end`: `phút về sớm = work_end − check-out` (nếu vượt `early_leave_grace`). Kiosk hiển thị cảnh báo ngay khi quét, nhật ký và báo cáo ghi lại số phút.

**Công của 1 ngày** — `min(1, giờ làm / giờ chuẩn)`:
- Giờ làm = từ `max(check-in, work_start)` đến `min(check-out, work_end)`, trừ nghỉ trưa. Đến sớm / làm quá giờ không được cộng thêm.
- Giờ chuẩn (= 1 công) = `work_end − work_start − nghỉ trưa` (mặc định 9 giờ).
- Vắng mặt = 0 công. Đang làm (chưa check-out, hôm nay) chưa có công.
- **Quên check-out** (hệ thống tự checkout lúc 00:05): không biết giờ về thật nên lấy `missing_checkout_credit` và gắn cờ ⚠ để admin rà soát.

Ví dụ (ca 07:30–17:30): vào 08:00, tan 15:00 → trễ 30 phút, về sớm 150 phút, làm 6 giờ → **0.67 công**.

**Tăng ca** — check-out sau `work_end` và vượt `ot_min_minutes` thì `phút tăng ca = check-out − work_end` (tối đa `ot_max_minutes`). Tăng ca được tính riêng, **không cộng vào công**. Ngày quên check-out không có tăng ca. Ví dụ ra 18:15 → 45 phút; ra 17:50 → 0 (chưa đủ 30 phút).

**Tổng công tháng** = tổng công các ngày trong tháng. Xem ở Dashboard → *Bảng công tháng* (bấm vào nhân viên để xem từng ngày) hoặc trong file Excel xuất ra (sheet *Thống Kê Nhân Viên*).

**Nhân viên xem chấm công cá nhân** — đăng nhập bằng tài khoản nhân viên (tên đăng nhập = mã NV) → trang *Chấm công của tôi*: tổng công, số ngày trễ / về sớm / vắng, giờ tăng ca và bảng từng ngày. API `GET /api/attendance/me` lấy nhân viên từ token nên không xem được dữ liệu người khác. Các API toàn công ty (`/api/attendance/`, `/stats/*`, `/api/export/*`, `/api/configs/`) chỉ dành cho admin / viewer.

### Độ chính xác nhận diện

Bộ nhận diện cũ dùng đặc trưng LBP thủ công + Haar cascade (vector 1475 chiều): các khuôn mặt khác nhau vẫn có độ giống cao (cosine trung vị giữa người khác nhau ≈ 0.72), nên dễ nhầm người và dễ báo "trùng khuôn mặt". Đã thay bằng mô hình học sâu chạy ngay trong OpenCV (`cv2.dnn`, không cần thêm thư viện), code ở `backend/ai/deep.py`:

1. **Phát hiện** mặt + 5 điểm mốc bằng SCRFD (`det_500m_640.onnx`).
2. **Kiểm tra chất lượng**: mặt đủ lớn (≥ 80 px), không mờ, nhìn thẳng (không quay / nghiêng quá), chỉ một người trong khung → nếu không đạt sẽ báo lý do cụ thể (`FACE_TOO_SMALL`, `BLURRY`, `NOT_FRONTAL`, `MULTIPLE_FACES`) thay vì đoán bừa.
3. **Căn chỉnh** mặt theo 5 điểm mốc về khuôn mẫu 112×112.
4. **Mã hóa** bằng ArcFace MobileFaceNet (`w600k_mbf.onnx`) → vector 512 chiều, cộng thêm ảnh lật ngang cho ổn định.
5. **So khớp** bằng cosine: điểm của mỗi nhân viên là trung bình 3 mẫu giống nhất; nhận người đó khi điểm ≥ ngưỡng **và** hơn người giống thứ hai ≥ 0.06. Hai người cùng đạt ngưỡng và chênh < 0.06 → báo *trùng khuôn mặt*.

**Đăng ký khuôn mặt** cũng chặt hơn: mỗi ảnh được kiểm tra chất lượng, cần tối thiểu **3 ảnh đạt** (nên chụp 5); ảnh lọt người khác vào khung bị loại tự động (`DIFFERENT_PERSON`).

**Kết quả đo** trên 25 ảnh / 300 cặp có nhãn (bộ mẫu của DeepFace, `scripts/benchmark_accuracy.py`):

| | LBP + Haar (cũ) | SCRFD + ArcFace (mới) |
|---|---|---|
| AUC | 0.833 | **1.000** |
| Không phát hiện được mặt | 2/25 ảnh | **0/25** |
| Cặp cùng người nhận đúng khi *không nhầm ai* | 3.3% | **100%** |
| Điểm cặp khác người (lớn nhất) | 0.905 | **0.251** |
| Điểm cặp cùng người (nhỏ nhất) | 0.663 | **0.416** |
| Thời gian / ảnh (CPU) | ~200 ms | ~80 ms |

Thử thêm các điều kiện xấu (thiếu sáng ×0.3, gamma tối, cháy sáng, mờ σ=3, mặt nhỏ 220 px, JPEG q25, nghiêng 20°, nhiễu hạt): vẫn phát hiện 25/25 ảnh, điểm cùng người trung vị ≥ 0.64, khác người tối đa 0.29. Ngưỡng mặc định **0.45** (`face_match_threshold`) nằm giữa hai nhóm điểm với biên an toàn rộng.

> Đây là bộ ảnh nhỏ, chủ yếu mặt chính diện nên chỉ mang tính tham khảo. Hãy đo lại trên ảnh chụp thật tại nơi đặt máy chấm công: `python scripts/benchmark_accuracy.py <thư_mục_ảnh> <cặp.csv>` rồi chỉnh `face_match_threshold` ở *Quản Trị → Cấu hình hệ thống* (nâng lên nếu có nhầm người, hạ xuống nếu hay báo "chưa khớp").

**Nâng cấp không gián đoạn.** Vector cũ (LBP) và mới (ArcFace) không so sánh được với nhau, nên:
- Khi khởi động, nhân viên còn dùng khuôn mặt bản cũ được đánh dấu *nên đăng ký lại* (lý do `upgrade`, Dashboard hiện số lượng). Họ vẫn chấm công được bằng bộ LBP cũ cho tới khi đăng ký lại.
- Đăng ký lại xong là chuyển sang bộ mới; khi không còn ai dùng bản cũ, nhánh LBP tự không chạy.
- Nếu thiếu file model, hệ thống tự dùng lại LBP và ghi cảnh báo trong log (không bị lỗi).

**Model & giấy phép.** `ai/models/` chứa 2 file ONNX (~16 MB) lấy từ InsightFace *buffalo_sc*; `scripts/prepare_models.py` tải và chuẩn bị lại (detector được đóng băng kích thước 640×640 vì `cv2.dnn` của OpenCV 4.9 chưa đọc được ONNX kích thước động). **Model InsightFace chỉ dùng cho mục đích nghiên cứu / phi thương mại**; nếu triển khai thương mại cần thay bằng model có giấy phép phù hợp (sửa `ai/deep.py`). Có thể đặt thư mục khác bằng biến môi trường `FACE_MODEL_DIR`.

**Chưa có** chống giả mạo (ảnh in / video phát lại): bộ nhận diện không phân biệt người thật với ảnh chụp.

### Giới hạn thiết bị được phép nhận diện

Thay cho lọc theo IP (không chính xác khi backend chạy sau proxy như Render / Nginx vì mọi request cùng một IP). Mặc định **tắt** (mọi thiết bị đều điểm danh được); bật ở *Quản Trị → Thiết bị*.

1. Admin vào *Quản Trị → Thiết bị → Thêm thiết bị* → nhận **mã ghép nối** 8 ký tự (hiệu lực 10 phút, dùng 1 lần).
2. Trên thiết bị, mở trang điểm danh (`/checkin`) → màn hình *Thiết bị chưa được cấp phép* → nhập mã. Thiết bị nhận một **token ngẫu nhiên** lưu trong trình duyệt (`localStorage`); DB chỉ lưu `sha256` của token.
3. Từ đó mỗi lần quét, trình duyệt gửi header `X-Device-Token`; backend kiểm tra ở `/public/face-checkin`. Thiết bị lạ nhận mã `DEVICE_NOT_ALLOWED` (HTTP 403).
4. Admin có thể **tắt**, **đổi tên**, **ghép nối lại** (token cũ mất hiệu lực) hoặc **xóa** thiết bị bất cứ lúc nào. Nhập sai mã quá 5 lần / phút sẽ bị chặn tạm thời.

Lưu ý: xóa dữ liệu trình duyệt trên thiết bị sẽ mất token, cần ghép nối lại. Đã gỡ tính năng camera IP (`/proxy/stream`) và cấu hình `allowed_ips`; khi khởi động hệ thống tự xóa `allowed_ips` khỏi bảng `system_configs`.

### Xử lý trùng khuôn mặt

Khi quét điểm danh mà **từ 2 nhân viên trở lên cùng đạt ngưỡng nhận diện và chênh nhau < 0.02** (`DUP_MARGIN` trong `ai/detector.py`), hệ thống không chấm công cho ai mà chạy luồng sau (`backend/face_conflict.py`):

1. **Ghi nhận** — tạo / cập nhật 1 nhóm trong bảng `face_conflicts`. Kiosk chỉ báo "khuôn mặt khớp nhiều nhân viên", **không hiển thị tên** người liên quan. Hai lần trùng cách nhau dưới 30 giây chỉ tính 1 lần (tránh một khung hình xấu bị coi là trùng).
2. **Yêu cầu đăng ký lại** — khi nhóm bị trùng đủ `face_conflict_min_hits` lần (mặc định 3), tất cả nhân viên trong nhóm bị đánh dấu `face_reregister_required`. Nhân viên thấy cảnh báo đỏ ở trang *Chấm công của tôi* và trang đăng ký khuôn mặt; Dashboard hiện cảnh báo cho admin.
3. **Admin xử lý** ở *Quản Trị → Trùng khuôn mặt*: *Yêu cầu đăng ký lại* ngay (không chờ đủ số lần), *Xóa mặt* của một người (khi 1 người đăng ký nhầm), hoặc *Bỏ qua* (gỡ yêu cầu).
4. **Đăng ký lại có kiểm tra trùng** — bộ encoding mới được so với mọi nhân viên khác; nếu điểm trung bình ≥ ngưỡng nhận diện thì **từ chối** (HTTP 409, `FACE_DUPLICATE`; chỉ admin thấy tên người bị trùng). Đăng ký thành công thì gỡ yêu cầu, và nhóm tự chuyển *Đã xử lý* khi không còn ai trong nhóm bị yêu cầu. Nếu sau đó lại trùng, nhóm được mở lại.

Cột `employees.face_reregister_required` được thêm tự động khi khởi động (migration trong `main.py`); bảng `face_conflicts` do `create_all` tạo.

> Các số liệu được tính lại từ giờ check-in/out và cấu hình hiện tại (không lưu thêm cột trong DB), nên đổi cấu hình sẽ áp dụng cho cả dữ liệu cũ.

---

## Kiến trúc

```
Webcam / Mobile
      ↓
React + Vite (Frontend)
      ↓  REST API + WebSocket
FastAPI (Backend)
      ↓
OpenCV — LBP Face Recognition
      ↓
PostgreSQL (Database)
```

```
faceattend/
├── backend/
│   ├── main.py               # FastAPI app + scheduler auto-checkout/absent
│   ├── database.py           # SQLAlchemy + PostgreSQL
│   ├── models.py             # ORM: Employee, Attendance, User, Config
│   ├── schemas.py            # Pydantic schemas
│   ├── auth.py               # JWT authentication
│   ├── attendance_calc.py    # Tính phút trễ / về sớm / giờ làm / công
│   ├── face_conflict.py      # Luồng xử lý trùng khuôn mặt
│   ├── device_auth.py        # Ghép nối + kiểm tra thiết bị được phép nhận diện
│   ├── ai/deep.py            # Nhận diện học sâu: SCRFD + ArcFace (cv2.dnn)
│   ├── ai/models/            # det_500m_640.onnx, w600k_mbf.onnx
│   ├── scripts/              # prepare_models.py, benchmark_accuracy.py
│   ├── websocket.py          # WebSocket broadcast realtime
│   ├── ai/
│   │   └── detector.py       # Uniform LBP face detection & recognition (1475-dim)
│   └── routes/
│       ├── public_route.py   # /face-checkin (không cần token)
│       ├── employee_route.py # CRUD nhân viên + đăng ký mặt
│       ├── attendance_route.py
│       ├── config_route.py
│       ├── auth_route.py
│       └── export_route.py
└── frontend/
    └── src/
        ├── App.jsx
        ├── api/axios.js       # Axios instances (api / employeeApi / publicApi)
        ├── context/AuthContext.jsx
        └── pages/
            ├── Login.jsx
            ├── Dashboard.jsx
            ├── Realtime.jsx          # Điểm danh realtime
            ├── RegisterFace.jsx      # Admin đăng ký mặt
            ├── RegisterFacePage.jsx  # Nhân viên tự đăng ký
            ├── Employees.jsx
            └── Admin.jsx
```

---

## AI — Nhận diện khuôn mặt

**Bộ nhận diện chính: SCRFD + ArcFace (học sâu, 512 chiều, `backend/ai/deep.py`)** — mô tả và số liệu ở mục *Độ chính xác nhận diện* phía trên. Phần dưới đây mô tả **bộ LBP cũ**, hiện chỉ còn dùng cho nhân viên chưa đăng ký lại.

Thuật toán cũ: **Uniform LBP Histogram + Cosine Similarity**

- Phát hiện mặt: Haar Cascade (frontal + alt2 + profile), fallback nhiều điều kiện ánh sáng
- Preprocessing: CLAHE chuẩn hóa ánh sáng + Gaussian blur
- Blur filter: loại ảnh mờ (Laplacian variance < 50) trước khi encode
- Center crop: bỏ 10% border để loại nhiễu tóc/tai/background
- Encoding: Uniform LBP 5×5 grid × 59 bins = **1475 chiều** (rotation invariant)
- Normalize vector trước cosine similarity
- So sánh: Weighted voting top-5 (weight theo similarity)
- Threshold: cấu hình `face_threshold` (chỉ áp dụng cho bộ LBP cũ)
- Augmentation khi đăng ký: brightness ×4 biến thể → tối đa 25 encodings/nhân viên
- Cache encodings RAM khi server khởi động — giảm query DB mỗi lần check-in
- EXIF rotation fix cho ảnh mobile
- Bounding box realtime trên browser qua face-api.js (TinyFaceDetector)

| Tiêu chí | Giá trị |
|---|---|
| Encoding dimension | 1475 (Uniform LBP, bản cũ) / 512 (ArcFace, bản mới) |
| Threshold mặc định | `face_threshold` (LBP cũ) / `face_match_threshold` = 0.45 (học sâu) |
| Tốc độ inference | ~200ms/ảnh LBP, ~80ms/ảnh học sâu (CPU) |
| Encodings/nhân viên | tối đa 25 (LBP) / 3–5 (học sâu) |
| Browser detect | face-api.js TinyFaceDetector |

---

## Stack

| Thành phần | Công nghệ |
|---|---|
| Backend | FastAPI 0.111, Python 3.11 |
| Database | PostgreSQL + SQLAlchemy 2.0 |
| AI | OpenCV 4.9, NumPy, Pillow |
| Frontend | React 18, Vite, Axios |
| Auth | JWT (python-jose) |
| Realtime | WebSocket (websockets) |
| Scheduler | APScheduler |
| Export | openpyxl |
| Deploy | Vercel (Frontend) + Render (Backend) + Database (Supabase) |

---

## Cài đặt local

### Backend

```bash
cd backend
python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate
pip install -r requirements.txt

# Tạo file .env
cp .env.example .env
# Chỉnh DATABASE_URL và SECRET_KEY trong .env

uvicorn main:app --reload --port 8000
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Truy cập: http://localhost:5173

---

## Biến môi trường

### Backend (`.env`)

```env
DATABASE_URL=postgresql://user:password@host/dbname
SECRET_KEY=your-secret-key
```

### Frontend (`.env.production`)

```env
VITE_API_URL=https://your-backend.onrender.com
VITE_WS_URL=wss://your-backend.onrender.com/ws
```

---

## Deploy

### Backend — Render.com (Web Service)

- **Build command:** `pip install -r requirements.txt`
- **Start command:** `uvicorn main:app --host 0.0.0.0 --port $PORT`
- **Environment variables:** `DATABASE_URL`, `SECRET_KEY`

### Frontend — Vercel

- **Project:** https://vercel.com/nguyenvinhkhans-projects/chamcong
- **Build command:** `npm run build`
- **Output directory:** `dist`
- **Environment variables:** `VITE_API_URL`, `VITE_WS_URL`

---

## Tài khoản mặc định

Sau khi deploy, tài khoản admin mặc định:

| Username | Password |
|---|---|
| admin | 123456 |

> ⚠️ Đổi mật khẩu ngay sau khi đăng nhập lần đầu.

---

## API chính

| Method | Endpoint | Mô tả |
|---|---|---|
| POST | `/api/auth/login` | Đăng nhập admin |
| GET | `/api/employees/` | Danh sách nhân viên |
| POST | `/api/employees/{id}/register-face` | Đăng ký khuôn mặt |
| POST | `/public/face-checkin` | Điểm danh (không cần token) |
| GET | `/api/attendance/` | Lịch sử điểm danh (kèm phút trễ, về sớm, công) |
| GET | `/api/attendance/stats/monthly?month=&year=&employee_id=` | Bảng công tháng, tổng công từng nhân viên (admin / viewer) |
| GET | `/api/attendance/me?month=&year=` | Lịch sử chấm công của chính nhân viên đang đăng nhập |
| GET | `/api/face-conflicts/?status=open\|resolved\|dismissed\|all` | Danh sách nhóm nhân viên bị trùng khuôn mặt (admin / viewer) |
| GET | `/api/devices/` | Danh sách thiết bị + trạng thái giới hạn (admin / viewer; chỉ admin thấy mã ghép nối) |
| POST | `/api/devices/` | Tạo thiết bị, cấp mã ghép nối (admin) |
| POST | `/api/devices/{id}/pairing-code` | Cấp mã mới để ghép nối lại (admin) |
| PATCH | `/api/devices/{id}` | Đổi tên / bật tắt thiết bị (admin) |
| DELETE | `/api/devices/{id}` | Xóa thiết bị (admin) |
| GET | `/public/device-status` | Thiết bị hiện tại có được phép nhận diện không (header `X-Device-Token`) |
| POST | `/public/devices/pair` | Đổi mã ghép nối lấy token thiết bị |
| GET | `/api/face-conflicts/summary` | Số nhóm đang trùng + số nhân viên đang bị yêu cầu đăng ký lại |
| POST | `/api/face-conflicts/{id}/request-reregister` | Yêu cầu ngay cả nhóm đăng ký lại (admin) |
| POST | `/api/face-conflicts/{id}/dismiss` | Bỏ qua nhóm, gỡ yêu cầu đăng ký lại (admin) |
| DELETE | `/api/employees/{id}/face` | Xóa khuôn mặt đã đăng ký của 1 nhân viên (admin) |
| GET | `/api/export/excel` | Xuất báo cáo Excel |
| WS | `/ws` | WebSocket realtime |

---

## Demo

### 1 — Frontend local + Backend Render (không cần cài Python)

Dùng khi chỉ muốn chạy thử giao diện, backend dùng server production sẵn có.

**Bước 1** — Tạo file `frontend/.env.local`:
```env
VITE_API_URL=https://doan-uh5r.onrender.com
VITE_WS_URL=wss://doan-uh5r.onrender.com/ws
```

**Bước 2** — Chạy frontend:
```bash
cd frontend
npm install
npm run dev
```

Truy cập: http://localhost:5173

> ⚠️ Render free tier có thể sleep — lần đầu load có thể chờ ~30 giây.

---

### 2 — Frontend local + Backend local (full local)

Dùng khi muốn phát triển, debug hoặc chạy offline.

**Yêu cầu:** Python 3.11+, PostgreSQL đang chạy trên máy.

**Bước 1** — Tạo database local:
```sql
CREATE DATABASE face_attendance;
```

**Bước 2** — Tạo `backend/.env`:
```env
DATABASE_URL=postgresql://postgres:YourPassword@localhost:5432/face_attendance
SECRET_KEY=local-dev-secret-key
ACCESS_TOKEN_EXPIRE_MINUTES=480
```

**Bước 3** — Chạy backend:
```bash
cd backend
python -m venv venv
venv\Scripts\activate        # Windows
# source venv/bin/activate   # Mac/Linux
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

**Bước 4** — Tạo `frontend/.env.local`:
```env
VITE_API_URL=http://localhost:8000
VITE_WS_URL=ws://localhost:8000/ws
```

**Bước 5** — Chạy frontend:
```bash
cd frontend
npm install
npm run dev
```

Truy cập: http://localhost:5173 — đăng nhập `admin / 123456`



---

## Lưu ý


- Sau khi cập nhật `detector.py`, toàn bộ nhân viên cần đăng ký lại khuôn mặt vì encoding format thay đổi
- Nên đăng ký mặt bằng PC/laptop để đảm bảo chất lượng ảnh tốt nhất