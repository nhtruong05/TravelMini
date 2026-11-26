from flask import Blueprint, request
from bson import ObjectId
from datetime import datetime, timezone
from routes.admin_compat import mongo
from routes.admin_auth_guard import admin_required
from routes.admin_response import success_response, error_response
from routes.admin_pagination import paginate
from routes.admin_helpers import id_query

admin_promotions_bp = Blueprint("admin_promotions", __name__)

VALID_SCOPES = {"BUS", "FLIGHT", "TRAIN", "ALL"}


def normalize_scope(value, default="ALL"):
    scope = str(value or default).strip().upper()
    return scope if scope in VALID_SCOPES else None


def normalize_usage_limit(value):
    if value in (None, ""):
        return None
    return int(value)

def serialize_promo(p):
    return {
        "id": str(p["_id"]),
        "code": p.get("code"),
        "type": p.get("type") or p.get("discountType", "PERCENT"),              # PERCENT | FIXED
        "value": p.get("value", p.get("discountValue", 0)),
        "minOrderAmount": p.get("minOrderAmount", p.get("minimumAmount", 0)),
        "maxDiscount": p.get("maxDiscount"),
        "startDate": (p.get("startDate") or p.get("startAt")).isoformat() if hasattr((p.get("startDate") or p.get("startAt")), "isoformat") else (p.get("startDate") or p.get("startAt")),
        "endDate": (p.get("endDate") or p.get("endAt")).isoformat() if hasattr((p.get("endDate") or p.get("endAt")), "isoformat") else (p.get("endDate") or p.get("endAt")),
        "usageLimit": p.get("usageLimit"),
        "usedCount": p.get("usedCount", 0),
        "status": p.get("status", "ACTIVE"),
        "description": p.get("description"),
        "scope": normalize_scope(p.get("scope"), "ALL"),
    }


@admin_promotions_bp.route("", methods=["GET"])
@admin_required
def list_promotions():
    page = int(request.args.get("page", 1))
    limit = int(request.args.get("limit", 10))
    search = request.args.get("search", "").strip()
    status = request.args.get("status", "")

    query = {}
    if search:
        query["code"] = {"$regex": search, "$options": "i"}
    if status:
        query["status"] = status.upper()

    result = paginate(mongo.db.promotions, query, page, limit)
    result["items"] = [serialize_promo(p) for p in result["items"]]
    return success_response(data=result)


@admin_promotions_bp.route("", methods=["POST"])
@admin_required
def create_promotion():
    data = request.get_json() or {}
    if not data.get("code") or not data.get("type") or data.get("value") is None:
        return error_response("Mã, loại và giá trị giảm là bắt buộc", 400)
    existing = mongo.db.promotions.find_one({"code": data["code"].upper()})
    if existing:
        return error_response("Mã giảm giá đã tồn tại", 409)
    data["code"] = data["code"].upper()
    data.setdefault("status", "ACTIVE")
    data.setdefault("usedCount", 0)
    # Store the canonical fields consumed by the customer booking APIs.
    scope = normalize_scope(data.get("scope"))
    if not scope:
        return error_response("Phạm vi áp dụng phải là BUS, FLIGHT, TRAIN hoặc ALL", 400)
    data["scope"] = scope
    try:
        data["usageLimit"] = normalize_usage_limit(data.get("usageLimit"))
    except (TypeError, ValueError):
        return error_response("Giới hạn lượt dùng phải là số", 400)
    data["discountType"] = str(data.pop("type", data.get("discountType", "PERCENT"))).upper()
    data["discountValue"] = int(data.pop("value", data.get("discountValue", 0)) or 0)
    data["minimumAmount"] = int(data.pop("minOrderAmount", data.get("minimumAmount", 0)) or 0)
    if "startDate" in data: data["startAt"] = data.pop("startDate")
    if "endDate" in data: data["endAt"] = data.pop("endDate")
    data["created_at"] = datetime.now(timezone.utc)
    result = mongo.db.promotions.insert_one(data)
    return success_response(data={"id": str(result.inserted_id)}, message="Tạo mã giảm giá thành công", status_code=201)


@admin_promotions_bp.route("/<promo_id>", methods=["PUT"])
@admin_required
def update_promotion(promo_id):
    data = request.get_json() or {}
    data.pop("_id", None)
    if "scope" in data:
        scope = normalize_scope(data["scope"])
        if not scope:
            return error_response("Phạm vi áp dụng phải là BUS, FLIGHT, TRAIN hoặc ALL", 400)
        data["scope"] = scope
    if "usageLimit" in data:
        try:
            data["usageLimit"] = normalize_usage_limit(data["usageLimit"])
        except (TypeError, ValueError):
            return error_response("Giới hạn lượt dùng phải là số", 400)
    if "type" in data: data["discountType"] = str(data.pop("type")).upper()
    if "value" in data: data["discountValue"] = int(data.pop("value") or 0)
    if "minOrderAmount" in data: data["minimumAmount"] = int(data.pop("minOrderAmount") or 0)
    if "startDate" in data: data["startAt"] = data.pop("startDate")
    if "endDate" in data: data["endAt"] = data.pop("endDate")
    data["updated_at"] = datetime.now(timezone.utc)
    try:
        result = mongo.db.promotions.update_one(id_query(promo_id), {"$set": data})
    except Exception:
        return error_response("ID không hợp lệ", 400)
    if result.matched_count == 0:
        return error_response("Mã giảm giá không tồn tại", 404)
    return success_response(message="Cập nhật thành công")


@admin_promotions_bp.route("/<promo_id>", methods=["DELETE"])
@admin_required
def delete_promotion(promo_id):
    try:
        result = mongo.db.promotions.delete_one(id_query(promo_id))
    except Exception:
        return error_response("ID không hợp lệ", 400)
    if result.deleted_count == 0:
        return error_response("Mã giảm giá không tồn tại", 404)
    return success_response(message="Xóa thành công")


@admin_promotions_bp.route("/<promo_id>/status", methods=["PATCH"])
@admin_required
def update_status(promo_id):
    data = request.get_json() or {}
    new_status = data.get("status", "").upper()
    if new_status not in ("ACTIVE", "INACTIVE"):
        return error_response("Trạng thái không hợp lệ", 400)
    try:
        result = mongo.db.promotions.update_one(
            id_query(promo_id),
            {"$set": {"status": new_status, "updated_at": datetime.now(timezone.utc)}},
        )
    except Exception:
        return error_response("ID không hợp lệ", 400)
    if result.matched_count == 0:
        return error_response("Mã không tồn tại", 404)
    return success_response(message=f"Cập nhật trạng thái thành {new_status}")

