"""Authenticated, unified booking history for BUS, FLIGHT and TRAIN."""
from datetime import datetime, timezone, timedelta
import re

from bson import ObjectId
from flask import Blueprint, current_app, jsonify
from flask_jwt_extended import get_jwt_identity, jwt_required
from pymongo.errors import PyMongoError

profile_history_bp = Blueprint("profile_history", __name__, url_prefix="/api/profile")
VN_TZ = timezone(timedelta(hours=7))


def get_db():
    return current_app.config["DB"]


def iso(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return value


def combine_local_datetime(day, clock):
    day, clock = str(day or "").strip(), str(clock or "").strip()
    if not day:
        return None
    try:
        time_part = clock[:8] if clock else "00:00:00"
        if len(time_part) == 5:
            time_part += ":00"
        parsed = datetime.fromisoformat(f"{day}T{time_part}")
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=VN_TZ)
        return iso(parsed)
    except (ValueError, TypeError):
        return day + (f"T{clock}" if clock else "")


def safe_int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def user_for_identity(db):
    identity = str(get_jwt_identity() or "")
    if not identity:
        return None, ""
    user = db.users.find_one({"_id": ObjectId(identity)}) if ObjectId.is_valid(identity) else None
    if not user:
        user = db.users.find_one({"_id": identity})
    return (user, str(user.get("_id", identity))) if user else (None, identity)


def booking_history_item(doc):
    service = str(doc.get("orderType", "BUS")).upper()
    snapshot = doc.get("tripSnapshot") or {}
    origin = snapshot.get("originName") or doc.get("originName") or doc.get("originCode", "")
    destination = snapshot.get("destinationName") or doc.get("destinationName") or doc.get("destinationCode", "")
    if service == "BUS":
        departure = snapshot.get("departureAt") or doc.get("departureAt")
        arrival = snapshot.get("arrivalAt") or doc.get("arrivalAt")
        provider = doc.get("provider", "Nhà xe")
    else:
        departure = combine_local_datetime(doc.get("departureDate"), doc.get("departureTime"))
        arrival = combine_local_datetime(doc.get("arrivalDate") or doc.get("departureDate"), doc.get("arrivalTime"))
        provider = doc.get("airline") if service == "FLIGHT" else doc.get("operator", "Đường sắt")
    return {
        "transport": service.lower(),
        "id": str(doc.get("_id", doc.get("bookingCode", ""))),
        "bookingCode": doc.get("bookingCode", ""),
        "status": doc.get("status", "PENDING"),
        "paymentStatus": doc.get("paymentStatus", ""),
        "provider": provider or "",
        "airline": doc.get("airline", ""),
        "operator": doc.get("operator", ""),
        "flightNumber": doc.get("flightNumber", ""),
        "trainCode": doc.get("trainCode", ""),
        "originName": origin,
        "destinationName": destination,
        "departureAt": iso(departure),
        "arrivalAt": iso(arrival),
        "departureDate": doc.get("departureDate", ""),
        "departureTime": doc.get("departureTime", ""),
        "createdAt": iso(doc.get("createdAt")),
        "passengerCount": safe_int(doc.get("passengerCount", len(doc.get("passengers", [])))),
        "finalAmount": safe_int(doc.get("finalAmount", doc.get("totalAmount", 0))),
        "currency": doc.get("currency", "VND"),
    }


@profile_history_bp.get("/history")
@jwt_required()
def my_booking_history():
    db = get_db()
    user, user_id = user_for_identity(db)
    if not user:
        return jsonify({"success": False, "message": "Không tìm thấy tài khoản. Vui lòng đăng nhập lại."}), 404
    emails = list(dict.fromkeys(
        str(value).strip().lower()
        for value in [user.get("email", ""), *(user.get("emailHistory") or [])]
        if str(value or "").strip()
    ))
    ownership = [{"userId": user_id}]
    if emails:
        ownership.append({"contactEmail": {"$in": emails}})
    criteria = {"$or": ownership}
    try:
        docs = list(db.bookings.find(criteria).sort("createdAt", -1).limit(150))
    except PyMongoError:
        return jsonify({"success": False, "message": "Không thể tải lịch sử đặt vé từ MongoDB."}), 503

    items = [booking_history_item(doc) for doc in docs]
    items.sort(key=lambda item: item.get("departureAt") or item.get("createdAt") or "", reverse=True)
    counts = {
        "all": len(items),
        "bus": sum(item["transport"] == "bus" for item in items),
        "flight": sum(item["transport"] == "flight" for item in items),
        "train": sum(item["transport"] == "train" for item in items),
    }
    return jsonify({"success": True, "items": items, "counts": counts}), 200
