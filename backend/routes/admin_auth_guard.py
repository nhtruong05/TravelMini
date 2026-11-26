from functools import wraps
from bson import ObjectId
from flask_jwt_extended import verify_jwt_in_request, get_jwt_identity, get_jwt
from routes.admin_compat import mongo
from routes.admin_response import error_response


def _current_user():
    identity = str(get_jwt_identity() or "")
    user = None
    if ObjectId.is_valid(identity):
        user = mongo.db.users.find_one({"_id": ObjectId(identity)})
    if user is None:
        user = mongo.db.users.find_one({"email": identity.lower()})
    return user


def admin_required(fn):
    """Require an active JWT, non-revoked token and ADMIN role."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            verify_jwt_in_request()
        except Exception:
            return error_response("Token không hợp lệ hoặc đã hết hạn", 401)
        jti = get_jwt().get("jti")
        if jti and mongo.db.revoked_tokens.find_one({"jti": jti}):
            return error_response("Token đã bị thu hồi", 401)
        user = _current_user()
        if not user or str(user.get("role", "")).upper() != "ADMIN":
            return error_response("Không có quyền truy cập khu vực quản trị", 403)
        if str(user.get("status", "ACTIVE")).upper() == "LOCKED":
            return error_response("Tài khoản quản trị đã bị khóa", 403)
        return fn(*args, **kwargs)
    return wrapper
