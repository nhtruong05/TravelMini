"""Hủy vé + hoàn tiền cho FLIGHT và TRAIN (bus vẫn dùng route riêng trong bus.py).

Luồng giống bus:
  khách yêu cầu hủy  -> refunds.status = PENDING_REVIEW, booking = CANCELLATION_REQUESTED
  admin duyệt        -> APPROVED_PENDING_GATEWAY, booking = REFUND_PROCESSING
  admin xác nhận đã hoàn tiền -> REFUNDED, booking = CANCELLED_REFUNDED,
                                 trả chỗ về chuyến, hủy vé, payment = REFUNDED
  admin từ chối      -> REJECTED, booking quay lại CONFIRMED

Đăng ký trong app.py:
    from routes.refunds import refunds_bp
    app.register_blueprint(refunds_bp)
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required
from pymongo import DESCENDING
from pymongo.errors import DuplicateKeyError, PyMongoError

from routes.booking_store import booking_query
from routes.bus import current_user_context, get_db, iso, json_error, require_role
from routes.bus import (
    REFUND_TIERS, refund_percent,
    current_user_context, get_db, iso, json_error, require_role,
)

logger = logging.getLogger(__name__)
refunds_bp = Blueprint("refunds", __name__, url_prefix="/api/refunds")

VN_TZ = timezone(timedelta(hours=7))
ACTIVE_REFUND_STATUSES = ("PENDING_REVIEW", "APPROVED_PENDING_GATEWAY", "PROCESSING")
PAID_STATUSES = {"PAID", "PAID_VNPAY", "PAID_DEMO"}

# Chỉnh bảng này nếu muốn đổi chính sách. (số giờ còn lại tối thiểu, % hoàn)
# REFUND_TIERS = [(24, 90), (12, 70), (6, 50)]
# Dưới ngưỡng thấp nhất của bảng trên thì không cho hủy.

CONFIG = {
    "FLIGHT": {"trips": "flight_trips", "trip_key": "flightCode"},
    "TRAIN": {"trips": "rail_trips", "trip_key": "trainCode"},
}


def _order_type(kind):
    value = str(kind or "").upper()
    return value if value in CONFIG else None


#def refund_percent(hours_left):
 #   for hours, percent in REFUND_TIERS:
  #      if hours_left >= hours:
   #         return percent
    #return None


def _departure(booking):
    day = str(booking.get("departureDate") or "").strip()
    clock = str(booking.get("departureTime") or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(f"{day} {clock}", fmt).replace(tzinfo=VN_TZ).astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def _auth_booking(db, order_type, booking_code):
    """Trả về (lỗi, booking, user_id, role)."""
    user_id, role, _doc = current_user_context(db)
    booking = db.bookings.find_one(booking_query(order_type, bookingCode=booking_code))
    if not booking:
        return json_error("Không tìm thấy đơn đặt vé.", 404), None, None, None
    if not booking.get("userId"):
        return json_error("Đơn này được đặt khi chưa đăng nhập nên không thể hủy trực tuyến. Hãy liên hệ hỗ trợ.", 403), None, None, None
    if str(booking.get("userId")) != user_id and role != "ADMIN":
        return json_error("Bạn không có quyền hủy đơn này.", 403), None, None, None
    return None, booking, user_id, role


def _evaluate(db, order_type, booking):
    if booking.get("status") != "CONFIRMED" or booking.get("paymentStatus") not in PAID_STATUSES:
        return json_error("Chỉ hủy được đơn đã thanh toán và còn hiệu lực. Đơn chưa thanh toán sẽ tự hết hạn sau 20 phút.", 409), None, None
    departure = _departure(booking)
    if not departure:
        return json_error("Không xác định được giờ khởi hành của đơn.", 409), None, None
    hours_left = (departure - datetime.now(timezone.utc)).total_seconds() / 3600
    percent = refund_percent(hours_left)
    if percent is None:
        return json_error(f"Chỉ được hủy vé trước giờ khởi hành ít nhất {REFUND_TIERS[-1][0]} giờ.", 409), None, None
    payment = db.payments.find_one({
        "_id": f"PAY-{order_type}-{booking['bookingCode']}",
        "orderType": order_type, "status": "SUCCEEDED",
    })
    if not payment:
        return json_error("Không tìm thấy giao dịch thanh toán thành công của đơn này.", 409), None, None
    paid = int(payment.get("amount") or booking.get("totalAmount") or 0)
    info = {
        "percent": percent,
        "paidAmount": paid,
        "refundAmount": paid * percent // 100,
        "hoursLeft": round(hours_left, 1),
    }
    return None, payment, info


@refunds_bp.get("/<kind>/bookings/<booking_code>/cancel-preview")
@jwt_required()
def cancel_preview(kind, booking_code):
    order_type = _order_type(kind)
    if not order_type:
        return json_error("Loại vé không hợp lệ.", 400)
    db = get_db()
    err, booking, _uid, _role = _auth_booking(db, order_type, booking_code)
    if err:
        return err
    err, _payment, info = _evaluate(db, order_type, booking)
    if err:
        return err
    return jsonify({"success": True, **info})


@refunds_bp.post("/<kind>/bookings/<booking_code>/cancel")
@jwt_required()
def request_cancel(kind, booking_code):
    order_type = _order_type(kind)
    if not order_type:
        return json_error("Loại vé không hợp lệ.", 400)
    db = get_db()
    err, booking, user_id, _role = _auth_booking(db, order_type, booking_code)
    if err:
        return err

    active = db.refunds.find_one({
        "orderType": order_type, "bookingCode": booking_code,
        "status": {"$in": list(ACTIVE_REFUND_STATUSES)},
    })
    if active:
        return jsonify({"success": True, "status": active["status"], "refundId": active["_id"],
                        "message": "Yêu cầu hủy vé đã được ghi nhận trước đó."}), 200

    err, payment, info = _evaluate(db, order_type, booking)
    if err:
        return err

    payload = request.get_json(silent=True) or {}
    reason = str(payload.get("reason") or "Khách yêu cầu hủy vé").strip()[:500]
    now = datetime.now(timezone.utc)

    # Chỉ một request thắng bước này, bấm hai lần không tạo hai yêu cầu.
    claimed = db.bookings.find_one_and_update(
        {"_id": booking["_id"], "orderType": order_type, "status": "CONFIRMED"},
        {"$set": {"status": "CANCELLATION_REQUESTED", "cancelRequestedAt": now, "updatedAt": now}},
    )
    if not claimed:
        return json_error("Đơn vừa được xử lý ở nơi khác. Hãy tải lại trang.", 409)

    def revert():
        db.bookings.update_one({"_id": booking["_id"], "status": "CANCELLATION_REQUESTED"},
                               {"$set": {"status": "CONFIRMED", "updatedAt": now}})

    fields = {
        "refundType": "BOOKING_CANCELLATION",
        "requestedAmount": info["paidAmount"],
        "refundPercent": info["percent"],
        "refundAmount": info["refundAmount"],
        "reason": reason,
        "status": "PENDING_REVIEW",
        "processedAt": None,
        "originalBookingStatus": "CONFIRMED",
        "updatedAt": now,
    }
    try:
        prior = db.refunds.find_one({"paymentId": payment["_id"]})
        if prior and prior.get("status") == "REJECTED":
            db.refunds.update_one({"_id": prior["_id"], "status": "REJECTED"},
                                  {"$set": {**fields, "reopenedAt": now}})
            refund_id = prior["_id"]
        elif prior:
            revert()
            return json_error("Giao dịch này đã có yêu cầu hoàn tiền.", 409)
        else:
            refund_id = str(uuid4())
            db.refunds.insert_one({
                "_id": refund_id, "orderType": order_type,
                "bookingId": booking["_id"], "bookingCode": booking_code,
                "paymentId": payment["_id"], "userId": user_id, "createdAt": now, **fields,
            })
    except DuplicateKeyError:
        revert()
        return json_error("Giao dịch này đã có yêu cầu hoàn tiền.", 409)
    except PyMongoError:
        revert()
        logger.exception("Could not create refund for %s", booking_code)
        return json_error("Không tạo được yêu cầu hoàn tiền. Vui lòng thử lại.", 503)

    return jsonify({
        "success": True, "status": "PENDING_REVIEW", "refundId": refund_id,
        "refundAmount": info["refundAmount"], "refundPercent": info["percent"],
        "message": "Yêu cầu hủy vé đã được ghi nhận. Vé vẫn có hiệu lực cho đến khi hoàn tiền được xác nhận.",
    }), 201


@refunds_bp.get("/mine")
@jwt_required()
def my_refunds():
    db = get_db()
    user_id, role, _doc = current_user_context(db)
    criteria = {"orderType": {"$in": list(CONFIG)}}
    if role != "ADMIN":
        criteria["userId"] = user_id
    items = list(db.refunds.find(criteria).sort("createdAt", DESCENDING).limit(100))
    return jsonify({"success": True, "items": [_public(x) for x in items]})


def _public(x):
    return {
        "id": str(x["_id"]), "orderType": x.get("orderType"), "bookingCode": x.get("bookingCode"),
        "requestedAmount": x.get("requestedAmount", 0), "refundAmount": x.get("refundAmount", 0),
        "refundPercent": x.get("refundPercent"), "reason": x.get("reason", ""),
        "adminNote": x.get("adminNote", ""), "status": x.get("status"),
        "createdAt": iso(x.get("createdAt")), "processedAt": iso(x.get("processedAt")),
    }


# ------------------------------- ADMIN -------------------------------
@refunds_bp.get("/admin")
@jwt_required()
def admin_list():
    denied = require_role("ADMIN")
    if denied:
        return denied
    db = get_db()
    criteria = {"orderType": {"$in": list(CONFIG)}}
    status = request.args.get("status", "").strip().upper()
    if status:
        criteria["status"] = status
    items = list(db.refunds.find(criteria).sort("createdAt", DESCENDING).limit(200))
    return jsonify({"success": True, "items": [_public(x) for x in items]})


@refunds_bp.post("/admin/<refund_id>/decision")
@jwt_required()
def admin_decision(refund_id):
    denied = require_role("ADMIN")
    if denied:
        return denied
    db = get_db()
    payload = request.get_json(silent=True) or {}
    decision = str(payload.get("decision", "")).upper()
    note = str(payload.get("note", "")).strip()[:500]
    if decision not in {"APPROVE", "REJECT"}:
        return json_error("decision phải là APPROVE hoặc REJECT.", 400)
    refund = db.refunds.find_one({"_id": refund_id, "orderType": {"$in": list(CONFIG)}})
    if not refund:
        return json_error("Không tìm thấy yêu cầu hoàn tiền.", 404)
    now = datetime.now(timezone.utc)
    status = "APPROVED_PENDING_GATEWAY" if decision == "APPROVE" else "REJECTED"
    changed = db.refunds.update_one(
        {"_id": refund_id, "status": "PENDING_REVIEW"},
        {"$set": {"status": status, "adminNote": note, "processedAt": now, "updatedAt": now}},
    )
    if changed.modified_count != 1:
        return json_error("Yêu cầu đã được xử lý.", 409)
    new_booking_status = "REFUND_PROCESSING" if decision == "APPROVE" else "CONFIRMED"
    db.bookings.update_one(
        {"_id": refund.get("bookingId"), "status": "CANCELLATION_REQUESTED"},
        {"$set": {"status": new_booking_status, "updatedAt": now}},
    )
    return jsonify({"success": True, "status": status})


@refunds_bp.post("/admin/<refund_id>/confirm-refunded")
@jwt_required()
def admin_confirm(refund_id):
    """Admin xác nhận tiền đã được hoàn thật (ví dụ đã hoàn trên cổng VNPay)."""
    denied = require_role("ADMIN")
    if denied:
        return denied
    db = get_db()
    refund = db.refunds.find_one({"_id": refund_id, "orderType": {"$in": list(CONFIG)}})
    if not refund:
        return json_error("Không tìm thấy yêu cầu hoàn tiền.", 404)
    if refund.get("status") == "REFUNDED":
        return jsonify({"success": True, "status": "REFUNDED"})
    if refund.get("status") not in {"APPROVED_PENDING_GATEWAY", "PROCESSING"}:
        return json_error("Yêu cầu chưa được duyệt.", 409)

    order_type = refund["orderType"]
    cfg = CONFIG[order_type]
    payload = request.get_json(silent=True) or {}
    gateway_ref = str(payload.get("gatewayRefundRef") or "ADMIN_MANUAL_CONFIRM").strip()[:200]
    now = datetime.now(timezone.utc)

    claimed = db.refunds.find_one_and_update(
        {"_id": refund_id, "status": {"$in": ["APPROVED_PENDING_GATEWAY", "PROCESSING"]}},
        {"$set": {"status": "PROCESSING", "gatewayRefundRef": gateway_ref, "updatedAt": now}},
    )
    if not claimed:
        return json_error("Yêu cầu đã được xử lý.", 409)

    booking = db.bookings.find_one({"_id": refund.get("bookingId"), "orderType": order_type})
    if not booking:
        return json_error("Không tìm thấy đơn đặt vé của yêu cầu này.", 404)
    try:
        # Chỉ lần chuyển trạng thái đầu tiên mới trả chỗ, chạy lại không cộng chỗ hai lần.
        moved = db.bookings.update_one(
            {"_id": booking["_id"], "status": {"$in": ["CANCELLATION_REQUESTED", "REFUND_PROCESSING"]}},
            {"$set": {"status": "CANCELLED_REFUNDED", "paymentStatus": "REFUNDED",
                      "refundedAt": now, "refundAmount": refund.get("refundAmount"), "updatedAt": now}},
        )
        if moved.modified_count == 1:
            db[cfg["trips"]].update_one(
                {cfg["trip_key"]: booking.get(cfg["trip_key"])},
                {"$inc": {"availableSeats": int(booking.get("passengerCount", 0))}},
            )
        db.tickets.update_many(
            {"bookingCode": booking["bookingCode"], "orderType": order_type, "status": "ISSUED"},
            {"$set": {"status": "CANCELLED", "cancelledAt": now}},
        )
        db.payments.update_one(
            {"_id": refund.get("paymentId")},
            {"$set": {"status": "REFUNDED", "refundedAt": now, "refundAmount": refund.get("refundAmount"),
                      "gatewayRefundRef": gateway_ref, "updatedAt": now}},
        )
        db.refunds.update_one({"_id": refund_id, "status": "PROCESSING"},
                              {"$set": {"status": "REFUNDED", "refundedAt": now, "updatedAt": now}})
    except PyMongoError:
        logger.exception("Could not apply refund effects for %s", refund_id)
        return json_error("Cập nhật dữ liệu bị gián đoạn. Hãy bấm xác nhận lại.", 503)
    return jsonify({"success": True, "status": "REFUNDED"})