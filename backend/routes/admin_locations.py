import re
from datetime import datetime, timezone

from flask import Blueprint, request
from routes.admin_compat import mongo
from routes.admin_auth_guard import admin_required
from routes.admin_response import success_response, error_response
from routes.admin_helpers import id_query, find_by_id

admin_locations_bp = Blueprint("admin_locations", __name__)
VALID_TYPES = {"AIRPORT", "TRAIN_STATION", "BUS_STATION", "PLACE", "OTHER"}
VALID_STATUSES = {"ACTIVE", "INACTIVE"}
CODE_REGEX = re.compile(r"^[A-Z0-9\-_]{2,20}$")
DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"
DEFAULT_COUNTRY = "VN"


def find_any_location(location_id):
    doc = find_by_id(mongo.db.locations, location_id)
    if doc:
        return "locations", doc
    for collection, location_type in (("flight_airports", "AIRPORT"), ("rail_stations", "TRAIN_STATION")):
        doc = find_by_id(mongo.db[collection], location_id) or mongo.db[collection].find_one({"code": str(location_id)})
        if doc:
            doc = dict(doc)
            doc.setdefault("type", location_type)
            doc.setdefault("status", "ACTIVE" if doc.get("active", True) else "INACTIVE")
            doc.setdefault("country", "VN")
            return collection, doc
    return None, None


def serialize_location(loc):
    created = loc.get("created_at") or loc.get("createdAt")
    updated = loc.get("updated_at") or loc.get("updatedAt")
    return {
        "id": str(loc.get("_id", loc.get("code", ""))),
        "code": loc.get("code", ""),
        "external_code": loc.get("external_code"),
        "name": loc.get("name", ""),
        "type": loc.get("type", "BUS_STATION" if loc.get("transport") == "BUS" else "OTHER"),
        "city": loc.get("city", ""),
        "country": loc.get("country", DEFAULT_COUNTRY),
        "address": loc.get("address"),
        "timezone": loc.get("timezone", DEFAULT_TIMEZONE),
        "status": loc.get("status", "ACTIVE" if loc.get("active", True) else "INACTIVE"),
        "featured": loc.get("featured", False),
        "created_at": created.isoformat() if hasattr(created, "isoformat") else created,
        "updated_at": updated.isoformat() if hasattr(updated, "isoformat") else updated,
    }


def validate_and_normalize(data, loc_id=None):
    code = str(data.get("code", "")).strip().upper()
    name = str(data.get("name", "")).strip()
    loc_type = str(data.get("type", "")).strip().upper()
    city = str(data.get("city", "")).strip()
    if not code or not CODE_REGEX.match(code):
        return None, "Mã địa điểm phải gồm 2–20 ký tự chữ in hoa, số, dấu gạch ngang hoặc gạch dưới"
    if not name:
        return None, "Tên địa điểm là bắt buộc"
    if loc_type not in VALID_TYPES:
        return None, "Loại địa điểm không hợp lệ"
    if not city:
        return None, "Thành phố / Tỉnh là bắt buộc"
    duplicate = None
    for collection in (mongo.db.locations, mongo.db.flight_airports, mongo.db.rail_stations):
        duplicate = collection.find_one({"code": code})
        if duplicate and str(duplicate.get("_id")) != str(loc_id):
            return None, f"Mã địa điểm '{code}' đã tồn tại"
    status = str(data.get("status", "ACTIVE")).strip().upper()
    if status not in VALID_STATUSES:
        status = "ACTIVE"
    return {
        "code": code,
        "external_code": str(data.get("external_code", "")).strip().upper()[:15] or None,
        "name": name,
        "type": loc_type,
        "city": city,
        "country": str(data.get("country", DEFAULT_COUNTRY)).strip() or DEFAULT_COUNTRY,
        "address": str(data.get("address", "")).strip() or None,
        "timezone": str(data.get("timezone", DEFAULT_TIMEZONE)).strip() or DEFAULT_TIMEZONE,
        "status": status,
    }, None


def write_location(normalized, existing_collection=None, location_id=None, featured=False):
    now = datetime.now(timezone.utc)
    loc_type = normalized["type"]
    if loc_type == "AIRPORT":
        collection = mongo.db.flight_airports
        doc = {"code": normalized["code"], "name": normalized["name"], "city": normalized["city"],
               "country": normalized["country"], "active": normalized["status"] == "ACTIVE",
               "address": normalized.get("address"), "timezone": normalized.get("timezone"),
               "featured": featured, "updatedAt": now}
        collection.update_one({"code": normalized["code"]}, {"$set": doc, "$setOnInsert": {"_id": normalized["code"], "createdAt": now}}, upsert=True)
        if existing_collection and existing_collection != "flight_airports":
            mongo.db[existing_collection].delete_one(id_query(location_id))
        return normalized["code"]
    if loc_type == "TRAIN_STATION":
        collection = mongo.db.rail_stations
        doc = {"code": normalized["code"], "name": normalized["name"], "city": normalized["city"],
               "region": normalized["city"], "active": normalized["status"] == "ACTIVE",
               "address": normalized.get("address"), "timezone": normalized.get("timezone"),
               "featured": featured, "updatedAt": now}
        collection.update_one({"code": normalized["code"]}, {"$set": doc, "$setOnInsert": {"_id": normalized["code"], "createdAt": now}}, upsert=True)
        if existing_collection and existing_collection != "rail_stations":
            mongo.db[existing_collection].delete_one(id_query(location_id))
        return normalized["code"]

    doc = {**normalized, "featured": featured, "updated_at": now}
    if existing_collection == "locations" and location_id:
        mongo.db.locations.update_one(id_query(location_id), {"$set": doc})
        return str(location_id)
    result = mongo.db.locations.insert_one({**doc, "created_at": now})
    if existing_collection and existing_collection != "locations":
        mongo.db[existing_collection].delete_one({"code": normalized["code"]})
    return str(result.inserted_id)


@admin_locations_bp.route("", methods=["GET"])
@admin_required
def list_locations():
    page = max(request.args.get("page", 1, type=int), 1)
    limit = min(max(request.args.get("limit", 10, type=int), 1), 100)
    search = request.args.get("search", "").strip().lower()
    loc_type = request.args.get("type", "").strip().upper()
    status = request.args.get("status", "").strip().upper()
    docs = list(mongo.db.locations.find({}))
    for doc in mongo.db.flight_airports.find({}):
        docs.append({**doc, "type": "AIRPORT", "status": "ACTIVE" if doc.get("active", True) else "INACTIVE"})
    for doc in mongo.db.rail_stations.find({}):
        docs.append({**doc, "type": "TRAIN_STATION", "status": "ACTIVE" if doc.get("active", True) else "INACTIVE"})
    filtered = []
    for doc in docs:
        if loc_type and doc.get("type", "BUS_STATION") != loc_type:
            continue
        if status and doc.get("status", "ACTIVE") != status:
            continue
        if search:
            haystack = " ".join(str(doc.get(k, "")) for k in ("name", "code", "city", "address", "external_code")).lower()
            if search not in haystack:
                continue
        filtered.append(doc)
    filtered.sort(key=lambda d: str(d.get("name", "")).lower())
    total = len(filtered)
    start = (page - 1) * limit
    return success_response(data={
        "items": [serialize_location(doc) for doc in filtered[start:start + limit]],
        "total": total, "page": page, "limit": limit,
        "total_pages": (total + limit - 1) // limit,
    }, total_active=sum(1 for d in docs if d.get("status", "ACTIVE") == "ACTIVE"), total_all=len(docs))


@admin_locations_bp.route("/<loc_id>", methods=["GET"])
@admin_required
def get_location(loc_id):
    collection_name, loc = find_any_location(loc_id)
    if not loc:
        return error_response("Địa điểm không tồn tại", 404)
    return success_response(data=serialize_location(loc))


@admin_locations_bp.route("", methods=["POST"])
@admin_required
def create_location():
    normalized, err = validate_and_normalize(request.get_json(silent=True) or {})
    if err:
        return error_response(err, 409 if "đã tồn tại" in err else 400)
    location_id = write_location(normalized)
    return success_response(data={"id": location_id}, message="Tạo địa điểm thành công", status_code=201)


@admin_locations_bp.route("/<loc_id>", methods=["PUT"])
@admin_required
def update_location(loc_id):
    collection_name, existing = find_any_location(loc_id)
    if not existing:
        return error_response("Địa điểm không tồn tại", 404)
    normalized, err = validate_and_normalize(request.get_json(silent=True) or {}, loc_id=loc_id)
    if err:
        return error_response(err, 409 if "đã tồn tại" in err else 400)
    location_id = write_location(normalized, collection_name, loc_id, bool(existing.get("featured", False)))
    return success_response(message="Cập nhật địa điểm thành công", id=location_id)


@admin_locations_bp.route("/<loc_id>/status", methods=["PATCH"])
@admin_required
def update_location_status(loc_id):
    collection_name, existing = find_any_location(loc_id)
    if not existing:
        return error_response("Địa điểm không tồn tại", 404)
    status = str((request.get_json(silent=True) or {}).get("status", "")).upper()
    if status not in VALID_STATUSES:
        return error_response("Trạng thái không hợp lệ. Dùng ACTIVE hoặc INACTIVE", 400)
    if collection_name == "locations":
        mongo.db.locations.update_one(id_query(loc_id), {"$set": {"status": status, "updated_at": datetime.now(timezone.utc)}})
    else:
        mongo.db[collection_name].update_one({"code": existing.get("code")}, {"$set": {"active": status == "ACTIVE", "updatedAt": datetime.now(timezone.utc)}})
    return success_response(message=f"Đã chuyển sang trạng thái: {status}")


@admin_locations_bp.route("/<loc_id>/featured", methods=["PATCH"])
@admin_required
def toggle_featured(loc_id):
    collection_name, existing = find_any_location(loc_id)
    if not existing:
        return error_response("Địa điểm không tồn tại", 404)
    featured = bool((request.get_json(silent=True) or {}).get("featured", False))
    updated_key = "updated_at" if collection_name == "locations" else "updatedAt"
    mongo.db[collection_name].update_one(
        {"_id": existing.get("_id")},
        {"$set": {"featured": featured, updated_key: datetime.now(timezone.utc)}},
    )
    return success_response(message=f"Cập nhật nổi bật: {featured}")


@admin_locations_bp.route("/<loc_id>", methods=["DELETE"])
@admin_required
def delete_location(loc_id):
    collection_name, existing = find_any_location(loc_id)
    if not existing:
        return error_response("Địa điểm không tồn tại", 404)
    if collection_name == "locations":
        mongo.db.locations.delete_one(id_query(loc_id))
    else:
        mongo.db[collection_name].delete_one({"code": existing.get("code")})
    return success_response(message="Xóa địa điểm thành công")
