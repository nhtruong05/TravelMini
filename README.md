# Travel Mini — Integrated Project

Dự án gồm một backend Flask dùng chung và hai frontend riêng cho khách hàng (User) và quản trị viên (Admin). Cả hai frontend gọi cùng backend và cùng cơ sở dữ liệu MongoDB `travel_mini`.

## 1. Cấu trúc

```text
TravelMini_Integrated/
├── backend/                 # Flask API + MongoDB + JWT
│   ├── app.py
│   ├── models/
│   ├── routes/              # API user + admin
│   ├── scripts/             # Tạo admin và seed dữ liệu demo
│   ├── requirements.txt
│   └── .env.example
└── frontend/
    ├── user/                # React/Vite — khách hàng
    └── admin/               # React/Vite — quản trị viên
```

## 2. Kiến trúc chạy

- Backend Flask: `http://127.0.0.1:5000`
- Frontend khách hàng: `http://localhost:5175`
- Frontend quản trị: `http://localhost:5174/admin/login`
- MongoDB database mặc định: `travel_mini`
- Cả hai Vite app proxy `/api` về cùng Flask ở cổng `5000`.
- Cả hai khu vực đăng nhập dùng chung collection `users`, chung JWT secret và chung kiểm tra token bị thu hồi. API quản trị yêu cầu tài khoản có `role: ADMIN`.

## 3. Cài đặt backend

Yêu cầu Python 3.10+ và MongoDB đang chạy.

Mở terminal tại thư mục `backend`:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Mở `backend/.env`, kiểm tra `MONGO_URI`, `MONGO_DB_NAME`, đặt `JWT_SECRET_KEY` thành chuỗi ngẫu nhiên riêng. Không commit file `.env` lên GitHub.

Tạo tài khoản quản trị:

```powershell
python scripts/create_admin.py
```

Tài khoản admin được lưu trong cùng collection `users` với khách hàng, nhưng có `role: ADMIN`. Script không tự nâng tài khoản CUSTOMER thành ADMIN.

Khởi động backend:

```powershell
python app.py
```

Kiểm tra: mở `http://127.0.0.1:5000/api/health`.

## 4. Chạy frontend khách hàng (User)

Mở terminal mới:

```powershell
cd frontend/user
npm install
npm run dev
```

Truy cập `http://localhost:5175`.

## 5. Chạy frontend quản trị (Admin)

Mở terminal mới:

```powershell
cd frontend/admin
npm install
npm run dev
```

Truy cập `http://localhost:5174/admin/login` và đăng nhập bằng tài khoản ADMIN tạo ở bước 3.

## 6. Seed dữ liệu demo (tùy chọn)

Chỉ chạy khi cần nạp dữ liệu mẫu và đã sao lưu database:

```powershell
cd backend
python scripts/seed_bus_demo.py
python scripts/seed_flight_demo.py
python scripts/seed_rail_demo.py
```

Các script seed có thể thêm/cập nhật dữ liệu demo. Kiểm tra nội dung script trước khi chạy trên database đang có dữ liệu nghiệp vụ.

## 7. VNPay Sandbox và ngrok

Mặc định VNPay tắt trong `.env.example`. Để bật Sandbox, điền `VNPAY_ENABLED=true`, `VNPAY_TMN_CODE`, `VNPAY_HASH_SECRET` và cấu hình các URL callback tương ứng trong `backend/.env`. Khi dùng ngrok, các URL callback và `VNPAY_FRONTEND_URL` phải trỏ tới đúng public URL được VNPay truy cập. Không lưu thông tin merchant thật trong `.env.example`, source code hoặc GitHub.

Các booking máy bay và tàu hỏa của phiên bản coursework hiện dùng dữ liệu lịch/giá mô phỏng; không phải kết nối inventory thực của hãng vận chuyển. Module xe khách lưu booking/seat/payment trong các collection riêng của bus; flight và train lưu trạng thái thanh toán trong document booking.

## 8. Chức năng Admin

- Dashboard, thống kê và doanh thu.
- Quản lý tài khoản.
- Quản lý sân bay, nhà ga và bến xe.
- Quản lý nhà cung cấp, tuyến và chuyến.
- Quản lý booking ba phương tiện.
- Quản lý giao dịch, khuyến mãi, CMS và hỗ trợ.

Các API admin nằm dưới `/api/admin/...` và được bảo vệ bằng JWT + role ADMIN.

## 9. Đưa lên GitHub

1. Tạo repository mới.
2. Đưa toàn bộ thư mục `TravelMini_Integrated` lên repository.
3. Kiểm tra `backend/.env`, `node_modules`, `.venv`, `dist` không được commit.
4. Chỉ commit file `.env.example` đã được làm sạch.

```powershell
git init
git add .
git status
git commit -m "Integrate Travel Mini user, admin and Flask backend"
git branch -M main
git remote add origin <GITHUB_REPOSITORY_URL>
git push -u origin main
```

## 10. Lưu ý tích hợp dữ liệu

- `flight_bookings` và `rail_bookings` hiện được tạo bởi các module demo cũ dựa nhiều vào thông tin liên hệ; các booking lịch sử cũ có thể chưa gắn `userId`. Không tự động gán booking cũ vào tài khoản nếu không có dữ liệu xác minh.
- Địa điểm được lưu tại `locations` (bus), `flight_airports` (flight) và `rail_stations` (train). Admin Location API đọc/ghi vào đúng collection để frontend user sử dụng được.
- Khi admin tạo chuyến BUS, backend sinh document ghế trong `seats` để API tìm kiếm và sơ đồ ghế của User nhìn thấy sức chứa.
- Quan hệ giữa collection MongoDB là tham chiếu logic bằng các trường như `routeId`, `tripId`, `flightCode`, `trainCode`, `bookingId`; MongoDB không tự áp đặt foreign key.

## 11. Chạy nhanh trên Windows

Sau khi đã cài dependencies và tạo `backend/.env`, có thể mở ba cửa sổ terminal riêng bằng cách chạy các file ở thư mục gốc:

- `START_BACKEND.bat` — Flask API, cổng 5000.
- `START_USER.bat` — giao diện khách hàng, cổng 5175.
- `START_ADMIN.bat` — giao diện quản trị, cổng 5174.

Các file `.bat` chỉ là shortcut gọi lệnh; chúng không tự cài Python packages hoặc npm packages.
