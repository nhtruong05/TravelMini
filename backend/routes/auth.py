from datetime import datetime, timezone
import re

from bson import ObjectId
from email_validator import validate_email, EmailNotValidError
from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import create_access_token, get_jwt, get_jwt_identity, jwt_required
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.security import check_password_hash

from models.user import create_user_document, verify_password
from routes.admin_response import success_response

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def get_db():
    return current_app.config["DB"]


def user_id_from_token():
    identity = str(get_jwt_identity() or "")
    if not ObjectId.is_valid(identity):
        return None
    return ObjectId(identity)


def public_user(user):
    if not user:
        return None
    created = user.get("created_at") or user.get("createdAt")
    updated = user.get("updated_at") or user.get("updatedAt")
    return {
        "id": str(user.get("_id", "")),
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "phone": user.get("phone", user.get("phone_number", "")) or "",
        "role": user.get("role", "CUSTOMER"),
        "created_at": created.isoformat() if hasattr(created, "isoformat") else created,
        "updated_at": updated.isoformat() if hasattr(updated, "isoformat") else updated,
    }


@auth_bp.post("/register")
def register():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    password = data.get("password", "")
    phone = str(data.get("phone", "")).strip()

    if not name or not email or not password:
        return jsonify({"success": False, "message": "Vui lòng nhập đầy đủ họ tên, email và mật khẩu."}), 400
    if len(name) > 100:
        return jsonify({"success": False, "message": "Họ tên quá dài."}), 400
    if len(password) < 8:
        return jsonify({"success": False, "message": "Mật khẩu phải có ít nhất 8 ký tự."}), 400
    if phone and (not re.fullmatch(r"\+?[\d\s().-]{8,24}", phone) or len(re.sub(r"\D", "", phone)) < 8):
        return jsonify({"success": False, "message": "Số điện thoại không hợp lệ."}), 400
    try:
        email = validate_email(email, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return jsonify({"success": False, "message": "Email không hợp lệ."}), 400

    db = get_db()
    if db.users.find_one({"email": email}):
        return jsonify({"success": False, "message": "Email đã được sử dụng."}), 409
    user = create_user_document(name, email, password, phone)
    try:
        result = db.users.insert_one(user)
        user["_id"] = result.inserted_id
    except DuplicateKeyError:
        return jsonify({"success": False, "message": "Email đã được sử dụng."}), 409
    except PyMongoError:
        return jsonify({"success": False, "message": "Không thể tạo tài khoản lúc này."}), 503
    return jsonify({"success": True, "message": "Đăng ký thành công.", "user": public_user(user)}), 201


@auth_bp.post("/login")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = data.get("password", "")
    if not email or not password:
        return jsonify({"success": False, "message": "Vui lòng nhập email và mật khẩu."}), 400
    user = get_db().users.find_one({"email": email})
    if not user or not verify_password(user, password):
        return jsonify({"success": False, "message": "Email hoặc mật khẩu không chính xác."}), 401
    token = create_access_token(identity=str(user["_id"]))
    return jsonify({"success": True, "message": "Đăng nhập thành công.", "access_token": token, "user": public_user(user)}), 200


@auth_bp.post("/admin/login")
def admin_login():
    """Admin login shares users collection and JWT configuration with customer auth."""
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = data.get("password", "")
    if not email or not password:
        return jsonify({"success": False, "message": "Email và mật khẩu không được để trống."}), 400

    user = get_db().users.find_one({"email": email})
    if not user:
        return jsonify({"success": False, "message": "Email hoặc mật khẩu không đúng."}), 401
    if str(user.get("role", "")).upper() != "ADMIN":
        return jsonify({"success": False, "message": "Tài khoản không có quyền quản trị."}), 403
    if str(user.get("status", "ACTIVE")).upper() == "LOCKED":
        return jsonify({"success": False, "message": "Tài khoản đã bị khóa."}), 403

    valid_password = False
    stored_hash = user.get("password_hash")
    if stored_hash:
        try:
            valid_password = verify_password(user, password)
        except (TypeError, ValueError):
            valid_password = False
    # Compatibility with older admin records created by the separate Travello app.
    if not valid_password and user.get("password"):
        try:
            import bcrypt
            legacy_hash = user["password"]
            if isinstance(legacy_hash, str):
                legacy_hash = legacy_hash.encode("utf-8")
            valid_password = bcrypt.checkpw(str(password).encode("utf-8"), legacy_hash)
        except Exception:
            valid_password = False

    if not valid_password:
        return jsonify({"success": False, "message": "Email hoặc mật khẩu không đúng."}), 401

    token = create_access_token(identity=str(user["_id"]))
    return success_response(data={
        "token": token,
        "admin": {
            "id": str(user["_id"]),
            "name": user.get("name", "Admin"),
            "email": user.get("email", email),
            "role": "ADMIN",
        },
    }, message="Đăng nhập quản trị thành công.")


@auth_bp.get("/me")
@jwt_required()
def get_profile():
    user_id = user_id_from_token()
    if not user_id:
        return jsonify({"success": False, "message": "ID tài khoản không hợp lệ. Vui lòng đăng nhập lại."}), 401
    user = get_db().users.find_one({"_id": user_id})
    if not user:
        return jsonify({"success": False, "message": "Không tìm thấy tài khoản."}), 404
    return jsonify({"success": True, "user": public_user(user)}), 200


@auth_bp.patch("/me")
@jwt_required()
def update_profile():
    data = request.get_json(silent=True) or {}
    user_id = user_id_from_token()
    if not user_id:
        return jsonify({"success": False, "message": "ID tài khoản không hợp lệ. Vui lòng đăng nhập lại."}), 401

    db = get_db()
    current = db.users.find_one({"_id": user_id})
    if not current:
        return jsonify({"success": False, "message": "Không tìm thấy tài khoản."}), 404

    name = str(data.get("name", current.get("name", ""))).strip()
    email_input = str(data.get("email", current.get("email", ""))).strip().lower()
    phone = str(data.get("phone", current.get("phone", "")) or "").strip()

    if not name:
        return jsonify({"success": False, "message": "Họ tên không được để trống."}), 400
    if len(name) > 100:
        return jsonify({"success": False, "message": "Họ tên quá dài."}), 400
    try:
        email = validate_email(email_input, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return jsonify({"success": False, "message": "Email không hợp lệ."}), 400
    if phone and (not re.fullmatch(r"\+?[\d\s().-]{8,24}", phone) or len(re.sub(r"\D", "", phone)) < 8):
        return jsonify({"success": False, "message": "Số điện thoại không hợp lệ."}), 400

    duplicate = db.users.find_one({"email": email, "_id": {"$ne": user_id}}, {"_id": 1})
    if duplicate:
        return jsonify({"success": False, "message": "Email này đã được tài khoản khác sử dụng."}), 409

    now = datetime.now(timezone.utc)
    update_fields = {"name": name, "email": email, "phone": phone, "updated_at": now}
    old_email = str(current.get("email", "")).strip().lower()
    update_ops = {"$set": update_fields}
    if old_email and old_email != email:
        update_ops["$addToSet"] = {"emailHistory": old_email}
    try:
        db.users.update_one({"_id": user_id}, update_ops)
    except DuplicateKeyError:
        return jsonify({"success": False, "message": "Email này đã được tài khoản khác sử dụng."}), 409
    except PyMongoError:
        return jsonify({"success": False, "message": "Không thể lưu hồ sơ lúc này. Vui lòng thử lại."}), 503

    refreshed = db.users.find_one({"_id": user_id})
    return jsonify({"success": True, "message": "Cập nhật hồ sơ thành công.", "user": public_user(refreshed)}), 200


@auth_bp.post("/logout")
@jwt_required()
def logout():
    jti = get_jwt().get("jti")
    if jti:
        get_db().revoked_tokens.update_one(
            {"jti": jti},
            {"$set": {"jti": jti, "revoked_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
    return jsonify({"success": True, "message": "Đăng xuất thành công."}), 200
