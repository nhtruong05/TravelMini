"""Create an ADMIN account in the shared Travel Mini users collection.
Run from backend/: python scripts/create_admin.py
"""
from getpass import getpass
import os
from datetime import datetime, timezone
from dotenv import load_dotenv
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError
from werkzeug.security import generate_password_hash

load_dotenv()
uri = os.getenv("MONGO_URI", "mongodb://localhost:27017/")
db_name = os.getenv("MONGO_DB_NAME", "travel_mini")
name = input("Tên quản trị viên: ").strip() or "Travel Mini Admin"
email = input("Email admin: ").strip().lower()
password = getpass("Mật khẩu (ít nhất 8 ký tự): ")
confirm = getpass("Nhập lại mật khẩu: ")
if not email or len(password) < 8 or password != confirm:
    raise SystemExit("Email không hợp lệ, mật khẩu quá ngắn hoặc nhập lại không khớp.")

client = MongoClient(uri, serverSelectionTimeoutMS=5000)
db = client[db_name]
existing = db.users.find_one({"email": email})
now = datetime.now(timezone.utc)
if existing:
    if existing.get("role") == "ADMIN":
        print("Tài khoản ADMIN này đã tồn tại; không thay đổi dữ liệu.")
    else:
        raise SystemExit("Email đã thuộc tài khoản khác. Không tự nâng CUSTOMER thành ADMIN để tránh cấp quyền nhầm.")
else:
    doc = {
        "name": name, "email": email, "phone": "",
        "password_hash": generate_password_hash(password),
        "role": "ADMIN", "status": "ACTIVE",
        "created_at": now, "updated_at": now,
    }
    try:
        db.users.insert_one(doc)
        print(f"Đã tạo tài khoản ADMIN: {email}")
    except DuplicateKeyError:
        raise SystemExit("Email đã tồn tại. Kiểm tra lại collection users.")
client.close()
