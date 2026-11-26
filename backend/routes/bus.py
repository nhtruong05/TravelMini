"""Bus-ticket booking API for Travel Mini v2.

This module uses the Flask application's configured MongoDB database and JWTManager.
It intentionally models one price per trip; physical seats/berths live in `seats`.

Important operational notes:
- Run scripts/migrate_bus_integrity.py before enabling this version in production.
- Do not create a TTL index on seat_holds.expiresAt. Hold history must be retained.
- MongoDB multi-document transactions are not assumed. Payment settlement is a
  recoverable state machine using conditional updates and an expiring processing lease.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlencode
from uuid import uuid4

from bson import ObjectId
from flask import Blueprint, jsonify, redirect, request
from flask_jwt_extended import get_jwt, get_jwt_identity, jwt_required
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

bus_bp = Blueprint("bus", __name__, url_prefix="/api/bus")
logger = logging.getLogger(__name__)
HOLD_MINUTES = 10
MAX_HELD_SEATS = 8
MAX_ACTIVE_HOLDS_PER_SESSION = 2
MAX_ACTIVE_HOLDS_PER_USER = 3
PAYMENT_LOCK_SECONDS = 30
SETTLEMENT_LEASE_SECONDS = 60
SEARCH_TRIP_CAP = 2000
VN_TIMEZONE = timezone(timedelta(hours=7))
VNPAY_DEFAULT_URL = "https://sandbox.vnpayment.vn/paymentv2/vpcpay.html"
REFUND_TYPE_PAYMENT_ONLY = "PAYMENT_ONLY"
REFUND_TYPE_BOOKING_CANCELLATION = "BOOKING_CANCELLATION"
ACTIVE_REFUND_STATUSES = (
    "PENDING_REVIEW", "APPROVED_PENDING_GATEWAY", "PROCESSING", "REFUND_APPLYING",
)
# (số giờ còn lại tối thiểu, % hoàn). Dưới ngưỡng thấp nhất thì không cho hủy.
REFUND_TIERS = [(24, 90), (12, 70), (6, 50)]


def refund_percent(hours_left):
    for hours, percent in REFUND_TIERS:
        if hours_left >= hours:
            return percent
    return None


def _bus_paid_payment(db, booking):
    payment = None
    owner_id = booking.get("settlementPaymentId")
    if owner_id:
        payment = db.payments.find_one({"_id": owner_id, "orderType": "BUS", "status": "SUCCEEDED"})
    if not payment:
        payment = db.payments.find_one({"bookingId": booking["_id"], "orderType": "BUS", "status": "SUCCEEDED"})
    return payment


def _bus_refund_quote(booking, payment, now):
    """Trả về (thông báo lỗi, thông tin hoàn tiền)."""
    departure = utc_datetime((booking.get("tripSnapshot") or {}).get("departureAt"))
    if not departure:
        return "Không xác định được giờ khởi hành của đơn.", None
    hours_left = (departure - now).total_seconds() / 3600
    percent = refund_percent(hours_left)
    if percent is None:
        return f"Chỉ được hủy vé trước giờ khởi hành ít nhất {REFUND_TIERS[-1][0]} giờ.", None
    paid = int(payment.get("amount") or booking.get("finalAmount") or 0)
    return None, {
        "percent": percent,
        "paidAmount": paid,
        "refundAmount": paid * percent // 100,
        "hoursLeft": round(hours_left, 1),
    }
TICKET_VALID_BOOKING_STATUSES = {
    "PAID", "COMPLETED", "TICKET_ISSUED",
    "CANCELLATION_REQUESTED", "REFUND_PROCESSING",
}
BUS_LOCATION_TYPES = {"BUS_STATION", "BUS_STOP", "PLACE", "STATION"}


def get_db():
    from app import db
    return db


def now_utc():
    return datetime.now(timezone.utc)


def utc_datetime(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def iso(value):
    if not isinstance(value, datetime):
        return value
    value = utc_datetime(value)
    return value.isoformat().replace("+00:00", "Z") if value else None


def norm(value: str) -> str:
    value = str(value or "").replace("Đ", "D").replace("đ", "d")
    value = unicodedata.normalize("NFD", value)
    value = "".join(c for c in value if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _vnpay_url_allowed(url: str) -> bool:
    lowered = str(url or "").strip().lower()
    if lowered.startswith("https://"):
        return True
    local = lowered.startswith("http://127.0.0.1") or lowered.startswith("http://localhost")
    production = os.getenv("APP_ENV", os.getenv("FLASK_ENV", "")).strip().lower() == "production"
    return local and not production


def json_error(message, status=400, **extra):
    body = {"success": False, "message": message}
    body.update(extra)
    return jsonify(body), status


def qr_data_url(payload):
    try:
        import base64
        from io import BytesIO
        import qrcode
        qr = qrcode.QRCode(version=None, box_size=5, border=2)
        qr.add_data(payload)
        qr.make(fit=True)
        image = qr.make_image(fill_color="#102b55", back_color="white")
        output = BytesIO()
        image.save(output, format="PNG")
        return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    except Exception:
        return None


def public_location(doc):
    if not doc:
        return None
    return {
        "id": str(doc.get("_id", doc.get("code", ""))),
        "code": doc.get("code", str(doc.get("_id", ""))),
        "name": doc.get("name", ""),
        "city": doc.get("city", ""),
        "type": doc.get("type", "PLACE"),
        "aliases": doc.get("aliases", []),
        "linkedLocationCodes": doc.get("linkedLocationCodes", []),
        "nearestStationName": doc.get("nearestStationName"),
        "estimatedDistanceKm": doc.get("estimatedDistanceKm"),
    }


def public_trip(trip, price=None, available_seats=None, match=None):
    doc = dict(trip)
    doc_id = str(doc.pop("_id", doc.get("id", "")))
    result = {
        "id": doc_id,
        "code": doc.get("tripCode", doc_id),
        "providerId": str(doc.get("providerId", "")),
        "provider": doc.get("provider", doc.get("providerName", "Nhà xe")),
        "providerLogoText": doc.get("providerLogoText", "TM"),
        "vehicleId": str(doc.get("vehicleId", "")),
        "vehicleType": doc.get("vehicleType", "Xe khách"),
        "originCode": doc.get("originCode", ""),
        "originName": doc.get("originName", ""),
        "originCity": doc.get("originCity", ""),
        "destinationCode": doc.get("destinationCode", ""),
        "destinationName": doc.get("destinationName", ""),
        "destinationCity": doc.get("destinationCity", ""),
        "departureAt": iso(doc.get("departureAt")),
        "arrivalAt": iso(doc.get("arrivalAt")),
        "departureDate": doc.get("departureDate", ""),
        "durationMinutes": doc.get("durationMinutes", 0),
        "stops": doc.get("stops", 0),
        "status": doc.get("status", "SCHEDULED"),
        "price": int(price if price is not None else doc.get("basePrice", 0)),
        "availableSeats": int(available_seats if available_seats is not None else 0),
        "changePolicy": doc.get("changePolicy", "Liên hệ nhà xe để kiểm tra điều kiện đổi vé."),
        "refundPolicy": doc.get("refundPolicy", "Yêu cầu hoàn vé được xét theo chính sách nhà xe."),
    }
    if match:
        result["destinationMatch"] = match
    return result


def is_bus_location(doc):
    transport = str(doc.get("transport") or "").upper()
    if transport and transport != "BUS":
        return False
    return transport == "BUS" or str(doc.get("type") or "").upper() in BUS_LOCATION_TYPES


def resolve_locations(db, query, selected_code=None):
    query = str(query or "").strip()[:120]
    candidates = []
    if selected_code:
        code = str(selected_code).strip()
        doc = db.locations.find_one({"$or": [{"code": code}, {"_id": code}]})
        if doc and is_bus_location(doc):
            candidates.append(doc)
    if query and not candidates:
        code_doc = db.locations.find_one({"$or": [{"code": query}, {"_id": query}]})
        if code_doc and is_bus_location(code_doc):
            candidates.append(code_doc)
        else:
            qnorm = norm(query)
            for doc in db.locations.find({}).limit(1000):
                if not is_bus_location(doc):
                    continue
                parts = [doc.get("name", ""), doc.get("city", ""), doc.get("code", "")]
                parts.extend(doc.get("aliases", []) or [])
                if any(qnorm == norm(x) or (len(qnorm) >= 3 and qnorm in norm(x)) for x in parts if x):
                    candidates.append(doc)
            candidates.sort(key=lambda d: (
                0 if qnorm in {norm(d.get("name")), norm(d.get("city")), norm(d.get("code"))} else 1,
                0 if d.get("type") in ("BUS_STATION", "STATION") else 1,
            ))
    target_codes, metadata = [], []
    code_match = {}
    for doc in candidates:
        code = str(doc.get("code", doc.get("_id", "")))
        linked = [str(x) for x in (doc.get("linkedLocationCodes") or []) if str(x)]
        if linked:
            for linked_code in linked:
                code_match.setdefault(linked_code, "NEARBY")
            target_codes.extend(linked)
            match_type = "NEARBY"
            mapped_codes = linked
        else:
            code_match[code] = "EXACT"
            target_codes.append(code)
            match_type = "EXACT"
            mapped_codes = [code]
        metadata.append({"location": doc, "matchType": match_type, "codes": mapped_codes})
    return candidates, list(dict.fromkeys(target_codes)), metadata, code_match


def fare_for_trip(db, trip):
    price = trip.get("basePrice")
    if price is not None:
        try:
            return max(0, int(price))
        except (ValueError, TypeError):
            pass
    fare = db.fares.find_one({"tripId": str(trip.get("_id"))}, sort=[("price", ASCENDING)])
    try:
        return max(0, int((fare or {}).get("price", 0)))
    except (ValueError, TypeError):
        return 0


def identity_value():
    value = get_jwt_identity()
    if isinstance(value, dict):
        return str(value.get("id") or value.get("_id") or value.get("sub") or "")
    return str(value or "")


def find_user_doc(db, identity):
    if not identity:
        return None
    queries = [{"_id": identity}, {"email": identity}]
    if ObjectId.is_valid(identity):
        queries.insert(0, {"_id": ObjectId(identity)})
    for query in queries:
        doc = db.users.find_one(query)
        if doc:
            return doc
    return None


def current_user_context(db):
    identity = identity_value()
    doc = find_user_doc(db, identity)
    user_id = str(doc.get("_id")) if doc else identity
    role = str((doc or {}).get("role") or get_jwt().get("role") or "CUSTOMER").upper()
    return user_id, role, doc


def require_role(*roles):
    db = get_db()
    _uid, role, _doc = current_user_context(db)
    if role not in {str(x).upper() for x in roles}:
        return json_error("Bạn không có quyền thực hiện chức năng này.", 403)
    return None


def booking_by_code(db, code):
    return db.bookings.find_one({"bookingCode": code, "orderType": "BUS"})


def parse_vnpay_pay_date(value):
    """VNPay vnp_PayDate is YYYYMMDDHHMMSS in Vietnam local time."""
    value = str(value or "").strip()
    if not re.fullmatch(r"\d{14}", value):
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=VN_TIMEZONE).astimezone(timezone.utc)
    except ValueError:
        return None


def _payment_statuses(db, booking_id):
    return list(db.payments.find(
        {"bookingId": booking_id, "orderType": "BUS"},
        {"_id": 1, "provider": 1, "status": 1},
    ))


def _has_inflight_or_paid_payment(db, booking_id):
    return db.payments.find_one({
        "bookingId": booking_id,
        "orderType": "BUS",
        "status": {"$in": ["PROCESSING", "SUCCEEDED", "SUCCEEDED_REFUND_REQUIRED"]},
    }) is not None


def _release_promotion_claim(db, code):
    if not code:
        return
    db.promotions.update_one({"code": code, "usedCount": {"$gt": 0}}, {"$inc": {"usedCount": -1}})


def _restore_promotion_usage(db, booking):
    """Give back one promo use after an unpaid expiry/cancel or a full ticket refund."""
    if not booking or booking.get("promotionUsageRestored"):
        return
    code = str((booking.get("promotion") or {}).get("code") or "")
    if not code:
        return
    claimed = db.bookings.update_one(
        {"_id": booking["_id"], "promotionUsageRestored": {"$ne": True}},
        {"$set": {"promotionUsageRestored": True, "updatedAt": now_utc()}},
    )
    if claimed.modified_count == 1:
        _release_promotion_claim(db, code)


def _claim_promotion(db, promo, now):
    """Atomically consume one use. Missing usedCount is treated as zero."""
    limit = promo.get("usageLimit", promo.get("usage_limit"))
    query = {"_id": promo["_id"]}
    if limit is not None:
        query["$or"] = [
            {"usedCount": {"$lt": int(limit)}},
            {"usedCount": {"$exists": False}},
        ]
    result = db.promotions.update_one(query, {"$inc": {"usedCount": 1}, "$set": {"updatedAt": now}})
    return result.modified_count == 1


def release_expired_seats(db, trip_id=None):
    """Expire holds with application logic; never delete Hold history.

    Booking is claimed as EXPIRING before seats are released. Payment settlement
    claims PENDING_PAYMENT -> PAYMENT_PROCESSING; these conditional transitions
    ensure only one path wins. Missing Hold documents are also reconciled from seats.
    Stuck payment leases are resumed before seats are released.
    """
    reconcile_stuck_settlements(db, trip_id=trip_id, limit=10)
    now = now_utc()
    hold_query = {"status": {"$in": ["ACTIVE", "CHECKOUT"]}, "expiresAt": {"$lte": now}}
    if trip_id:
        hold_query["tripId"] = trip_id
    hold_ids = {str(x["_id"]) for x in db.seat_holds.find(hold_query, {"_id": 1})}

    seat_query = {"status": "HELD", "heldUntil": {"$lte": now}}
    if trip_id:
        seat_query["tripId"] = trip_id
    for seat in db.seats.find(seat_query, {"_id": 1, "holdId": 1, "tripId": 1}):
        if seat.get("holdId"):
            hold_ids.add(str(seat["holdId"]))
        else:
            # Orphan HELD seat with no Hold reference. Only release if no booking owns it.
            db.seats.update_one(
                {"_id": seat["_id"], "status": "HELD", "holdId": None, "heldUntil": {"$lte": now}},
                {"$set": {"status": "AVAILABLE", "heldUntil": None, "updatedAt": now}},
            )

    for hold_id in hold_ids:
        hold = db.seat_holds.find_one({"_id": hold_id})
        bookings = list(db.bookings.find({"holdId": hold_id, "orderType": "BUS"}))
        if not bookings:
            # A hold without a booking can safely expire; only its own seats are released.
            db.seat_holds.update_one(
                {"_id": hold_id, "status": {"$in": ["ACTIVE", "CHECKOUT"]}, "expiresAt": {"$lte": now}},
                {"$set": {"status": "EXPIRED", "updatedAt": now}},
            )
            db.seats.update_many(
                {"holdId": hold_id, "status": "HELD"},
                {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}},
            )
            continue

        for booking in bookings:
            status = booking.get("status")
            if status in {"PAID", "COMPLETED", "TICKET_ISSUED", "PAYMENT_PROCESSING", "PAYMENT_REVIEW"}:
                continue
            if status == "PENDING_PAYMENT":
                # If an earlier payment attempt is already in its settlement path, leave it alone.
                if _has_inflight_or_paid_payment(db, booking["_id"]):
                    continue
                claimed = db.bookings.update_one(
                    {"_id": booking["_id"], "status": "PENDING_PAYMENT"},
                    {"$set": {"status": "EXPIRING", "expireStartedAt": now, "updatedAt": now}},
                )
                if claimed.modified_count != 1:
                    continue
                # Payment may have changed after the initial check; only PENDING can expire.
                db.payments.update_many(
                    {"bookingId": booking["_id"], "orderType": "BUS", "status": "PENDING"},
                    {"$set": {
                        "status": "EXPIRED", "expiredAt": now, "updatedAt": now,
                        "failureReason": "Seat hold expired before payment confirmation.",
                    }},
                )
                # If a callback claimed the payment concurrently, do not release seats.
                if _has_inflight_or_paid_payment(db, booking["_id"]):
                    db.bookings.update_one(
                        {"_id": booking["_id"], "status": "EXPIRING"},
                        {"$set": {"status": "PAYMENT_REVIEW", "updatedAt": now,
                                   "paymentReviewReason": "Payment was being processed during hold expiration."}},
                    )
                    continue
                expired = db.bookings.update_one(
                    {"_id": booking["_id"], "status": "EXPIRING"},
                    {"$set": {"status": "EXPIRED", "expiredAt": now, "updatedAt": now}},
                )
                if expired.modified_count == 1:
                    _restore_promotion_usage(db, booking)
            elif status == "EXPIRING":
                # Recover a worker that crashed after claiming the Booking but before
                # finishing expiration and releasing its seats.
                if _has_inflight_or_paid_payment(db, booking["_id"]):
                    db.bookings.update_one(
                        {"_id": booking["_id"], "status": "EXPIRING"},
                        {"$set": {"status": "PAYMENT_REVIEW", "updatedAt": now,
                                   "paymentReviewReason": "Payment was processing during hold expiration."}},
                    )
                    continue
                db.payments.update_many(
                    {"bookingId": booking["_id"], "orderType": "BUS", "status": "PENDING"},
                    {"$set": {"status": "EXPIRED", "expiredAt": now, "updatedAt": now,
                               "failureReason": "Seat hold expired before payment confirmation."}},
                )
                expired = db.bookings.update_one(
                    {"_id": booking["_id"], "status": "EXPIRING"},
                    {"$set": {"status": "EXPIRED", "expiredAt": now, "updatedAt": now}},
                )
                if expired.modified_count == 1:
                    _restore_promotion_usage(db, booking)
            elif status == "CANCELLING":
                if _has_inflight_or_paid_payment(db, booking["_id"]):
                    db.bookings.update_one(
                        {"_id": booking["_id"], "status": "CANCELLING"},
                        {"$set": {"status": "PAYMENT_REVIEW", "updatedAt": now,
                                  "paymentReviewReason": "Payment arrived while cancellation was in progress."}},
                    )
                    continue
                db.payments.update_many(
                    {"bookingId": booking["_id"], "orderType": "BUS", "status": "PENDING"},
                    {"$set": {"status": "CANCELLED", "cancelledAt": now, "updatedAt": now}},
                )
                cancelled = db.bookings.update_one(
                    {"_id": booking["_id"], "status": "CANCELLING"},
                    {"$set": {"status": "CANCELLED", "cancelledAt": now, "updatedAt": now}},
                )
                if cancelled.modified_count == 1:
                    _restore_promotion_usage(db, booking)
            elif status in {"EXPIRED", "CANCELLED"}:
                # Retry cleanup for a prior interrupted expiration/cancellation.
                if _has_inflight_or_paid_payment(db, booking["_id"]):
                    continue
            else:
                continue

            db.seats.update_many(
                {"holdId": hold_id, "status": "HELD"},
                {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}},
            )
            db.seat_holds.update_one(
                {"_id": hold_id, "status": {"$in": ["ACTIVE", "CHECKOUT"]}},
                {"$set": {"status": "EXPIRED", "updatedAt": now}},
            )

    # A stale seat can reference a Hold document that has already been deleted by
    # the old TTL index. Reconcile using the Booking's exact holdId and seatIds.
    orphan_query = {"status": "HELD", "heldUntil": {"$lte": now}}
    if trip_id:
        orphan_query["tripId"] = trip_id
    for seat in db.seats.find(orphan_query, {"_id": 1, "holdId": 1, "tripId": 1}):
        hold_id = seat.get("holdId")
        if not hold_id:
            continue
        booking = db.bookings.find_one({"holdId": hold_id, "orderType": "BUS"})
        if booking and (booking.get("status") in {"PAID", "COMPLETED", "TICKET_ISSUED", "PAYMENT_PROCESSING", "PAYMENT_REVIEW"}
                        or _has_inflight_or_paid_payment(db, booking["_id"])):
            continue
        if booking and booking.get("status") == "EXPIRING":
            if _has_inflight_or_paid_payment(db, booking["_id"]):
                db.bookings.update_one(
                    {"_id": booking["_id"], "status": "EXPIRING"},
                    {"$set": {"status": "PAYMENT_REVIEW", "updatedAt": now,
                              "paymentReviewReason": "Payment was processing during hold expiration."}},
                )
                continue
            db.payments.update_many(
                {"bookingId": booking["_id"], "orderType": "BUS", "status": "PENDING"},
                {"$set": {"status": "EXPIRED", "expiredAt": now, "updatedAt": now,
                          "failureReason": "Seat hold expired before payment confirmation."}},
            )
            expired = db.bookings.update_one(
                {"_id": booking["_id"], "status": "EXPIRING"},
                {"$set": {"status": "EXPIRED", "expiredAt": now, "updatedAt": now}},
            )
            if expired.modified_count != 1:
                continue
            _restore_promotion_usage(db, booking)
        elif booking and booking.get("status") == "PENDING_PAYMENT":
            claimed = db.bookings.update_one(
                {"_id": booking["_id"], "status": "PENDING_PAYMENT"},
                {"$set": {"status": "EXPIRED", "expiredAt": now, "updatedAt": now}},
            )
            if claimed.modified_count != 1:
                continue
            db.payments.update_many(
                {"bookingId": booking["_id"], "orderType": "BUS", "status": "PENDING"},
                {"$set": {"status": "EXPIRED", "expiredAt": now, "updatedAt": now,
                           "failureReason": "Seat hold expired before payment confirmation."}},
            )
            _restore_promotion_usage(db, booking)
        db.seats.update_one(
            {"_id": seat["_id"], "status": "HELD", "holdId": hold_id, "heldUntil": {"$lte": now}},
            {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}},
        )


def trip_available_count(db, trip_id, *, release=True):
    if release:
        release_expired_seats(db, trip_id)
        return db.seats.count_documents({"tripId": trip_id, "status": "AVAILABLE"})
    now = now_utc()
    return db.seats.count_documents({
        "tripId": trip_id,
        "$or": [
            {"status": "AVAILABLE"},
            {"status": "HELD", "heldUntil": {"$lte": now}},
        ],
    })


def issue_tickets(db, booking, now=None):
    """Idempotently upsert exactly one issued ticket per booking passenger seat.

    Requires the unique partial index created by scripts/migrate_bus_integrity.py.
    """
    now = now or now_utc()
    tickets = []
    for passenger in booking.get("passengers", []):
        seat_id = str(passenger.get("seatId") or "")
        if not seat_id:
            raise ValueError("Passenger is missing seatId; ticket cannot be issued.")
        ticket = {
            "_id": str(uuid4()),
            "ticketCode": f"TM-{now.strftime('%y%m%d')}-{secrets.token_hex(3).upper()}",
            "bookingId": booking["_id"],
            "bookingCode": booking["bookingCode"],
            "userId": booking["userId"],
            "tripId": booking["tripId"],
            "passenger": passenger,
            "seatId": seat_id,
            "seatNumber": passenger.get("seatNumber"),
            "qrPayload": secrets.token_urlsafe(24),
            "status": "ISSUED",
            "issuedAt": now,
            "createdAt": now,
        }
        try:
            db.tickets.update_one(
                {"bookingId": booking["_id"], "seatId": seat_id},
                {"$setOnInsert": ticket},
                upsert=True,
            )
        except DuplicateKeyError:
            # Another callback inserted this ticket at the same time.
            pass
        saved = db.tickets.find_one({"bookingId": booking["_id"], "seatId": seat_id})
        if not saved:
            raise RuntimeError(f"Could not confirm ticket for seat {seat_id}.")
        tickets.append(saved)
    return tickets


def _infer_refund_type(db, refund):
    explicit = str(refund.get("refundType") or "").upper()
    if explicit in {REFUND_TYPE_PAYMENT_ONLY, REFUND_TYPE_BOOKING_CANCELLATION}:
        return explicit
    booking = db.bookings.find_one({"_id": refund.get("bookingId"), "orderType": "BUS"}) if refund.get("bookingId") else None
    owner = (booking or {}).get("settlementPaymentId")
    if owner and refund.get("paymentId") and owner != refund.get("paymentId"):
        return REFUND_TYPE_PAYMENT_ONLY
    return REFUND_TYPE_BOOKING_CANCELLATION


def _ensure_refund_record(db, payment, booking, now, reason, refund_type):
    """Create a missing refund or reopen a rejected payment-only review. Safe to repeat."""
    existing = db.refunds.find_one({"paymentId": payment["_id"], "orderType": "BUS"})
    if existing:
        updates = {"updatedAt": now}
        if not existing.get("refundType"):
            updates["refundType"] = refund_type
        if existing.get("status") in {"REJECTED", "REFUNDED"} and refund_type == REFUND_TYPE_PAYMENT_ONLY:
            updates.update({
                "status": "PENDING_REVIEW",
                "reason": reason,
                "refundType": REFUND_TYPE_PAYMENT_ONLY,
                "reopenedAt": now,
                "processedAt": None,
            })
        db.refunds.update_one({"_id": existing["_id"]}, {"$set": updates})
        return db.refunds.find_one({"_id": existing["_id"]})
    refund_id = str(uuid4())
    try:
        db.refunds.update_one(
            {"paymentId": payment["_id"], "orderType": "BUS"},
            {"$setOnInsert": {
                "_id": refund_id,
                "orderType": "BUS",
                "refundType": refund_type,
                "bookingId": booking["_id"],
                "bookingCode": booking.get("bookingCode"),
                "paymentId": payment["_id"],
                "userId": payment.get("userId", booking.get("userId")),
                "requestedAmount": int(payment.get("amount", booking.get("finalAmount", 0)) or 0),
                "reason": reason,
                "status": "PENDING_REVIEW",
                "createdAt": now,
                "processedAt": None,
                "originalBookingStatus": booking.get("status"),
            }, "$set": {"updatedAt": now}},
            upsert=True,
        )
    except DuplicateKeyError:
        logger.info("Refund for payment %s already exists.", payment.get("_id"))
    return db.refunds.find_one({"paymentId": payment["_id"], "orderType": "BUS"})


def _create_refund_review(db, payment, booking, now, reason):
    return _ensure_refund_record(db, payment, booking, now, reason, REFUND_TYPE_PAYMENT_ONLY)


def _mark_payment_refund_required(db, payment, booking, now, reason, update_booking=True):
    db.payments.update_one(
        {"_id": payment["_id"], "status": {"$nin": ["REFUNDED"]}},
        {"$set": {
            "status": "SUCCEEDED_REFUND_REQUIRED",
            "paidAt": payment.get("paidAt") or now,
            "refundRequired": True,
            "updatedAt": now,
            "settlementLockUntil": None,
            "settlementLastError": reason,
        }, "$unset": {"settlementLockToken": ""}},
    )
    if update_booking:
        db.bookings.update_one(
            {"_id": booking["_id"], "status": {"$in": [
                "PENDING_PAYMENT", "PAYMENT_PROCESSING", "EXPIRING", "EXPIRED",
                "CANCELLED", "CANCELLATION_REQUESTED",
            ]}},
            {"$set": {"status": "PAYMENT_REVIEW", "updatedAt": now, "paymentReviewReason": reason}},
        )
    _create_refund_review(db, payment, booking, now, reason)


def settle_bus_payment(db, payment, paid_at=None, source="VNPAY"):
    """Shared, retry-safe settlement routine for VNPay and trusted DEMO callbacks."""
    now = now_utc()
    source = str(source or payment.get("provider", "")).upper()
    if source not in {"VNPAY", "DEMO"} or payment.get("provider") != source:
        return "INVALID_PROVIDER"
    paid_at = utc_datetime(paid_at) or now
    payment = dict(payment)
    payment["paidAt"] = payment.get("paidAt") or paid_at

    booking = db.bookings.find_one({"_id": payment.get("bookingId"), "orderType": "BUS"})
    if not booking:
        return "ORDER_NOT_FOUND"

    if payment.get("status") in {"SUCCEEDED_REFUND_REQUIRED", "REFUNDED"}:
        if payment.get("status") == "SUCCEEDED_REFUND_REQUIRED":
            _ensure_refund_record(
                db, payment, booking, now,
                payment.get("settlementLastError") or "Recovered refund for a payment that requires review.",
                REFUND_TYPE_PAYMENT_ONLY,
            )
            return "REFUND_REVIEW"
        return "REFUNDED"

    # A booking may have multiple historical attempts. If another attempt has already
    # collected money, a later successful callback for this attempt must be refunded,
    # not issued as a second set of tickets.
    other_success = db.payments.find_one({
        "bookingId": booking["_id"], "orderType": "BUS",
        "_id": {"$ne": payment["_id"]}, "status": "SUCCEEDED",
    })
    if other_success:
        owner = booking.get("settlementPaymentId")
        if owner == payment["_id"]:
            # This callback belongs to the primary successful attempt. Mark the other
            # captured attempt for refund and allow this primary settlement to finish.
            reason = f"Duplicate successful payment attempt ({other_success.get('transactionCode')}) must be refunded."
            _mark_payment_refund_required(db, other_success, booking, now, reason, update_booking=False)
        else:
            reason = f"A different payment attempt ({other_success.get('transactionCode')}) already settled this booking."
            if source == "VNPAY":
                _mark_payment_refund_required(db, payment, booking, now, reason, update_booking=False)
                return "REFUND_REVIEW"
            db.payments.update_one({"_id": payment["_id"], "status": {"$in": ["PENDING", "PROCESSING"]}},
                                   {"$set": {"status": "FAILED", "failureReason": reason, "updatedAt": now}})
            return "FAILED"

    # Payment PROCESSING has an expiring lease. A duplicate callback returns PROCESSING;
    # a callback after a crashed worker can acquire the lease after it expires.
    lock_token = str(uuid4())
    lease_until = now + timedelta(seconds=SETTLEMENT_LEASE_SECONDS)
    # DEMO never moves real money, so a cancelled, failed, or expired attempt must
    # stay closed. VNPay may still confirm a late capture after those states.
    expired_lease = {"$or": [
        {"settlementLockUntil": {"$exists": False}},
        {"settlementLockUntil": None},
        {"settlementLockUntil": {"$lte": now}},
    ]}
    if source == "DEMO":
        claimable = {"$or": [
            {"status": {"$in": ["PENDING", "SUCCEEDED"]}},
            {"status": "PROCESSING", **expired_lease},
        ]}
    else:
        claimable = {"$or": [
            {"status": {"$in": ["PENDING", "EXPIRED", "FAILED", "CANCELLED", "SUCCEEDED"]}},
            {"status": "PROCESSING", **expired_lease},
        ]}
    claim = db.payments.find_one_and_update(
        {"_id": payment["_id"], **claimable},
        {"$set": {
            "status": "PROCESSING",
            "settlementLockToken": lock_token,
            "settlementLockUntil": lease_until,
            "settlementStartedAt": payment.get("settlementStartedAt") or now,
            "settlementSource": source,
            "updatedAt": now,
        }},
        return_document=ReturnDocument.AFTER,
    )
    if not claim:
        latest = db.payments.find_one({"_id": payment["_id"]}) or payment
        if latest.get("status") == "SUCCEEDED":
            # Recover tickets if a previous worker stopped after marking the payment.
            latest_booking = db.bookings.find_one({"_id": booking["_id"]}) or booking
            if latest_booking.get("status") in {"PAID", "COMPLETED", "TICKET_ISSUED"}:
                issue_tickets(db, latest_booking, now)
                count = db.tickets.count_documents({"bookingId": booking["_id"], "status": "ISSUED"})
                return "SUCCEEDED" if count == len(latest_booking.get("passengers", [])) else "PROCESSING"
        if latest.get("status") == "SUCCEEDED_REFUND_REQUIRED":
            _ensure_refund_record(
                db, latest, booking, now,
                latest.get("settlementLastError") or "Recovered refund for a payment that requires review.",
                REFUND_TYPE_PAYMENT_ONLY,
            )
            return "REFUND_REVIEW"
        if latest.get("status") == "REFUNDED":
            return "REFUNDED"
        if latest.get("status") in {"CANCELLED", "FAILED", "EXPIRED"}:
            return latest.get("status")
        return "PROCESSING"

    booking = db.bookings.find_one({"_id": booking["_id"]}) or booking
    booking_status = booking.get("status")

    # If an earlier settlement already converted seats/booking, finish ticket creation.
    # Only the payment attempt recorded as settlement owner may complete that booking.
    if booking_status in {"PAID", "COMPLETED", "TICKET_ISSUED"}:
        owner = booking.get("settlementPaymentId")
        if owner and owner != payment["_id"]:
            reason = "A different payment attempt already paid this booking; this successful charge requires a refund."
            if source == "VNPAY":
                _mark_payment_refund_required(db, claim, booking, now, reason, update_booking=False)
                return "REFUND_REVIEW"
            db.payments.update_one({"_id": payment["_id"], "settlementLockToken": lock_token},
                                   {"$set": {"status": "FAILED", "failureReason": reason, "updatedAt": now},
                                    "$unset": {"settlementLockToken": "", "settlementLockUntil": ""}})
            return "FAILED"
        try:
            issue_tickets(db, booking, now)
            expected = len(booking.get("passengers", []))
            actual = db.tickets.count_documents({"bookingId": booking["_id"], "status": "ISSUED"})
            if actual != expected:
                raise RuntimeError(f"Ticket count mismatch: expected {expected}, got {actual}.")
            db.payments.update_one({"_id": payment["_id"], "settlementLockToken": lock_token}, {"$set": {
                "status": "SUCCEEDED", "paidAt": payment.get("paidAt") or paid_at,
                "refundRequired": False, "updatedAt": now,
            }, "$unset": {"settlementLockToken": "", "settlementLockUntil": "", "settlementLastError": ""}})
            return "SUCCEEDED"
        except Exception as exc:
            db.payments.update_one({"_id": payment["_id"], "settlementLockToken": lock_token}, {"$set": {
                "status": "PROCESSING", "settlementLastError": str(exc),
                "settlementLockUntil": now, "updatedAt": now,
            }})
            return "PROCESSING"

    # Claim the booking. Cancellation/expiration can win this compare-and-set; in that
    # case a genuine VNPAY capture is never converted into a ticket for an invalid order.
    if booking_status == "PENDING_PAYMENT":
        changed = db.bookings.update_one(
            {"_id": booking["_id"], "status": "PENDING_PAYMENT"},
            {"$set": {"status": "PAYMENT_PROCESSING", "paymentProcessingAt": now,
                      "settlementPaymentId": payment["_id"], "updatedAt": now}},
        )
        if changed.modified_count != 1:
            booking = db.bookings.find_one({"_id": booking["_id"]}) or booking
            booking_status = booking.get("status")
        else:
            booking_status = "PAYMENT_PROCESSING"
            booking["settlementPaymentId"] = payment["_id"]
    if booking_status == "PAYMENT_PROCESSING":
        owner = booking.get("settlementPaymentId")
        if owner and owner != payment["_id"]:
            reason = "Another payment attempt is already settling this booking; this successful charge requires a refund."
            if source == "VNPAY":
                _mark_payment_refund_required(db, claim, booking, now, reason, update_booking=False)
                return "REFUND_REVIEW"
            db.payments.update_one({"_id": payment["_id"], "settlementLockToken": lock_token},
                                   {"$set": {"status": "FAILED", "failureReason": reason, "updatedAt": now},
                                    "$unset": {"settlementLockToken": "", "settlementLockUntil": ""}})
            return "FAILED"
        if not owner:
            assigned = db.bookings.update_one(
                {"_id": booking["_id"], "status": "PAYMENT_PROCESSING",
                 "$or": [{"settlementPaymentId": {"$exists": False}}, {"settlementPaymentId": None}]},
                {"$set": {"settlementPaymentId": payment["_id"], "updatedAt": now}},
            )
            if assigned.modified_count != 1:
                latest_booking = db.bookings.find_one({"_id": booking["_id"]}) or booking
                if latest_booking.get("settlementPaymentId") != payment["_id"]:
                    reason = "Another payment attempt owns the active settlement for this booking."
                    if source == "VNPAY":
                        _mark_payment_refund_required(db, claim, latest_booking, now, reason, update_booking=False)
                        return "REFUND_REVIEW"
                    db.payments.update_one({"_id": payment["_id"], "settlementLockToken": lock_token},
                                           {"$set": {"status": "FAILED", "failureReason": reason, "updatedAt": now},
                                            "$unset": {"settlementLockToken": "", "settlementLockUntil": ""}})
                    return "FAILED"
    if booking_status != "PAYMENT_PROCESSING":
        reason = f"Payment confirmed but booking is {booking_status}; seats cannot be safely issued."
        if source == "VNPAY":
            _mark_payment_refund_required(db, claim, booking, now, reason)
            return "REFUND_REVIEW"
        db.payments.update_one({"_id": payment["_id"], "settlementLockToken": lock_token}, {"$set": {
            "status": "EXPIRED" if booking_status in {"EXPIRED", "EXPIRING"} else "FAILED",
            "failureReason": reason, "updatedAt": now,
        }, "$unset": {"settlementLockToken": "", "settlementLockUntil": ""}})
        return "EXPIRED" if booking_status in {"EXPIRED", "EXPIRING"} else "FAILED"

    hold = db.seat_holds.find_one({"_id": booking.get("holdId")})
    booking_seats = [str(x) for x in booking.get("seatIds", [])]
    hold_seats = [str(x) for x in (hold or {}).get("seatIds", [])]
    hold_expiry = utc_datetime((hold or {}).get("expiresAt") or booking.get("holdExpiresAt"))
    paid_before_expiry = bool(hold_expiry and paid_at <= hold_expiry)
    # The old TTL index may already have deleted an expired Hold document. If the
    # Hold is missing but every exact seat still carries this booking's holdId, the
    # booking snapshot is sufficient to safely reconstruct the Hold and continue.
    hold_record_usable = (
        hold is None
        or hold.get("status") in {"CHECKOUT", "CONVERTED"}
    )
    effective_hold_seats = hold_seats if hold else booking_seats
    hold_usable = bool(
        booking.get("holdId")
        and hold_record_usable
        and effective_hold_seats
        and set(effective_hold_seats) == set(booking_seats)
        and paid_before_expiry
    )

    seats = list(db.seats.find({"_id": {"$in": booking_seats}, "tripId": booking.get("tripId")})) if booking_seats else []
    seats_by_id = {str(x.get("_id")): x for x in seats}
    seats_ready = len(booking_seats) > 0 and len(seats_by_id) == len(booking_seats)
    if seats_ready:
        for seat_id in booking_seats:
            seat = seats_by_id.get(seat_id) or {}
            is_held_by_this_order = seat.get("status") == "HELD" and seat.get("holdId") == booking.get("holdId")
            is_already_booked_by_this_order = seat.get("status") == "BOOKED" and seat.get("bookingCode") == booking.get("bookingCode")
            if not (is_held_by_this_order or is_already_booked_by_this_order):
                seats_ready = False
                break

    if not hold_usable or not seats_ready:
        reason = "VNPay payment succeeded but the hold expired or one or more seats are no longer owned by this booking."
        if source == "VNPAY":
            _mark_payment_refund_required(db, claim, booking, now, reason)
            # Release only seats still held by this specific expired Hold. Never free BOOKED seats.
            db.seats.update_many(
                {"holdId": booking.get("holdId"), "status": "HELD"},
                {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}},
            )
            return "REFUND_REVIEW"
        db.bookings.update_one({"_id": booking["_id"], "status": "PAYMENT_PROCESSING"}, {"$set": {
            "status": "EXPIRED", "expiredAt": now, "updatedAt": now,
        }})
        db.payments.update_one({"_id": payment["_id"], "settlementLockToken": lock_token}, {"$set": {
            "status": "EXPIRED", "expiredAt": now, "failureReason": reason, "updatedAt": now,
        }, "$unset": {"settlementLockToken": "", "settlementLockUntil": ""}})
        db.seats.update_many(
            {"holdId": booking.get("holdId"), "status": "HELD"},
            {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}},
        )
        db.seat_holds.update_one({"_id": booking.get("holdId"), "status": {"$in": ["ACTIVE", "CHECKOUT"]}}, {"$set": {"status": "EXPIRED", "updatedAt": now}})
        return "EXPIRED"

    try:
        # Convert only seats still owned by this Hold; already converted seats are
        # accepted only when their bookingCode matches this booking.
        db.seats.update_many(
            {"_id": {"$in": booking_seats}, "tripId": booking.get("tripId"),
             "holdId": booking.get("holdId"), "status": "HELD"},
            {"$set": {"status": "BOOKED", "holdId": None, "heldUntil": None,
                      "bookingCode": booking.get("bookingCode"), "bookedAt": now}},
        )
        booked_count = db.seats.count_documents({
            "_id": {"$in": booking_seats}, "tripId": booking.get("tripId"),
            "status": "BOOKED", "bookingCode": booking.get("bookingCode"),
        })
        if booked_count != len(booking_seats):
            raise RuntimeError("Not all booking seats could be converted to BOOKED.")

        db.seat_holds.update_one(
            {"_id": booking.get("holdId")},
            {
                "$set": {"status": "CONVERTED", "convertedAt": now, "updatedAt": now},
                "$setOnInsert": {
                    "tripId": booking.get("tripId"),
                    "seatIds": booking_seats,
                    "expiresAt": booking.get("holdExpiresAt"),
                    "createdAt": booking.get("createdAt", now),
                    "reconstructedFromBooking": True,
                },
            },
            upsert=True,
        )
        db.bookings.update_one(
            {"_id": booking["_id"], "status": "PAYMENT_PROCESSING"},
            {"$set": {"status": "PAID", "paidAt": paid_at, "updatedAt": now}},
        )
        refreshed = db.bookings.find_one({"_id": booking["_id"]}) or booking
        issue_tickets(db, refreshed, now)
        expected = len(refreshed.get("passengers", []))
        actual = db.tickets.count_documents({"bookingId": booking["_id"], "status": "ISSUED"})
        if actual != expected:
            raise RuntimeError(f"Ticket count mismatch: expected {expected}, got {actual}.")
        updated = db.payments.update_one(
            {"_id": payment["_id"], "settlementLockToken": lock_token},
            {"$set": {
                "status": "SUCCEEDED", "paidAt": payment.get("paidAt") or paid_at,
                "refundRequired": False, "updatedAt": now,
            }, "$unset": {"settlementLockToken": "", "settlementLockUntil": "", "settlementLastError": ""}},
        )
        if updated.modified_count != 1:
            latest = db.payments.find_one({"_id": payment["_id"]}) or {}
            return "SUCCEEDED" if latest.get("status") == "SUCCEEDED" else "PROCESSING"
        return "SUCCEEDED"
    except Exception as exc:
        # Leave the payment PROCESSING with an immediately-expired lease. A repeated
        # VNPay IPN/return can resume and finish the remaining idempotent operations.
        db.payments.update_one(
            {"_id": payment["_id"], "settlementLockToken": lock_token},
            {"$set": {"status": "PROCESSING", "settlementLastError": str(exc),
                      "settlementLockUntil": now, "updatedAt": now}},
        )
        logger.exception("Bus settlement interrupted for payment %s", payment.get("_id"))
        return "PROCESSING"


def reconcile_stuck_settlements(db, trip_id=None, booking_id=None, limit=20):
    """Resume payments whose settlement lease expired and recreate missing refunds.

    Safe to call from a cron job, an admin request, or while reading one booking.
    """
    now = now_utc()
    results = []
    query = {
        "orderType": "BUS",
        "status": "PROCESSING",
        "$or": [
            {"settlementLockUntil": {"$lte": now}},
            {"settlementLockUntil": None},
            {"settlementLockUntil": {"$exists": False}},
        ],
    }
    if booking_id:
        query["bookingId"] = booking_id
    elif trip_id:
        booking_ids = [
            row["_id"] for row in db.bookings.find(
                {"tripId": trip_id, "orderType": "BUS", "status": "PAYMENT_PROCESSING"},
                {"_id": 1},
            )
        ]
        query = {"bookingId": {"$in": booking_ids}, **query} if booking_ids else None
    if query:
        for payment in db.payments.find(query).limit(limit):
            source = str(payment.get("settlementSource") or payment.get("provider") or "").upper()
            if source not in {"VNPAY", "DEMO"}:
                continue
            try:
                status = settle_bus_payment(db, payment, paid_at=payment.get("paidAt"), source=source)
            except PyMongoError:
                logger.exception("Could not resume settlement for payment %s", payment.get("_id"))
                status = "PROCESSING"
            results.append({"paymentId": str(payment.get("_id")), "status": status})

    refund_query = {"orderType": "BUS", "status": "SUCCEEDED_REFUND_REQUIRED"}
    if booking_id:
        refund_query["bookingId"] = booking_id
    for payment in db.payments.find(refund_query).limit(limit):
        if db.refunds.find_one({"paymentId": payment["_id"], "orderType": "BUS"}):
            continue
        booking = db.bookings.find_one({"_id": payment.get("bookingId"), "orderType": "BUS"})
        if not booking:
            continue
        _ensure_refund_record(
            db, payment, booking, now,
            payment.get("settlementLastError") or "Recovered missing refund.",
            REFUND_TYPE_PAYMENT_ONLY,
        )
        results.append({"paymentId": str(payment.get("_id")), "status": "REFUND_RECOVERED"})
    return results


def issue_refund_for_late_payment(db, payment, booking, now, reason):
    _mark_payment_refund_required(db, payment, booking, now, reason)
    return "REFUND_REVIEW"


# --------------------------- VNPay integration ---------------------------
def vnpay_config():
    return {
        "tmn_code": os.getenv("VNPAY_TMN_CODE", "").strip(),
        "hash_secret": os.getenv("VNPAY_HASH_SECRET", "").strip(),
        "payment_url": os.getenv("VNPAY_PAYMENT_URL", VNPAY_DEFAULT_URL).strip(),
        "return_url": os.getenv("VNPAY_RETURN_URL", "http://127.0.0.1:5000/api/bus/payments/vnpay/return").strip(),
        "frontend_url": os.getenv("VNPAY_FRONTEND_URL", "http://localhost:5175").rstrip("/"),
        "enabled": os.getenv("VNPAY_ENABLED", "false").strip().lower() == "true",
    }


def vnpay_query_string(params):
    return urlencode(sorted((str(k), str(v)) for k, v in params.items() if v is not None))


def vnpay_hash(params, secret):
    query = vnpay_query_string(params)
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha512).hexdigest()


def build_vnpay_payment_url(payment, booking, hold, client_ip):
    cfg = vnpay_config()
    missing = [name for name, value in (
        ("VNPAY_TMN_CODE", cfg["tmn_code"]),
        ("VNPAY_HASH_SECRET", cfg["hash_secret"]),
        ("VNPAY_RETURN_URL", cfg["return_url"]),
    ) if not value]
    if not cfg["enabled"] or missing:
        raise RuntimeError("VNPay chưa được cấu hình. Kiểm tra VNPAY_ENABLED, VNPAY_TMN_CODE và VNPAY_HASH_SECRET.")
    if not cfg["payment_url"].startswith("https://"):
        raise RuntimeError("VNPAY_PAYMENT_URL phải sử dụng HTTPS.")
    if not _vnpay_url_allowed(cfg["return_url"]):
        raise RuntimeError("VNPAY_RETURN_URL phải dùng HTTPS. Localhost chỉ được phép ngoài môi trường production.")
    expiry = utc_datetime((hold or {}).get("expiresAt"))
    if not expiry or expiry <= now_utc():
        raise RuntimeError("Thời gian giữ chỗ đã hết. Vui lòng chọn chỗ lại.")
    amount = int(payment.get("amount", 0))
    if amount <= 0:
        raise RuntimeError("Số tiền thanh toán không hợp lệ.")
    ip = str(client_ip or "127.0.0.1").split(",")[0].strip()
    if ip in {"::1", "localhost", ""} or len(ip) > 45:
        ip = "127.0.0.1"
    now_vn = now_utc().astimezone(VN_TIMEZONE)
    params = {
        "vnp_Version": "2.1.0",
        "vnp_Command": "pay",
        "vnp_TmnCode": cfg["tmn_code"],
        "vnp_Amount": str(amount * 100),
        "vnp_CurrCode": "VND",
        "vnp_TxnRef": payment["transactionCode"],
        "vnp_OrderInfo": f"Thanh toan don dat ve {booking['bookingCode']}",
        "vnp_OrderType": "other",
        "vnp_Locale": "vn",
        "vnp_ReturnUrl": cfg["return_url"],
        "vnp_IpAddr": ip,
        "vnp_CreateDate": now_vn.strftime("%Y%m%d%H%M%S"),
        "vnp_ExpireDate": expiry.astimezone(VN_TIMEZONE).strftime("%Y%m%d%H%M%S"),
    }
    signature = vnpay_hash(params, cfg["hash_secret"])
    return f"{cfg['payment_url']}?{vnpay_query_string(params)}&vnp_SecureHash={signature}"


def verify_vnpay_query(args):
    cfg = vnpay_config()
    if not cfg["hash_secret"]:
        return False, {}, "VNPay chưa được cấu hình khóa bí mật."
    values = {str(k): str(v) for k, v in args.items()}
    supplied = values.pop("vnp_SecureHash", "").lower()
    values.pop("vnp_SecureHashType", None)
    if not supplied:
        return False, values, "Thiếu chữ ký VNPay."
    expected = vnpay_hash(values, cfg["hash_secret"]).lower()
    return hmac.compare_digest(expected, supplied), values, "Chữ ký không hợp lệ."


def vnpay_frontend_redirect(booking_code=None, payment_status="failed"):
    base = vnpay_config()["frontend_url"] or "http://localhost:5175"
    target = f"{base}/bus/bookings/{quote(str(booking_code), safe='')}" if booking_code else f"{base}/bus/search"
    return f"{target}?payment={quote(payment_status, safe='')}"


def set_vnpay_response_fields(db, payment, params):
    fields = {
        "vnpayResponseCode": params.get("vnp_ResponseCode"),
        "vnpayTransactionStatus": params.get("vnp_TransactionStatus"),
        "vnpayTransactionNo": params.get("vnp_TransactionNo"),
        "vnpayBankCode": params.get("vnp_BankCode"),
        "vnpayCardType": params.get("vnp_CardType"),
        "vnpayPayDate": params.get("vnp_PayDate"),
        "vnpayTmnCode": params.get("vnp_TmnCode"),
        "vnpayCurrency": params.get("vnp_CurrCode"),
        "updatedAt": now_utc(),
    }
    db.payments.update_one({"_id": payment["_id"]}, {"$set": fields})


def apply_vnpay_result(db, payment, params):
    """Validate callback identity/amount/currency before changing payment state."""
    cfg = vnpay_config()
    expected_ref = str(payment.get("vnpTxnRef") or payment.get("transactionCode") or "")
    if str(params.get("vnp_TxnRef", "")) != expected_ref:
        return "INVALID_REFERENCE"
    if not cfg["tmn_code"] or str(params.get("vnp_TmnCode", "")) != cfg["tmn_code"]:
        return "INVALID_MERCHANT"
    if str(params.get("vnp_CurrCode", "VND")).upper() != str(payment.get("currency", "VND")).upper():
        return "INVALID_CURRENCY"
    try:
        received_amount = int(params.get("vnp_Amount", "0"))
    except (TypeError, ValueError):
        received_amount = -1
    if received_amount != int(payment.get("amount", 0)) * 100:
        return "INVALID_AMOUNT"
    booking = db.bookings.find_one({"_id": payment.get("bookingId"), "orderType": "BUS"})
    if not booking:
        return "ORDER_NOT_FOUND"
    try:
        if int(payment.get("amount", -1)) != int(booking.get("finalAmount", -2)):
            return "INVALID_AMOUNT"
    except (TypeError, ValueError):
        return "INVALID_AMOUNT"

    code = str(params.get("vnp_ResponseCode", ""))
    txn_status = str(params.get("vnp_TransactionStatus", ""))
    set_vnpay_response_fields(db, payment, params)
    if code == "00" and txn_status == "00":
        pay_date = parse_vnpay_pay_date(params.get("vnp_PayDate"))
        result = settle_bus_payment(db, payment, paid_at=pay_date, source="VNPAY")
        return result

    now = now_utc()
    latest = db.payments.find_one({"_id": payment["_id"]}) or payment
    if latest.get("status") in {"SUCCEEDED", "SUCCEEDED_REFUND_REQUIRED", "PROCESSING"}:
        return "SUCCEEDED" if latest.get("status") == "SUCCEEDED" else (
            "REFUND_REVIEW" if latest.get("status") == "SUCCEEDED_REFUND_REQUIRED" else "PROCESSING"
        )
    db.payments.update_one(
        {"_id": payment["_id"], "status": "PENDING"},
        {"$set": {"status": "FAILED", "updatedAt": now,
                  "failureReason": f"VNPay response {code}/{txn_status}"}},
    )
    latest = db.payments.find_one({"_id": payment["_id"]}) or {}
    if latest.get("status") == "PROCESSING":
        return "PROCESSING"
    if latest.get("status") == "SUCCEEDED":
        return "SUCCEEDED"
    return "FAILED"


# -------------------------------- Routes ---------------------------------
@bus_bp.get("/health")
def bus_health():
    try:
        db = get_db()
        return jsonify({"success": True, "module": "bus-booking", "database": db.name}), 200
    except Exception:
        return json_error("Không thể khởi tạo module đặt vé xe.", 503)


@bus_bp.get("/locations")
def bus_locations():
    db = get_db()
    query = request.args.get("q", "").strip()[:100]
    limit = min(max(request.args.get("limit", 8, type=int), 1), 20)
    if not query:
        criteria = {"$or": [
            {"transport": "BUS"},
            {"transport": {"$exists": False}, "type": {"$in": sorted(BUS_LOCATION_TYPES)}},
        ]}
        items = list(db.locations.find(criteria).sort([("city", ASCENDING), ("name", ASCENDING)]).limit(limit))
    else:
        _matches, _codes, metadata, _code_match = resolve_locations(db, query)
        items = [x["location"] for x in metadata]
        if not items:
            qnorm = norm(query)
            for doc in db.locations.find({}).limit(1000):
                if not is_bus_location(doc):
                    continue
                fields = [doc.get("name", ""), doc.get("city", ""), doc.get("code", ""), *(doc.get("aliases", []) or [])]
                if any(qnorm in norm(v) for v in fields if v):
                    items.append(doc)
        seen, unique = set(), []
        for doc in items:
            if not is_bus_location(doc):
                continue
            key = str(doc.get("code", doc.get("_id")))
            if key not in seen:
                seen.add(key)
                unique.append(doc)
        items = unique[:limit]
    return jsonify({"success": True, "items": [public_location(x) for x in items]})


@bus_bp.get("/trips")
def search_bus_trips():
    db = get_db()
    destination = request.args.get("destination", "").strip()
    destination_code = request.args.get("destinationCode", "").strip()
    travel_date = request.args.get("date", "").strip()
    if not destination and not destination_code:
        return json_error("Vui lòng nhập địa điểm muốn đến.", 400)
    try:
        date.fromisoformat(travel_date)
    except ValueError:
        return json_error("Ngày đi không hợp lệ. Dùng định dạng YYYY-MM-DD.", 400)
    if travel_date < datetime.now(VN_TIMEZONE).date().isoformat():
        return json_error("Ngày đi không thể nằm trong quá khứ.", 400)

    _locations, destination_codes, _location_meta, code_match = resolve_locations(db, destination, destination_code or None)
    origin_code = request.args.get("originCode", "").strip()
    if not destination_codes:
        qnorm = norm(destination)
        found_codes = []
        for trip in db.trips.find({"transport": "BUS", "departureDate": travel_date}).limit(2000):
            if qnorm and (qnorm in norm(trip.get("destinationName")) or qnorm in norm(trip.get("destinationCity")) or qnorm == norm(trip.get("destinationCode"))):
                found_codes.append(str(trip.get("destinationCode", "")))
        destination_codes = list(dict.fromkeys(x for x in found_codes if x))

    if not destination_codes:
        return jsonify({"success": True, "items": [], "pagination": {"page": 1, "limit": 10, "total": 0, "pages": 0},
                        "message": "Chưa có chuyến phù hợp với địa điểm này. Hãy thử chọn bến xe hoặc địa điểm gần đó."})
    criteria = {"transport": "BUS", "departureDate": travel_date, "status": {"$nin": ["CANCELLED", "CLOSED"]},
                "destinationCode": {"$in": destination_codes}}
    if origin_code:
        criteria["originCode"] = origin_code
    provider_filter = request.args.get("provider", "").strip()
    vehicle_filter = request.args.get("vehicleType", "").strip()
    if provider_filter:
        provider_regex = {"$regex": re.escape(provider_filter), "$options": "i"}
        criteria.setdefault("$and", []).append({"$or": [{"provider": provider_regex}, {"providerName": provider_regex}]})
    if vehicle_filter:
        criteria["vehicleType"] = vehicle_filter

    try:
        matched_count = db.trips.count_documents(criteria)
        trips = list(db.trips.find(criteria).sort([("departureAt", ASCENDING)]).limit(SEARCH_TRIP_CAP))
        search_truncated = matched_count > len(trips)
        enriched = []
        min_price = request.args.get("minPrice", type=int)
        max_price = request.args.get("maxPrice", type=int)
        time_band = request.args.get("time", "")
        searched_at = now_utc()
        for trip in trips:
            departure_at = utc_datetime(trip.get("departureAt"))
            if departure_at and departure_at <= searched_at:
                continue
            trip_id = str(trip.get("_id"))
            available = trip_available_count(db, trip_id, release=False)
            if available <= 0:
                continue
            price = fare_for_trip(db, trip)
            if min_price is not None and price < min_price:
                continue
            if max_price is not None and price > max_price:
                continue
            try:
                departure_hour = int(trip.get("departureHour"))
            except (TypeError, ValueError):
                departure = utc_datetime(trip.get("departureAt"))
                departure_hour = departure.astimezone(VN_TIMEZONE).hour if departure else 0
            if time_band == "morning" and not 5 <= departure_hour < 12:
                continue
            if time_band == "afternoon" and not 12 <= departure_hour < 17:
                continue
            if time_band == "evening" and not 17 <= departure_hour < 21:
                continue
            if time_band == "night" and not (departure_hour >= 21 or departure_hour < 5):
                continue
            dest_code = str(trip.get("destinationCode", ""))
            if dest_code in code_match:
                match_type = code_match[dest_code]
            elif destination_code and dest_code == str(destination_code):
                match_type = "EXACT"
            else:
                match_type = "NEARBY"
            match = {
                "type": match_type,
                "searchedDestination": destination,
                "actualDropoff": trip.get("destinationName", ""),
                "note": (f"Chuyến trả tại {trip.get('destinationName')}; kiểm tra điểm đón/trả với nhà xe trước khi đặt."
                         if match_type == "NEARBY" else "Chuyến phù hợp với địa điểm đã tìm."),
            }
            enriched.append({"trip": trip, "price": price, "available": available, "match": match})
    except PyMongoError:
        return json_error("Không truy vấn được chuyến xe. Kiểm tra kết nối MongoDB.", 503)

    def departure_timestamp(item):
        value = utc_datetime(item["trip"].get("departureAt"))
        return value.timestamp() if value else 0

    sort_by = request.args.get("sort", "recommended")
    if sort_by == "price":
        enriched.sort(key=lambda x: (x["price"], departure_timestamp(x)))
    elif sort_by == "departure":
        enriched.sort(key=departure_timestamp)
    elif sort_by == "duration":
        enriched.sort(key=lambda x: x["trip"].get("durationMinutes", 999999))
    else:
        enriched.sort(key=lambda x: (x["match"]["type"] == "EXACT", x["trip"].get("recommendedScore", 0), x["available"]), reverse=True)
    page = max(request.args.get("page", 1, type=int), 1)
    limit = min(max(request.args.get("limit", 10, type=int), 1), 30)
    total = len(enriched)
    selected = enriched[(page - 1) * limit:page * limit]
    return jsonify({
        "success": True,
        "query": {"destination": destination, "destinationCode": destination_code, "date": travel_date},
        "items": [public_trip(x["trip"], x["price"], x["available"], x["match"]) for x in selected],
        "recommendations": {"strategy": "destination_match_then_availability_and_score",
                            "providers": list(dict.fromkeys((x["trip"].get("provider") or x["trip"].get("providerName") or "") for x in enriched if (x["trip"].get("provider") or x["trip"].get("providerName"))) )[:5]},
        "pagination": {"page": page, "limit": limit, "total": total, "pages": (total + limit - 1) // limit},
        "truncated": search_truncated,
    })


@bus_bp.get("/trips/<trip_id>")
def bus_trip_detail(trip_id):
    db = get_db()
    trip = db.trips.find_one({"_id": trip_id, "transport": "BUS"})
    if not trip:
        return json_error("Không tìm thấy chuyến xe.", 404)
    return jsonify({"success": True, "trip": public_trip(trip, fare_for_trip(db, trip), trip_available_count(db, trip_id))})


@bus_bp.get("/trips/<trip_id>/seats")
def bus_trip_seats(trip_id):
    db = get_db()
    if not db.trips.find_one({"_id": trip_id, "transport": "BUS"}, {"_id": 1}):
        return json_error("Không tìm thấy chuyến xe.", 404)
    release_expired_seats(db, trip_id)
    seats = list(db.seats.find({"tripId": trip_id}).sort([
        ("deck", ASCENDING), ("row", ASCENDING), ("column", ASCENDING), ("seatNumber", ASCENDING),
    ]))
    items = [{
        "id": str(s.get("_id")), "tripId": trip_id, "seatNumber": s.get("seatNumber", ""),
        "seatType": s.get("seatType", "SEAT"), "status": s.get("status", "AVAILABLE"),
        "row": s.get("row", 0), "column": s.get("column", 0), "deck": s.get("deck", 1),
        "coach": s.get("coach", ""),
    } for s in seats]
    return jsonify({"success": True, "items": items,
                    "summary": {"total": len(items), "available": sum(x["status"] == "AVAILABLE" for x in items)}})


@bus_bp.post("/seat-holds")
def create_bus_seat_hold():
    db = get_db()
    payload = request.get_json(silent=True) or {}
    trip_id = str(payload.get("tripId", "")).strip()
    raw_seat_ids = payload.get("seatIds")
    session_id = str(payload.get("sessionId", "")).strip()[:100]
    if not trip_id or not isinstance(raw_seat_ids, list) or not raw_seat_ids or not session_id:
        return json_error("Cần có chuyến xe, danh sách ghế và sessionId.", 400)
    seat_ids = [str(x) for x in raw_seat_ids]
    if len(seat_ids) > MAX_HELD_SEATS:
        return json_error(f"Mỗi lượt chỉ giữ tối đa {MAX_HELD_SEATS} chỗ.", 400)
    if len(seat_ids) != len(set(seat_ids)):
        return json_error("Danh sách có ghế bị trùng.", 400)
    trip = db.trips.find_one({"_id": trip_id, "transport": "BUS", "status": {"$nin": ["CANCELLED", "CLOSED"]}})
    if not trip:
        return json_error("Chuyến xe không tồn tại hoặc đã ngừng hoạt động.", 404)
    now = now_utc()
    departure = utc_datetime(trip.get("departureAt"))
    if departure and departure <= now:
        return json_error("Chuyến xe đã khởi hành, không thể giữ chỗ.", 409)
    release_expired_seats(db, trip_id)

    user_id = None
    try:
        from flask_jwt_extended import verify_jwt_in_request
        verify_jwt_in_request(optional=True)
        if get_jwt_identity() is not None:
            resolved, _role, _doc = current_user_context(db)
            user_id = resolved or identity_value()
    except Exception:
        user_id = None

    active_hold = {"status": {"$in": ["ACTIVE", "CHECKOUT"]}, "expiresAt": {"$gt": now}}
    if db.seat_holds.count_documents({**active_hold, "sessionId": session_id}) >= MAX_ACTIVE_HOLDS_PER_SESSION:
        return json_error("Bạn đang giữ quá nhiều lượt. Hãy thanh toán hoặc hủy lượt giữ hiện tại trước.", 429)
    if user_id and db.seat_holds.count_documents({**active_hold, "userId": user_id}) >= MAX_ACTIVE_HOLDS_PER_USER:
        return json_error("Tài khoản đang có quá nhiều lượt giữ chỗ đang hoạt động.", 429)

    hold_id = str(uuid4())
    expires = now + timedelta(minutes=HOLD_MINUTES)
    locked = []
    db.seat_holds.insert_one({
        "_id": hold_id, "tripId": trip_id, "sessionId": session_id, "userId": user_id,
        "seatIds": [], "status": "ACTIVE", "createdAt": now, "expiresAt": expires,
    })
    try:
        for seat_id in seat_ids:
            # Only AVAILABLE may be acquired here. Expired HELD rows must first pass
            # through release_expired_seats so payment/booking ownership is checked.
            seat = db.seats.find_one_and_update(
                {"_id": seat_id, "tripId": trip_id, "status": "AVAILABLE"},
                {"$set": {"status": "HELD", "holdId": hold_id, "heldUntil": expires}},
                return_document=ReturnDocument.AFTER,
            )
            if not seat:
                raise ValueError(f"Chỗ {seat_id} vừa được người khác giữ hoặc không còn trống.")
            locked.append(seat_id)
        db.seat_holds.update_one({"_id": hold_id}, {"$set": {"seatIds": locked, "updatedAt": now}})
    except ValueError as exc:
        if locked:
            db.seats.update_many({"_id": {"$in": locked}, "holdId": hold_id, "status": "HELD"},
                                 {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}})
        db.seat_holds.update_one({"_id": hold_id}, {"$set": {"status": "RELEASED", "releasedAt": now, "updatedAt": now}})
        return json_error(str(exc), 409)
    except PyMongoError:
        if locked:
            db.seats.update_many({"_id": {"$in": locked}, "holdId": hold_id, "status": "HELD"},
                                 {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}})
        db.seat_holds.update_one({"_id": hold_id}, {"$set": {"status": "RELEASED", "releasedAt": now, "updatedAt": now}})
        return json_error("Không thể giữ chỗ lúc này. Vui lòng thử lại.", 503)
    return jsonify({"success": True, "hold": {"id": hold_id, "tripId": trip_id, "seatIds": locked,
                    "expiresAt": iso(expires), "expiresInSeconds": HOLD_MINUTES * 60}}), 201


@bus_bp.get("/seat-holds/<hold_id>")
def get_bus_seat_hold(hold_id):
    db = get_db()
    hold = db.seat_holds.find_one({"_id": hold_id})
    if not hold:
        return json_error("Không tìm thấy lượt giữ chỗ.", 404)
    expiry = utc_datetime(hold.get("expiresAt"))
    if not expiry or expiry <= now_utc() or hold.get("status") not in {"ACTIVE", "CHECKOUT"}:
        release_expired_seats(db, hold.get("tripId"))
        return json_error("Thời gian giữ chỗ đã hết hoặc lượt giữ không còn hiệu lực.", 410)
    session_id = request.args.get("sessionId", "").strip()
    identity = ""
    try:
        from flask_jwt_extended import verify_jwt_in_request
        verify_jwt_in_request(optional=True)
        identity = identity_value()
    except Exception:
        pass
    if hold.get("sessionId") != session_id and (not hold.get("userId") or hold.get("userId") != identity):
        return json_error("Bạn không có quyền xem lượt giữ chỗ này.", 403)
    return jsonify({"success": True, "hold": {"id": hold_id, "tripId": hold.get("tripId"),
                    "seatIds": hold.get("seatIds", []), "status": hold.get("status"),
                    "expiresAt": iso(hold.get("expiresAt"))}})


@bus_bp.delete("/seat-holds/<hold_id>")
def release_bus_seat_hold(hold_id):
    db = get_db()
    hold = db.seat_holds.find_one({"_id": hold_id})
    if not hold:
        return jsonify({"success": True, "message": "Lượt giữ chỗ đã được giải phóng hoặc hết hạn."})
    if str(request.args.get("sessionId", "")).strip() != hold.get("sessionId"):
        return json_error("Không xác minh được phiên giữ chỗ.", 403)
    if hold.get("status") != "ACTIVE":
        return json_error("Lượt giữ đã được dùng để tạo đơn hoặc không còn hiệu lực.", 409)
    if db.bookings.find_one({"holdId": hold_id, "orderType": "BUS"}):
        return json_error("Lượt giữ đã gắn với đơn đặt vé; không thể giải phóng trực tiếp.", 409)
    now = now_utc()
    claimed = db.seat_holds.update_one(
        {"_id": hold_id, "status": "ACTIVE", "expiresAt": {"$gt": now}},
        {"$set": {"status": "RELEASED", "releasedAt": now, "updatedAt": now}},
    )
    if claimed.modified_count != 1:
        return json_error("Lượt giữ đã được xử lý đồng thời. Hãy tải lại trạng thái.", 409)
    db.seats.update_many({"holdId": hold_id, "status": "HELD"},
                         {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}})
    return jsonify({"success": True, "message": "Đã giải phóng chỗ."})


@bus_bp.post("/bookings")
@jwt_required()
def create_bus_booking():
    db = get_db()
    user_id, _role, _user_doc = current_user_context(db)
    payload = request.get_json(silent=True) or {}
    hold_id = str(payload.get("holdId", "")).strip()
    session_id = str(payload.get("sessionId", "")).strip()[:100]
    contact_name = str(payload.get("contactName", "")).strip()[:120]
    contact_email = str(payload.get("contactEmail", "")).strip().lower()[:120]
    contact_phone = str(payload.get("contactPhone", "")).strip()[:30]
    promo_code = str(payload.get("promotionCode", "")).strip().upper()
    if not hold_id or not session_id:
        return json_error("Cần có lượt giữ chỗ và sessionId.", 400)
    if len(contact_name) < 2 or len(contact_phone) < 8 or "@" not in contact_email:
        return json_error("Vui lòng nhập họ tên, email và số điện thoại liên hệ hợp lệ.", 400)
    hold = db.seat_holds.find_one({"_id": hold_id, "status": {"$in": ["ACTIVE", "CHECKOUT"]}})
    if not hold:
        existing = db.bookings.find_one({"holdId": hold_id, "userId": user_id, "orderType": "BUS"})
        if existing:
            return jsonify({"success": True, "booking": {"id": existing["_id"], "bookingCode": existing["bookingCode"],
                            "status": existing["status"], "finalAmount": existing.get("finalAmount", 0)}}), 200
        return json_error("Lượt giữ chỗ không tồn tại hoặc đã hết hạn.", 410)
    now = now_utc()
    expiry = utc_datetime(hold.get("expiresAt"))
    if not expiry or expiry <= now:
        release_expired_seats(db, hold.get("tripId"))
        return json_error("Thời gian giữ chỗ đã hết. Hãy chọn lại ghế.", 410)
    if hold.get("sessionId") != session_id:
        return json_error("Phiên giữ chỗ không khớp. Hãy tiếp tục trên cùng trình duyệt đã chọn ghế.", 403)
    if hold.get("userId") and hold.get("userId") not in (user_id, identity_value()):
        return json_error("Lượt giữ chỗ thuộc tài khoản khác.", 403)
    existing = db.bookings.find_one({"holdId": hold_id, "userId": user_id, "orderType": "BUS"})
    if existing:
        return jsonify({"success": True, "booking": {"id": existing["_id"], "bookingCode": existing["bookingCode"],
                        "status": existing["status"], "finalAmount": existing.get("finalAmount", 0)}}), 200
    hold_seat_ids = [str(x) for x in hold.get("seatIds", [])]
    if not hold_seat_ids:
        return json_error("Lượt giữ chỗ không có ghế nào.", 400)
    seats_by_id = {str(s["_id"]): s for s in db.seats.find({
        "_id": {"$in": hold_seat_ids}, "tripId": hold["tripId"], "holdId": hold_id, "status": "HELD",
    })}
    if len(seats_by_id) != len(hold_seat_ids):
        return json_error("Một hoặc nhiều chỗ không còn được giữ. Vui lòng chọn lại.", 409)
    normalized = [{
        "fullName": contact_name,
        "phone": contact_phone,
        "email": contact_email,
        "seatId": seat_id,
        "seatNumber": seats_by_id[seat_id].get("seatNumber", ""),
    } for seat_id in hold_seat_ids]
    trip = db.trips.find_one({"_id": hold["tripId"], "transport": "BUS"})
    if not trip:
        return json_error("Không tìm thấy chuyến xe.", 404)

    subtotal = fare_for_trip(db, trip) * len(normalized)
    discount, promotion_snapshot = 0, None
    if promo_code:
        promo = db.promotions.find_one({"code": promo_code, "status": {"$in": ["ACTIVE", "active", True]}})
        if not promo:
            return json_error("Mã giảm giá không tồn tại hoặc đã ngừng hoạt động.", 400)
        promo_scope = str(promo.get("scope") or "BUS").upper()
        if promo_scope not in {"BUS", "ALL"}:
            return json_error("Mã giảm giá không áp dụng cho vé xe khách.", 400)
        start = utc_datetime(promo.get("startAt") or promo.get("start_at"))
        end = utc_datetime(promo.get("endAt") or promo.get("end_at"))
        if (start and start > now) or (end and end < now):
            return json_error("Mã giảm giá chưa có hiệu lực hoặc đã hết hạn.", 400)
        minimum = int(promo.get("minimumAmount", promo.get("minimum_amount", 0)) or 0)
        if subtotal < minimum:
            return json_error(f"Đơn hàng cần tối thiểu {minimum:,} đồng để áp mã này.", 400)
        discount_type = str(promo.get("discountType", promo.get("discount_type", "PERCENT"))).upper()
        discount_value = int(promo.get("discountValue", promo.get("discount_value", 0)) or 0)
        if discount_value < 0:
            return json_error("Cấu hình mã giảm giá không hợp lệ.", 400)
        if discount_type in {"PERCENT", "PERCENTAGE"}:
            discount = subtotal * min(discount_value, 100) // 100
            raw_cap = promo.get("maxDiscount", promo.get("max_discount"))
            if raw_cap is not None:
                cap = int(raw_cap)
                if cap < 0:
                    return json_error("Cấu hình mã giảm giá không hợp lệ.", 400)
                discount = min(discount, cap)
        else:
            discount = min(subtotal, discount_value)
        discount = max(0, min(discount, subtotal))
        promotion_snapshot = {"code": promo_code, "discountType": discount_type, "discountValue": discount_value, "promoId": promo.get("_id")}
    total = max(0, subtotal - discount)
    booking_code = f"TM-BUS-{now.strftime('%y%m%d')}-{secrets.token_hex(3).upper()}"
    booking = {
        "_id": str(uuid4()), "bookingCode": booking_code, "orderType": "BUS", "userId": user_id,
        "holdId": hold_id, "tripId": str(trip.get("_id")), "providerId": str(trip.get("providerId", "")),
        "provider": trip.get("provider", ""),
        "tripSnapshot": {"originName": trip.get("originName", ""), "originCity": trip.get("originCity", ""),
                         "destinationName": trip.get("destinationName", ""), "destinationCity": trip.get("destinationCity", ""),
                         "departureAt": trip.get("departureAt"), "arrivalAt": trip.get("arrivalAt"),
                         "vehicleType": trip.get("vehicleType", "")},
        "passengers": normalized, "seatIds": hold_seat_ids, "subtotal": subtotal,
        "contactName": contact_name,
        "contactEmail": contact_email,
        "contactPhone": contact_phone,
        "discountAmount": discount, "finalAmount": total, "promotion": promotion_snapshot,
        "currency": "VND", "status": "PENDING_PAYMENT", "createdAt": now, "updatedAt": now,
        "holdExpiresAt": hold.get("expiresAt"), "paymentId": None,
    }
    claimed = db.seat_holds.update_one(
        {"_id": hold_id, "status": "ACTIVE", "expiresAt": {"$gt": now}},
        {"$set": {"status": "CHECKOUT", "bookingCode": booking_code, "userId": user_id, "checkoutAt": now, "updatedAt": now}},
    )
    if claimed.modified_count != 1:
        existing = db.bookings.find_one({"holdId": hold_id, "userId": user_id, "orderType": "BUS"})
        if existing:
            return jsonify({"success": True, "booking": {"id": existing["_id"], "bookingCode": existing["bookingCode"],
                            "status": existing["status"], "finalAmount": existing.get("finalAmount", 0)}}), 200
        return json_error("Lượt giữ chỗ đã được dùng hoặc đang được xử lý. Hãy tải lại trạng thái.", 409)
    if promotion_snapshot and not _claim_promotion(db, promo, now):
        db.seat_holds.update_one({"_id": hold_id, "status": "CHECKOUT", "bookingCode": booking_code},
                                 {"$set": {"status": "ACTIVE", "updatedAt": now},
                                  "$unset": {"bookingCode": "", "userId": "", "checkoutAt": ""}})
        return json_error("Mã giảm giá đã hết lượt sử dụng.", 409)
    try:
        db.bookings.insert_one(booking)
    except PyMongoError:
        db.seat_holds.update_one({"_id": hold_id, "status": "CHECKOUT", "bookingCode": booking_code},
                                 {"$set": {"status": "ACTIVE", "updatedAt": now},
                                  "$unset": {"bookingCode": "", "userId": "", "checkoutAt": ""}})
        if promotion_snapshot:
            _release_promotion_claim(db, promo_code)
        return json_error("Không tạo được đơn đặt vé. Vui lòng thử lại.", 503)
    return jsonify({"success": True, "booking": {"id": booking["_id"], "bookingCode": booking_code,
                    "status": booking["status"], "subtotal": subtotal, "discountAmount": discount,
                    "finalAmount": total, "currency": "VND", "holdExpiresAt": iso(booking["holdExpiresAt"])}}), 201


@bus_bp.get("/bookings")
@jwt_required()
def list_my_bus_bookings():
    db = get_db()
    user_id, _role, _doc = current_user_context(db)
    page = max(request.args.get("page", 1, type=int), 1)
    limit = min(max(request.args.get("limit", 10, type=int), 1), 50)
    criteria = {"userId": user_id, "orderType": "BUS"}
    total = db.bookings.count_documents(criteria)
    docs = list(db.bookings.find(criteria).sort("createdAt", DESCENDING).skip((page - 1) * limit).limit(limit))
    items = [{
        "id": str(x["_id"]), "bookingCode": x.get("bookingCode"), "status": x.get("status"),
        "provider": x.get("provider"),
        "trip": {**x.get("tripSnapshot", {}),
                 "departureAt": iso(x.get("tripSnapshot", {}).get("departureAt")),
                 "arrivalAt": iso(x.get("tripSnapshot", {}).get("arrivalAt"))},
        "passengers": x.get("passengers", []), "seatIds": x.get("seatIds", []),
        "finalAmount": x.get("finalAmount", 0), "createdAt": iso(x.get("createdAt")),
    } for x in docs]
    return jsonify({"success": True, "items": items,
                    "pagination": {"page": page, "limit": limit, "total": total, "pages": (total + limit - 1) // limit}})

@bus_bp.post("/promotions/validate")
def validate_promotion():
    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip().upper()
    try:
        subtotal = max(0, int(data.get("subtotal", 0) or 0))
    except (TypeError, ValueError):
        return json_error("Tổng tiền không hợp lệ.", 400)
    if not code:
        return json_error("Nhập mã giảm giá trước khi áp dụng.", 400)

    db = get_db()
    promo = db.promotions.find_one({
        "code": code,
        "status": "ACTIVE",
        "$or": [{"scope": {"$in": ["BUS", "ALL"]}}, {"scope": {"$exists": False}}],
    })
    if not promo:
        return json_error("Mã giảm giá không tồn tại hoặc không áp dụng cho xe khách.", 400)

    def to_dt(v):
        if isinstance(v, str):
            try:
                v = datetime.fromisoformat(v.replace("Z", "+00:00"))
            except ValueError:
                return None
        if isinstance(v, datetime) and v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v if isinstance(v, datetime) else None

    now = datetime.now(timezone.utc)
    start, end = to_dt(promo.get("startAt")), to_dt(promo.get("endAt"))
    if start and now < start:
        return json_error("Mã giảm giá chưa đến thời gian áp dụng.", 400)
    if end and now > end:
        return json_error("Mã giảm giá đã hết hạn.", 400)
    limit = promo.get("usageLimit")
    if limit and int(promo.get("usedCount", 0)) >= int(limit):
        return json_error("Mã giảm giá đã hết lượt sử dụng.", 400)
    minimum = int(promo.get("minimumAmount", 0) or 0)
    if subtotal < minimum:
        return json_error(f"Đơn hàng cần tối thiểu {minimum:,}đ để dùng mã {code}.", 400)

    value = int(promo.get("discountValue", 0) or 0)
    if str(promo.get("discountType", "PERCENT")).upper() == "FIXED":
        amount = value
    else:
        amount = subtotal * value // 100
        if promo.get("maxDiscount"):
            amount = min(amount, int(promo["maxDiscount"]))
    amount = min(subtotal, max(0, amount))
    return jsonify({"success": True, "code": code, "amount": amount})

@bus_bp.get("/bookings/<booking_code>")
@jwt_required()
def get_my_bus_booking(booking_code):
    db = get_db()
    user_id, role, doc = current_user_context(db)
    booking = booking_by_code(db, booking_code)
    if not booking:
        return json_error("Không tìm thấy đơn đặt vé.", 404)
    allowed = str(booking.get("userId")) == user_id or role == "ADMIN"
    if role == "PROVIDER":
        provider_id = str((doc or {}).get("providerId") or (doc or {}).get("provider_id") or identity_value())
        allowed = str(booking.get("providerId", "")) == provider_id
    if not allowed:
        return json_error("Bạn không có quyền xem đơn đặt vé này.", 403)
    try:
        reconcile_stuck_settlements(db, booking_id=booking["_id"], limit=5)
        booking = booking_by_code(db, booking_code) or booking
    except PyMongoError:
        logger.exception("Could not reconcile booking %s", booking_code)
    tickets = list(db.tickets.find({"bookingId": booking["_id"]}).sort("createdAt", ASCENDING))
    snapshot = dict(booking.get("tripSnapshot", {}))
    for key in ("departureAt", "arrivalAt"):
        snapshot[key] = iso(snapshot.get(key))
    return jsonify({"success": True, "booking": {
        "id": str(booking["_id"]), "bookingCode": booking["bookingCode"], "status": booking.get("status"),
        "tripId": booking.get("tripId"), "provider": booking.get("provider"), "trip": snapshot,
        "passengers": booking.get("passengers", []), "subtotal": booking.get("subtotal", 0),
        "discountAmount": booking.get("discountAmount", 0), "finalAmount": booking.get("finalAmount", 0),
        "promotion": booking.get("promotion"), "createdAt": iso(booking.get("createdAt")),
        "tickets": [{"ticketCode": t.get("ticketCode"), "seatNumber": t.get("seatNumber"),
                     "passenger": t.get("passenger", {}), "qrPayload": t.get("qrPayload"),
                     "qrDataUrl": qr_data_url(t.get("qrPayload", "")), "status": t.get("status")} for t in tickets],
    }})


def _acquire_booking_payment_lock(db, booking, provider, user_id):
    now = now_utc()
    lock_id = str(uuid4())
    locked_booking = db.bookings.find_one_and_update(
        {"_id": booking["_id"], "status": "PENDING_PAYMENT",
         "$or": [
             {"paymentLockUntil": {"$exists": False}},
             {"paymentLockUntil": None},
             {"paymentLockUntil": {"$lte": now}},
         ]},
        {"$set": {"paymentLockToken": lock_id,
                  "paymentLockUntil": now + timedelta(seconds=PAYMENT_LOCK_SECONDS),
                  "paymentLockProvider": provider, "updatedAt": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not locked_booking:
        active = db.payments.find_one({"bookingId": booking["_id"], "provider": provider,
                                       "status": {"$in": ["PENDING", "PROCESSING"]}})
        return None, active
    return lock_id, None


@bus_bp.post("/bookings/<booking_code>/payments")
@jwt_required()
def create_bus_payment(booking_code):
    db = get_db()
    user_id, role, _doc = current_user_context(db)
    booking = booking_by_code(db, booking_code)
    if not booking:
        return json_error("Không tìm thấy đơn đặt vé.", 404)
    if str(booking.get("userId")) != user_id and role != "ADMIN":
        return json_error("Bạn không có quyền thanh toán đơn này.", 403)
    if booking.get("status") != "PENDING_PAYMENT":
        return json_error("Đơn không ở trạng thái chờ thanh toán.", 409)

    now = now_utc()
    hold_expiry = utc_datetime(booking.get("holdExpiresAt"))
    hold = db.seat_holds.find_one({"_id": booking.get("holdId"), "status": "CHECKOUT"})
    if not hold_expiry or hold_expiry <= now or not hold:
        release_expired_seats(db, booking.get("tripId"))
        return json_error("Thời gian giữ chỗ đã hết hoặc lượt giữ không còn hiệu lực. Đơn không thể thanh toán.", 410)
    held_count = db.seats.count_documents({"_id": {"$in": booking.get("seatIds", [])},
                                           "tripId": booking.get("tripId"),
                                           "holdId": booking.get("holdId"), "status": "HELD"})
    if held_count != len(booking.get("seatIds", [])):
        return json_error("Một hoặc nhiều ghế không còn được giữ. Không thể tạo thanh toán.", 409)

    payload = request.get_json(silent=True) or {}
    provider = str(payload.get("provider", "VNPAY")).strip().upper()
    if provider not in {"VNPAY", "DEMO"}:
        return json_error("Phương thức thanh toán không được hỗ trợ.", 400)
    # This guard applies only to DEMO. It must never block VNPay.
    if provider == "DEMO" and os.getenv("BUS_DEMO_PAYMENT_ENABLED", "false").lower() != "true":
        return json_error("Thanh toán thử nghiệm đã bị tắt.", 403)

    cfg = vnpay_config()
    if provider == "VNPAY":
        if not cfg["enabled"] or not cfg["tmn_code"] or not cfg["hash_secret"]:
            return json_error("VNPay Sandbox chưa được cấu hình. Kiểm tra VNPAY_ENABLED, VNPAY_TMN_CODE và VNPAY_HASH_SECRET.", 503)
        if not cfg["return_url"]:
            return json_error("Thiếu VNPAY_RETURN_URL trong backend/.env.", 503)

    # Never allow a DEMO attempt to run beside an active real-gateway attempt.
    if provider == "DEMO":
        real_gateway_attempt = db.payments.find_one({
            "bookingId": booking["_id"], "orderType": "BUS", "provider": "VNPAY",
            "status": {"$in": ["PENDING", "PROCESSING"]},
        })
        if real_gateway_attempt:
            return json_error("Đơn đang có giao dịch VNPay chưa kết thúc. Không thể tạo giao dịch DEMO song song.", 409)

    # Retire a pending DEMO attempt only when the customer deliberately switches to VNPay.
    # A DEMO attempt already PROCESSING must finish before a second provider is used.
    if provider == "VNPAY":
        demo_processing = db.payments.find_one({"bookingId": booking["_id"], "provider": "DEMO", "status": "PROCESSING"})
        if demo_processing:
            return json_error("Giao dịch DEMO đang được xác nhận. Vui lòng chờ kết quả trước khi chuyển phương thức.", 409)
        db.payments.update_many({"bookingId": booking["_id"], "provider": "DEMO", "status": "PENDING"},
                                {"$set": {"status": "CANCELLED", "updatedAt": now}})

    existing = db.payments.find_one({"bookingId": booking["_id"], "provider": provider,
                                     "status": {"$in": ["PENDING", "PROCESSING"]}})
    if existing:
        payment = existing
    else:
        lock_token, active = _acquire_booking_payment_lock(db, booking, provider, user_id)
        if active:
            payment = active
        elif not lock_token:
            return json_error("Đang tạo giao dịch cho đơn này. Vui lòng tải lại trạng thái.", 409)
        else:
            try:
                now = now_utc()
                transaction_code = f"TM{now.astimezone(VN_TIMEZONE).strftime('%y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"
                payment = {
                    "_id": str(uuid4()), "orderType": "BUS", "orderId": booking["_id"],
                    "bookingId": booking["_id"], "bookingCode": booking_code,
                    "userId": user_id, "provider": provider,
                    "transactionCode": transaction_code, "amount": int(booking.get("finalAmount", 0)),
                    "currency": "VND", "status": "PENDING", "createdAt": now,
                    "updatedAt": now, "paidAt": None,
                }
                db.payments.insert_one(payment)
                db.bookings.update_one({"_id": booking["_id"], "paymentLockToken": lock_token},
                                       {"$set": {"paymentId": payment["_id"], "updatedAt": now},
                                        "$unset": {"paymentLockToken": "", "paymentLockUntil": "", "paymentLockProvider": ""}})
            except DuplicateKeyError:
                payment = db.payments.find_one({"bookingId": booking["_id"], "provider": provider,
                                                "status": {"$in": ["PENDING", "PROCESSING"]}})
                if not payment:
                    return json_error("Không thể tạo giao dịch trùng. Hãy tải lại đơn.", 409)
            except PyMongoError:
                db.bookings.update_one({"_id": booking["_id"], "paymentLockToken": lock_token},
                                       {"$unset": {"paymentLockToken": "", "paymentLockUntil": "", "paymentLockProvider": ""}})
                return json_error("Không thể tạo giao dịch lúc này. Vui lòng thử lại.", 503)
            finally:
                db.bookings.update_one({"_id": booking["_id"], "paymentLockToken": lock_token},
                                       {"$unset": {"paymentLockToken": "", "paymentLockUntil": "", "paymentLockProvider": ""}})

    # Keep the Booking -> Payment reference populated for both legacy and new orders.
    db.bookings.update_one({"_id": booking["_id"]}, {"$set": {"paymentId": payment["_id"], "updatedAt": now_utc()}})

    payment_url = payment.get("paymentUrl")
    if provider == "VNPAY" and not payment_url:
        try:
            payment_url = build_vnpay_payment_url(payment, booking, hold, request.remote_addr)
        except RuntimeError as exc:
            db.payments.update_one({"_id": payment["_id"], "status": "PENDING"},
                                   {"$set": {"status": "FAILED", "failureReason": str(exc), "updatedAt": now_utc()}})
            return json_error(str(exc), 503)
        db.payments.update_one({"_id": payment["_id"], "status": "PENDING"},
                               {"$set": {"paymentUrl": payment_url,
                                         "vnpTxnRef": payment["transactionCode"], "updatedAt": now_utc()}})
        payment["vnpTxnRef"] = payment["transactionCode"]
    result = {"id": payment["_id"], "transactionCode": payment["transactionCode"],
              "amount": payment["amount"], "currency": payment.get("currency", "VND"),
              "status": payment["status"], "provider": payment["provider"]}
    if provider == "VNPAY":
        result["paymentUrl"] = payment_url
        result["message"] = "Chuyển hướng đến VNPay để chọn QR hoặc ngân hàng/ứng dụng được hỗ trợ."
    else:
        result["demoEnabled"] = True
    return jsonify({"success": True, "payment": result}), 201


@bus_bp.get("/payments/vnpay/return")
def vnpay_return():
    valid, params, _message = verify_vnpay_query(request.args)
    if not valid:
        return redirect(vnpay_frontend_redirect(None, "vnpay_invalid_signature"), code=302)
    txn_ref = params.get("vnp_TxnRef", "")
    db = get_db()
    payment = db.payments.find_one({
        "provider": "VNPAY", "orderType": "BUS",
        "$or": [{"vnpTxnRef": txn_ref}, {"transactionCode": txn_ref}],
    })
    if not payment or payment.get("orderType") != "BUS":
        return redirect(vnpay_frontend_redirect(None, "vnpay_order_not_found"), code=302)
    status = apply_vnpay_result(db, payment, params)
    target = {
        "SUCCEEDED": "vnpay_success", "REFUND_REVIEW": "vnpay_review_refund",
        "FAILED": "vnpay_failed", "INVALID_AMOUNT": "vnpay_invalid_amount",
        "INVALID_REFERENCE": "vnpay_invalid_reference", "INVALID_MERCHANT": "vnpay_invalid_merchant",
        "INVALID_CURRENCY": "vnpay_invalid_currency", "ORDER_NOT_FOUND": "vnpay_order_not_found",
        "PROCESSING": "vnpay_processing", "REFUNDED": "vnpay_refunded",
    }.get(status, "vnpay_processing")
    return redirect(vnpay_frontend_redirect(payment.get("bookingCode"), target), code=302)


@bus_bp.get("/payments/vnpay/ipn")
def vnpay_ipn():
    valid, params, _message = verify_vnpay_query(request.args)
    if not valid:
        return jsonify({"RspCode": "97", "Message": "Invalid signature"}), 200
    txn_ref = params.get("vnp_TxnRef", "")
    db = get_db()
    payment = db.payments.find_one({
        "provider": "VNPAY", "orderType": "BUS",
        "$or": [{"vnpTxnRef": txn_ref}, {"transactionCode": txn_ref}],
    })
    if not payment or payment.get("orderType") != "BUS":
        return jsonify({"RspCode": "01", "Message": "Order not found"}), 200
    status = apply_vnpay_result(db, payment, params)
    if status in {"SUCCEEDED", "REFUND_REVIEW", "FAILED", "REFUNDED"}:
        return jsonify({"RspCode": "00", "Message": "Confirm Success"}), 200
    if status == "ORDER_NOT_FOUND":
        return jsonify({"RspCode": "01", "Message": "Order not found"}), 200
    if status in {"INVALID_AMOUNT", "INVALID_REFERENCE", "INVALID_MERCHANT", "INVALID_CURRENCY"}:
        return jsonify({"RspCode": "04", "Message": status}), 200
    return jsonify({"RspCode": "99", "Message": "Processing; please retry"}), 200


@bus_bp.post("/payments/demo/<payment_id>/complete")
@jwt_required()
def complete_demo_payment(payment_id):
    """Local simulator. It can complete DEMO payments only, never VNPay payments."""
    if os.getenv("BUS_DEMO_PAYMENT_ENABLED", "false").lower() != "true":
        return json_error("Thanh toán thử nghiệm đã bị tắt.", 403)
    db = get_db()
    user_id, role, _doc = current_user_context(db)
    payment = db.payments.find_one({"_id": payment_id, "orderType": "BUS", "provider": "DEMO"})
    if not payment:
        return json_error("Không tìm thấy giao dịch DEMO.", 404)
    if str(payment.get("userId")) != user_id and role != "ADMIN":
        return json_error("Bạn không có quyền xác nhận giao dịch này.", 403)
    payload = request.get_json(silent=True) or {}
    succeeded = payload.get("success", True) is True
    if not succeeded:
        changed = db.payments.update_one({"_id": payment_id, "status": "PENDING"},
                                         {"$set": {"status": "FAILED", "updatedAt": now_utc(),
                                                   "failureReason": "DEMO payment was declined."}})
        latest = db.payments.find_one({"_id": payment_id}) or payment
        return jsonify({"success": True, "status": latest.get("status", "FAILED"),
                        "message": "Thanh toán thử nghiệm thất bại."})
    status = settle_bus_payment(db, payment, paid_at=now_utc(), source="DEMO")
    booking = db.bookings.find_one({"_id": payment.get("bookingId")}) or {}
    if status == "SUCCEEDED":
        return jsonify({"success": True, "status": status, "bookingCode": booking.get("bookingCode"),
                        "message": "Thanh toán thử nghiệm thành công; vé đã được phát hành."})
    if status == "PROCESSING":
        return json_error("Giao dịch đang được hoàn tất. Vui lòng tải lại trạng thái.", 409, status=status)
    if status in {"CANCELLED", "FAILED", "EXPIRED"}:
        return json_error("Giao dịch DEMO đã hủy, thất bại hoặc hết hạn nên không thể xác nhận.", 409, status=status)
    return json_error("Không thể xác nhận giao dịch thử nghiệm vì lượt giữ chỗ không còn hiệu lực.", 410, status=status)

@bus_bp.get("/bookings/<booking_code>/cancel-preview")
@jwt_required()
def bus_cancel_preview(booking_code):
    db = get_db()
    user_id, role, _doc = current_user_context(db)
    booking = booking_by_code(db, booking_code)
    if not booking:
        return json_error("Không tìm thấy đơn đặt vé.", 404)
    if str(booking.get("userId")) != user_id and role != "ADMIN":
        return json_error("Bạn không có quyền xem đơn này.", 403)
    if booking.get("status") not in {"PAID", "TICKET_ISSUED"}:
        return json_error("Đơn hiện không thể yêu cầu hủy.", 409)
    payment = _bus_paid_payment(db, booking)
    if not payment:
        return json_error("Không tìm thấy giao dịch thanh toán của đơn này.", 409)
    error, info = _bus_refund_quote(booking, payment, now_utc())
    if error:
        return json_error(error, 409)
    return jsonify({"success": True, **info})

@bus_bp.post("/bookings/<booking_code>/cancel")
@jwt_required()
def cancel_or_request_refund(booking_code):
    db = get_db()
    user_id, role, _doc = current_user_context(db)
    booking = booking_by_code(db, booking_code)
    if not booking:
        return json_error("Không tìm thấy đơn đặt vé.", 404)
    if str(booking.get("userId")) != user_id and role != "ADMIN":
        return json_error("Bạn không có quyền hủy đơn này.", 403)
    now = now_utc()
    if booking.get("status") == "PENDING_PAYMENT":
        if _has_inflight_or_paid_payment(db, booking["_id"]):
            return json_error("Giao dịch đang được xác nhận hoặc đã thu tiền. Không thể hủy lúc này.", 409)
        changed = db.bookings.update_one({"_id": booking["_id"], "status": "PENDING_PAYMENT"},
                                         {"$set": {"status": "CANCELLING", "cancelStartedAt": now, "updatedAt": now}})
        if changed.modified_count != 1:
            return json_error("Đơn đã được xử lý đồng thời. Hãy tải lại trạng thái.", 409)
        if _has_inflight_or_paid_payment(db, booking["_id"]):
            db.bookings.update_one(
                {"_id": booking["_id"], "status": "CANCELLING"},
                {"$set": {"status": "PAYMENT_REVIEW", "updatedAt": now,
                          "paymentReviewReason": "Payment arrived while the customer was cancelling."}},
            )
            return json_error("Có giao dịch vừa được ghi nhận. Đơn được chuyển sang đối soát, chưa giải phóng ghế.", 409)
        db.payments.update_many({"bookingId": booking["_id"], "orderType": "BUS", "status": "PENDING"},
                                {"$set": {"status": "CANCELLED", "cancelledAt": now, "updatedAt": now}})
        db.seats.update_many({"holdId": booking.get("holdId"), "status": "HELD"},
                             {"$set": {"status": "AVAILABLE", "holdId": None, "heldUntil": None, "updatedAt": now}})
        db.seat_holds.update_one({"_id": booking.get("holdId"), "status": "CHECKOUT"},
                                 {"$set": {"status": "RELEASED", "releasedAt": now, "updatedAt": now}})
        finished = db.bookings.update_one({"_id": booking["_id"], "status": "CANCELLING"},
                                          {"$set": {"status": "CANCELLED", "cancelledAt": now, "updatedAt": now}})
        if finished.modified_count == 1:
            _restore_promotion_usage(db, booking)
        return jsonify({"success": True, "status": "CANCELLED", "message": "Đã hủy đơn chưa thanh toán và giải phóng chỗ."})

    if booking.get("status") == "CANCELLING":
        return json_error("Đơn đang được hủy. Hãy tải lại trạng thái.", 409)
    departure = utc_datetime((booking.get("tripSnapshot") or {}).get("departureAt"))
    if departure and departure <= now and booking.get("status") in {"PAID", "COMPLETED", "TICKET_ISSUED"}:
        return json_error("Chuyến đã khởi hành, không thể tạo yêu cầu hủy vé.", 409)
    if booking.get("status") not in ("PAID", "COMPLETED", "TICKET_ISSUED", "CANCELLATION_REQUESTED"):
        return json_error("Đơn hiện không thể yêu cầu hủy.", 409)
    existing = db.refunds.find_one({
        "bookingId": booking["_id"], "orderType": "BUS",
        "refundType": REFUND_TYPE_BOOKING_CANCELLATION,
        "status": {"$in": list(ACTIVE_REFUND_STATUSES)},
    })
    if existing:
        refund = existing
    else:
        owner_id = booking.get("settlementPaymentId")
        paid_payment = None
        if owner_id:
            paid_payment = db.payments.find_one({"_id": owner_id, "orderType": "BUS", "status": "SUCCEEDED"})
        if not paid_payment:
            paid_payment = db.payments.find_one({
                "bookingId": booking["_id"], "orderType": "BUS", "status": "SUCCEEDED",
            })
        if not paid_payment:
            return json_error("Không tìm thấy giao dịch thanh toán chính để lập yêu cầu hoàn tiền.", 409)
        quote_error, quote = _bus_refund_quote(booking, paid_payment, now)
        if quote_error:
            return json_error(quote_error, 409)
        quote_fields = {
            "refundPercent": quote["percent"],
            "refundAmount": quote["refundAmount"],
            "hoursBeforeDeparture": quote["hoursLeft"],
        }
        payload = request.get_json(silent=True) or {}
        rejected = db.refunds.find_one({
            "paymentId": paid_payment["_id"], "orderType": "BUS", "status": "REJECTED",
        })
        if rejected and _infer_refund_type(db, rejected) == REFUND_TYPE_PAYMENT_ONLY and booking.get("settlementPaymentId") not in (None, paid_payment["_id"]):
            return json_error("Giao dịch này đang là khoản hoàn thanh toán trùng, không phải yêu cầu hủy vé.", 409)
        if rejected:
            db.refunds.update_one({"_id": rejected["_id"], "status": "REJECTED"}, {"$set": {
                "status": "PENDING_REVIEW",
                "refundType": REFUND_TYPE_BOOKING_CANCELLATION,
                "reason": str(payload.get("reason", rejected.get("reason") or "Khách yêu cầu hủy vé"))[:500],
                "requestedAmount": int(paid_payment.get("amount", booking.get("finalAmount", 0)) or 0),
                **quote_fields,
                "reopenedAt": now,
                "processedAt": None,
                "updatedAt": now,
                "originalBookingStatus": booking.get("status") if booking.get("status") != "CANCELLATION_REQUESTED" else rejected.get("originalBookingStatus"),
            }})
            refund = db.refunds.find_one({"_id": rejected["_id"]})
        else:
            refund = {
                "_id": str(uuid4()), "orderType": "BUS", "refundType": REFUND_TYPE_BOOKING_CANCELLATION,
                "bookingId": booking["_id"], "bookingCode": booking_code, "paymentId": paid_payment["_id"],
                "userId": user_id, "requestedAmount": int(paid_payment.get("amount", booking.get("finalAmount", 0)) or 0),
                **quote_fields,
                "reason": str(payload.get("reason", "Khách yêu cầu hủy vé"))[:500],
                "status": "PENDING_REVIEW", "createdAt": now, "processedAt": None,
                "originalBookingStatus": booking.get("status"),
            }
            try:
                db.refunds.insert_one(refund)
            except DuplicateKeyError:
                current = db.refunds.find_one({"paymentId": paid_payment["_id"], "orderType": "BUS"})
                if not current:
                    return json_error("Không tạo được yêu cầu hoàn tiền. Vui lòng thử lại.", 409)
                if current.get("status") in ACTIVE_REFUND_STATUSES and _infer_refund_type(db, current) == REFUND_TYPE_PAYMENT_ONLY:
                    return json_error("Đang có yêu cầu hoàn giao dịch trùng. Hãy đợi xử lý xong trước khi hủy vé.", 409)
                if current.get("status") == "REJECTED":
                    db.refunds.update_one({"_id": current["_id"], "status": "REJECTED"}, {"$set": {
                        "status": "PENDING_REVIEW", "refundType": REFUND_TYPE_BOOKING_CANCELLATION,
                        **quote_fields,
                        "reason": refund["reason"], "reopenedAt": now, "processedAt": None, "updatedAt": now,
                    }})
                    refund = db.refunds.find_one({"_id": current["_id"]})
                else:
                    refund = current
        db.bookings.update_one({"_id": booking["_id"], "status": {"$in": ["PAID", "COMPLETED", "TICKET_ISSUED"]}},
                               {"$set": {"status": "CANCELLATION_REQUESTED", "updatedAt": now}})
    return jsonify({"success": True, "status": refund.get("status"), "refundId": refund["_id"],
                    "refundType": refund.get("refundType", REFUND_TYPE_BOOKING_CANCELLATION),
                    "message": "Yêu cầu hủy vé đã được ghi nhận. Vé vẫn có hiệu lực cho đến khi hoàn tiền được xác nhận."}), 201


@bus_bp.get("/refunds")
@jwt_required()
def my_bus_refunds():
    db = get_db()
    user_id, role, _doc = current_user_context(db)
    criteria = {} if role == "ADMIN" else {"userId": user_id}
    items = list(db.refunds.find({**criteria, "orderType": "BUS"}).sort("createdAt", DESCENDING).limit(100))
    return jsonify({"success": True, "items": [{
        "id": str(x["_id"]), "bookingCode": x.get("bookingCode"),
        "refundType": x.get("refundType"),
        "requestedAmount": x.get("requestedAmount", 0), "reason": x.get("reason", ""),
        "refundAmount": x.get("refundAmount"),
        "refundPercent": x.get("refundPercent"),
        "adminNote": x.get("adminNote", ""),
        "status": x.get("status"), "createdAt": iso(x.get("createdAt")),
        "processedAt": iso(x.get("processedAt")),
    } for x in items]})


@bus_bp.post("/admin/reconcile")
@jwt_required()
def reconcile_bus_state():
    denied = require_role("ADMIN")
    if denied:
        return denied
    db = get_db()
    limit = min(max(request.args.get("limit", 20, type=int), 1), 100)
    results = reconcile_stuck_settlements(db, limit=limit)
    return jsonify({"success": True, "items": results, "count": len(results)})


def _refund_context(db, refund):
    payment = db.payments.find_one({"_id": refund.get("paymentId"), "orderType": "BUS"}) if refund.get("paymentId") else None
    booking = db.bookings.find_one({"_id": refund.get("bookingId"), "orderType": "BUS"}) if refund.get("bookingId") else None
    if not payment or not booking:
        return "Không tìm thấy Payment hoặc Booking của yêu cầu hoàn tiền.", None, None, None
    if str(payment.get("bookingId")) != str(booking.get("_id")):
        return "Payment không thuộc Booking của yêu cầu hoàn tiền.", None, None, None
    if payment.get("status") not in {"SUCCEEDED", "SUCCEEDED_REFUND_REQUIRED", "REFUNDED"}:
        return "Payment chưa ở trạng thái có thể hoàn tiền.", None, None, None
    try:
        requested = int(refund.get("requestedAmount", -1))
        paid = int(payment.get("amount", -2))
    except (TypeError, ValueError):
        return "Số tiền hoàn không hợp lệ.", None, None, None
    if requested != paid:
        return "Số tiền yêu cầu hoàn không khớp số tiền đã thanh toán.", None, None, None
    refund_type = _infer_refund_type(db, refund)
    if refund_type == REFUND_TYPE_PAYMENT_ONLY:
        if payment.get("status") not in {"SUCCEEDED", "SUCCEEDED_REFUND_REQUIRED"}:
            return "Giao dịch trùng không ở trạng thái chờ hoàn tiền.", None, None, None
    if refund_type == REFUND_TYPE_BOOKING_CANCELLATION and booking.get("status") not in {
        "PAID", "COMPLETED", "TICKET_ISSUED", "CANCELLATION_REQUESTED",
        "REFUND_PROCESSING", "CANCELLED_REFUNDED",
    }:
        return "Booking không ở trạng thái cho phép hủy vé.", None, None, None
    return None, payment, booking, refund_type


def _apply_refund_effects(db, refund, payment, booking, refund_type, now, gateway_ref):
    refund_amount = refund.get("refundAmount")
    if refund_amount is None:
        refund_amount = int(payment.get("amount", 0) or 0)
    payment_update = {
        "status": "REFUNDED",
        "refundedAt": payment.get("refundedAt") or now,
        "updatedAt": now,
        "gatewayRefundRef": gateway_ref,
        "refundAmount": int(refund_amount),
        "refundRequired": False,
    }
    if refund_type == REFUND_TYPE_PAYMENT_ONLY:
        db.payments.update_one(
            {"_id": payment["_id"], "status": {"$in": ["SUCCEEDED", "SUCCEEDED_REFUND_REQUIRED", "REFUNDED"]}},
            {"$set": payment_update},
        )
        return
    db.bookings.update_one(
        {"_id": booking["_id"], "status": {"$in": [
            "PAID", "COMPLETED", "TICKET_ISSUED", "CANCELLATION_REQUESTED",
            "REFUND_PROCESSING", "CANCELLED_REFUNDED",
        ]}},
        {"$set": {"status": "CANCELLED_REFUNDED", "refundedAt": now, "updatedAt": now}},
    )
    db.seats.update_many(
        {"bookingCode": booking.get("bookingCode"), "status": "BOOKED"},
        {"$set": {"status": "AVAILABLE", "bookingCode": None, "holdId": None,
                  "heldUntil": None, "releasedAt": now, "updatedAt": now}},
    )
    db.tickets.update_many(
        {"bookingId": booking["_id"], "status": "ISSUED"},
        {"$set": {"status": "CANCELLED", "cancelledAt": now, "updatedAt": now}},
    )
    db.payments.update_one(
        {"_id": payment["_id"], "status": {"$in": ["SUCCEEDED", "SUCCEEDED_REFUND_REQUIRED", "REFUNDED"]}},
        {"$set": payment_update},
    )
        # Chỉ trả lượt mã giảm giá khi hoàn đủ 100%
    if int(refund_amount) >= int(payment.get("amount", 0) or 0):
        _restore_promotion_usage(db, booking)


@bus_bp.post("/admin/refunds/<refund_id>/decision")
@jwt_required()
def admin_refund_decision(refund_id):
    denied = require_role("ADMIN")
    if denied:
        return denied
    db = get_db()
    payload = request.get_json(silent=True) or {}
    decision = str(payload.get("decision", "")).upper()
    note = str(payload.get("note", "")).strip()[:500]
    if decision not in {"APPROVE", "REJECT"}:
        return json_error("decision phải là APPROVE hoặc REJECT.", 400)
    refund = db.refunds.find_one({"_id": refund_id, "orderType": "BUS"})
    if not refund:
        return json_error("Không tìm thấy yêu cầu hoàn tiền.", 404)
    if refund.get("status") != "PENDING_REVIEW":
        return json_error("Yêu cầu hoàn tiền đã được xử lý.", 409)
    now = now_utc()
    refund_type = _infer_refund_type(db, refund)
    status = "APPROVED_PENDING_GATEWAY" if decision == "APPROVE" else "REJECTED"
    changed = db.refunds.update_one(
        {"_id": refund_id, "status": "PENDING_REVIEW"},
        {"$set": {"status": status, "refundType": refund_type, "adminNote": note, "processedAt": now, "updatedAt": now}},
    )
    if changed.modified_count != 1:
        return json_error("Yêu cầu đã được xử lý đồng thời.", 409)
    booking = db.bookings.find_one({"_id": refund.get("bookingId")})
    if refund_type == REFUND_TYPE_BOOKING_CANCELLATION and decision == "APPROVE":
        # Approval is not proof that money has been refunded. Keep seats BOOKED and
        # tickets valid until an administrator confirms the actual gateway refund.
        db.bookings.update_one({"_id": refund.get("bookingId"), "status": {"$in": ["CANCELLATION_REQUESTED", "PAYMENT_REVIEW"]}},
                               {"$set": {"status": "REFUND_PROCESSING", "updatedAt": now}})
    elif refund_type == REFUND_TYPE_BOOKING_CANCELLATION and booking:
        restore = refund.get("originalBookingStatus") or "PAID"
        # A rejected refund for a late/uncertain payment must not turn an order
        # without confirmed seats/tickets back into PAID.
        if restore in {"PENDING_PAYMENT", "EXPIRED", "CANCELLED", "EXPIRING", "PAYMENT_PROCESSING", "CANCELLATION_REQUESTED"}:
            restore = "PAID" if restore == "CANCELLATION_REQUESTED" else "PAYMENT_REVIEW"
        if restore not in {"PAID", "COMPLETED", "TICKET_ISSUED", "PAYMENT_REVIEW"}:
            restore = "PAYMENT_REVIEW"
        db.bookings.update_one({"_id": booking["_id"], "status": {"$in": ["CANCELLATION_REQUESTED", "REFUND_PROCESSING"]}},
                               {"$set": {"status": restore, "updatedAt": now}})
    return jsonify({"success": True, "status": status, "refundType": refund_type,
                    "message": "Đã ghi nhận quyết định. Vé và ghế chỉ thay đổi khi xác nhận hoàn tiền hủy vé, không áp dụng cho hoàn giao dịch trùng."})


@bus_bp.post("/admin/refunds/<refund_id>/confirm-refunded")
@jwt_required()
def admin_confirm_bus_refund(refund_id):
    """Admin confirms that the actual refund has completed at the payment provider."""
    denied = require_role("ADMIN")
    if denied:
        return denied
    db = get_db()
    refund = db.refunds.find_one({"_id": refund_id, "orderType": "BUS"})
    if not refund:
        return json_error("Không tìm thấy yêu cầu hoàn tiền.", 404)
    now = now_utc()
    if refund.get("status") in {"REFUNDED", "REFUND_APPLYING", "PROCESSING"}:
        booking = db.bookings.find_one({"_id": refund.get("bookingId"), "orderType": "BUS"})
        payment = db.payments.find_one({"_id": refund.get("paymentId"), "orderType": "BUS"})
        if booking and payment:
            refund_type = _infer_refund_type(db, refund)
            _apply_refund_effects(db, refund, payment, booking, refund_type, now,
                                  refund.get("gatewayRefundRef") or "ADMIN_MANUAL_CONFIRM")
            db.refunds.update_one(
                {"_id": refund_id, "status": {"$in": ["REFUND_APPLYING", "PROCESSING", "REFUNDED"]}},
                {"$set": {"status": "REFUNDED", "refundedAt": now, "updatedAt": now}},
            )
        return jsonify({"success": True, "status": "REFUNDED",
                        "message": "Hoàn tiền đã được ghi nhận; dữ liệu đang được đối soát lại."})
    if refund.get("status") != "APPROVED_PENDING_GATEWAY":
        return json_error("Yêu cầu chưa được duyệt hoặc đang ở trạng thái không thể xác nhận.", 409)

    error, payment, booking, refund_type = _refund_context(db, refund)
    if error:
        return json_error(error, 409)
    payload = request.get_json(silent=True) or {}
    gateway_ref = str(payload.get("gatewayRefundRef") or "").strip()[:200]

    claimed = db.refunds.find_one_and_update(
        {"_id": refund_id, "status": "APPROVED_PENDING_GATEWAY"},
        {"$set": {"status": "PROCESSING", "refundApplyingStartedAt": now,
                  "gatewayRefundRef": gateway_ref or refund.get("gatewayRefundRef"),
                  "updatedAt": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not claimed:
        return json_error("Yêu cầu đã được xử lý đồng thời.", 409)

    try:
        _apply_refund_effects(db, claimed, payment, booking, refund_type, now,
                              gateway_ref or "ADMIN_MANUAL_CONFIRM")
        db.refunds.update_one(
            {"_id": refund_id, "status": "PROCESSING"},
            {"$set": {"status": "REFUNDED", "refundedAt": now, "updatedAt": now}},
        )
    except PyMongoError:
        db.refunds.update_one(
            {"_id": refund_id, "status": "PROCESSING"},
            {"$set": {"status": "REFUND_APPLYING", "refundApplyError": "Database update incomplete.",
                      "updatedAt": now}},
        )
        logger.exception("Could not apply refund effects for %s", refund_id)
        return json_error("Hoàn tiền đã được ghi nhận ở cổng nhưng đối soát dữ liệu bị gián đoạn. Hãy xác nhận lại.", 503)
    return jsonify({"success": True, "status": "REFUNDED",
                    "message": "Đã xác nhận hoàn tiền; booking, ghế và vé đã được cập nhật."})


@bus_bp.post("/reviews")
@jwt_required()
def create_bus_review():
    db = get_db()
    user_id, _role, _doc = current_user_context(db)
    payload = request.get_json(silent=True) or {}
    booking_code = str(payload.get("bookingCode", "")).strip()
    rating = payload.get("rating")
    comment = str(payload.get("comment", "")).strip()[:1500]
    if not booking_code or not isinstance(rating, int) or isinstance(rating, bool) or rating < 1 or rating > 5:
        return json_error("Cần có mã đơn và điểm đánh giá từ 1 đến 5.", 400)
    booking = booking_by_code(db, booking_code)
    if not booking or str(booking.get("userId")) != user_id:
        return json_error("Không tìm thấy đơn đặt vé của tài khoản này.", 404)
    if booking.get("status") not in {"PAID", "COMPLETED"}:
        return json_error("Chỉ có thể đánh giá đơn đã thanh toán.", 409)
    trip = db.trips.find_one({"_id": booking.get("tripId")}) or {}
    arrival = utc_datetime(trip.get("arrivalAt"))
    if not arrival or arrival > now_utc():
        return json_error("Chỉ có thể đánh giá sau khi chuyến đi hoàn thành.", 409)
    if db.reviews.find_one({"userId": user_id, "tripId": booking.get("tripId"), "bookingId": booking["_id"]}):
        return json_error("Đơn này đã được đánh giá.", 409)
    now = now_utc()
    review = {"_id": str(uuid4()), "userId": user_id, "bookingId": booking["_id"],
              "bookingCode": booking_code, "tripId": booking.get("tripId"),
              "providerId": booking.get("providerId"), "rating": rating, "comment": comment,
              "status": "PENDING_REVIEW", "createdAt": now}
    try:
        db.reviews.insert_one(review)
    except DuplicateKeyError:
        return json_error("Đơn này đã được đánh giá.", 409)
    return jsonify({"success": True, "reviewId": review["_id"], "status": review["status"],
                    "message": "Đã gửi đánh giá, chờ kiểm duyệt."}), 201


@bus_bp.get("/verify-ticket/<qr_token>")
@jwt_required()
def verify_bus_ticket(qr_token):
    denied = require_role("ADMIN", "PROVIDER")
    if denied:
        return denied
    db = get_db()
    now = now_utc()
    ticket = db.tickets.find_one_and_update(
        {"qrPayload": qr_token, "status": "ISSUED"},
        {"$set": {"status": "USED", "checkedInAt": now, "updatedAt": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not ticket:
        return json_error("Vé không tồn tại, đã hủy hoặc mã QR không hợp lệ.", 404)
    booking = db.bookings.find_one({"_id": ticket.get("bookingId")}) or {}
    _uid, role, user_doc = current_user_context(db)
    if role == "PROVIDER":
        provider_id = str((user_doc or {}).get("providerId") or (user_doc or {}).get("provider_id") or identity_value())
        if str(booking.get("providerId", "")) != provider_id:
            return json_error("Nhà xe không có quyền xác minh vé của đơn vị khác.", 403)
    trip = db.trips.find_one({"_id": ticket.get("tripId")}) or {}
    valid = booking.get("status") in {
        "PAID", "COMPLETED", "TICKET_ISSUED",
        "CANCELLATION_REQUESTED", "REFUND_PROCESSING",
    }
    return jsonify({"success": True, "valid": valid, "ticket": {
        "ticketCode": ticket.get("ticketCode"), "status": ticket.get("status"),
        "passengerName": ticket.get("passenger", {}).get("fullName"),
        "seatNumber": ticket.get("seatNumber"), "bookingCode": ticket.get("bookingCode"),
        "bookingStatus": booking.get("status"), "providerId": booking.get("providerId"),
        "trip": {"originName": trip.get("originName"), "destinationName": trip.get("destinationName"),
                 "departureAt": iso(trip.get("departureAt"))},
    }})


@bus_bp.get("/admin/bookings")
@jwt_required()
def admin_bus_bookings():
    denied = require_role("ADMIN", "PROVIDER")
    if denied:
        return denied
    db = get_db()
    _uid, role, doc = current_user_context(db)
    page = max(request.args.get("page", 1, type=int), 1)
    limit = min(max(request.args.get("limit", 20, type=int), 1), 100)
    criteria = {"orderType": "BUS"}
    if role == "PROVIDER":
        provider_id = str((doc or {}).get("providerId") or (doc or {}).get("provider_id") or identity_value())
        criteria["providerId"] = provider_id
    total = db.bookings.count_documents(criteria)
    docs = list(db.bookings.find(criteria).sort("createdAt", DESCENDING).skip((page - 1) * limit).limit(limit))
    items = [{
        "bookingCode": x.get("bookingCode"), "status": x.get("status"), "provider": x.get("provider"),
        "trip": {"originName": x.get("tripSnapshot", {}).get("originName"),
                 "destinationName": x.get("tripSnapshot", {}).get("destinationName"),
                 "departureAt": iso(x.get("tripSnapshot", {}).get("departureAt"))},
        "passengers": x.get("passengers", []), "finalAmount": x.get("finalAmount", 0),
        "createdAt": iso(x.get("createdAt")),
    } for x in docs]
    return jsonify({"success": True, "items": items,
                    "pagination": {"page": page, "limit": limit, "total": total, "pages": (total + limit - 1) // limit}})
