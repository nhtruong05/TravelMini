"""Admin booking APIs backed by the shared bookings/payments/tickets collections."""
import re
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, request
from routes.admin_compat import mongo
from routes.admin_auth_guard import admin_required
from routes.admin_response import success_response, error_response

admin_bookings_bp = Blueprint("admin_bookings", __name__)

SERVICE_CONFIG = {
    "bus": {"type": "BUS", "trip_collection": "trips", "trip_code": "tripCode"},
    "flight": {"type": "FLIGHT", "trip_collection": "flight_trips", "trip_code": "flightCode"},
    "train": {"type": "TRAIN", "trip_collection": "rail_trips", "trip_code": "trainCode"},
}


def id_variants(value):
    try:
        return [value, ObjectId(value)]
    except (InvalidId, TypeError, ValueError):
        return [value]


def parse_date_range(date_from, date_to):
    date_filter = {}
    try:
        if date_from:
            date_filter["$gte"] = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if date_to:
            date_filter["$lt"] = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)
    except ValueError:
        return None, "Ngày phải có định dạng YYYY-MM-DD"
    if date_from and date_to and date_from > date_to:
        return None, "Ngày bắt đầu không được sau ngày kết thúc"
    return date_filter, None


def serialize_date(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def serialize_booking(booking):
    service = str(booking.get("orderType", "BUS")).upper()
    trip_snapshot = booking.get("tripSnapshot") or {}
    if not trip_snapshot:
        trip_snapshot = {
            "originName": booking.get("originName", ""),
            "originCity": booking.get("originCity", ""),
            "destinationName": booking.get("destinationName", ""),
            "destinationCity": booking.get("destinationCity", ""),
            "departureAt": booking.get("departureAt") or booking.get("departureDate"),
            "arrivalAt": booking.get("arrivalAt") or booking.get("arrivalDate"),
            "departureTime": booking.get("departureTime", ""),
            "arrivalTime": booking.get("arrivalTime", ""),
        }
    return {
        "id": str(booking.get("_id", "")),
        "bookingCode": booking.get("bookingCode"),
        "orderType": service,
        "tripId": str(booking.get("tripId") or booking.get("flightCode") or booking.get("trainCode") or ""),
        "provider": booking.get("provider") or booking.get("airline") or booking.get("operator"),
        "providerId": booking.get("providerId"),
        "tripSnapshot": trip_snapshot,
        "passengers": booking.get("passengers", []),
        "seatIds": booking.get("seatIds", []),
        "seatNumbers": booking.get("seatNumbers", []),
        "seatClass": booking.get("seatClass"),
        "subtotal": booking.get("subtotal", 0),
        "discountAmount": booking.get("discountAmount", 0),
        "finalAmount": booking.get("finalAmount", booking.get("totalAmount", 0)),
        "currency": booking.get("currency", "VND"),
        "status": booking.get("status"),
        "paymentStatus": booking.get("paymentStatus", "PENDING"),
        "createdAt": serialize_date(booking.get("createdAt") or booking.get("created_at")),
        "serviceType": service.lower(),
    }


def serialize_payment(booking):
    booking_id = booking.get("_id")
    code = booking.get("bookingCode")
    clauses = []
    if booking_id is not None:
        clauses.extend([{"bookingId": booking_id}, {"bookingId": str(booking_id)}])
    if code:
        clauses.append({"bookingCode": code})
    payment = mongo.db.payments.find_one({"$or": clauses}, sort=[("createdAt", -1)]) if clauses else None
    if not payment:
        # Compatibility for old bus records that predate the shared payment schema.
        return None
    return {
        "transactionCode": payment.get("transactionCode"),
        "status": payment.get("status"),
        "amount": payment.get("amount", payment.get("finalAmount")),
        "currency": payment.get("currency", "VND"),
        "createdAt": serialize_date(payment.get("createdAt")),
        "paidAt": serialize_date(payment.get("paidAt")),
    }


def booking_totals_by_service():
    totals = {
        service: mongo.db.bookings.count_documents({"orderType": config["type"]})
        for service, config in SERVICE_CONFIG.items()
    }
    totals["all"] = sum(totals.values())
    return totals


@admin_bookings_bp.route("", methods=["GET"])
@admin_required
def list_bookings():
    try:
        page = max(int(request.args.get("page", 1)), 1)
        limit = min(max(int(request.args.get("limit", 10)), 1), 100)
    except ValueError:
        return error_response("Trang và số dòng mỗi trang phải là số nguyên", 400)

    service = request.args.get("service", "all").lower().strip() or "all"
    if service not in {"all", *SERVICE_CONFIG.keys()}:
        return error_response("Loại phương tiện không hợp lệ", 400)
    status = request.args.get("status", "").upper().strip()
    if status == "ALL":
        status = ""
    search = request.args.get("search", "").strip()
    trip_id = request.args.get("tripId", "").strip()
    route_id = request.args.get("routeId", "").strip()
    date_from = request.args.get("dateFrom", "").strip()
    date_to = request.args.get("dateTo", "").strip()
    date_filter, date_error = parse_date_range(date_from, date_to)
    if date_error:
        return error_response(date_error, 400)

    services = list(SERVICE_CONFIG) if service == "all" else [service]
    all_items = []
    for service_name in services:
        config = SERVICE_CONFIG[service_name]
        order_type = config["type"]
        clauses = [{"orderType": order_type}]
        if status:
            status_groups = {
                "PENDING": ["PENDING", "PENDING_PAYMENT"],
                "PAID": ["PAID", "CONFIRMED", "COMPLETED", "TICKET_ISSUED"],
                "CANCELLED": ["CANCELLED", "CANCELLED_REFUND_PENDING"],
            }
            if status == "PAID":
                clauses.append({"$or": [
                    {"status": {"$in": status_groups["PAID"]}},
                    {"paymentStatus": {"$in": ["PAID", "PAID_DEMO", "PAID_VNPAY", "SUCCEEDED"]}},
                ]})
            else:
                clauses.append({"status": {"$in": status_groups.get(status, [status])}})
        if search:
            pattern = re.escape(search)
            clauses.append({"$or": [
                {"bookingCode": {"$regex": pattern, "$options": "i"}},
                {"provider": {"$regex": pattern, "$options": "i"}},
                {"airline": {"$regex": pattern, "$options": "i"}},
                {"operator": {"$regex": pattern, "$options": "i"}},
                {"contactEmail": {"$regex": pattern, "$options": "i"}},
            ]})
        if trip_id or route_id or date_filter:
            trip_clauses = []
            if trip_id:
                trip_clauses.append({"$or": [
                    {"tripId": {"$in": id_variants(trip_id)}},
                    {"flightCode": trip_id}, {"trainCode": trip_id}, {"tripCode": trip_id},
                ]})
            if route_id:
                trip_clauses.append({"routeId": {"$in": id_variants(route_id)}})
            if date_filter:
                date_terms = [{"departureAt": date_filter}, {"departureTime": date_filter}]
                string_dates = {}
                if date_from:
                    string_dates["$gte"] = date_from
                if date_to:
                    string_dates["$lte"] = date_to
                if string_dates:
                    date_terms.append({"departureDate": string_dates})
                trip_clauses.append({"$or": date_terms})
            clauses.extend(trip_clauses)
        query = {"$and": clauses}
        all_items.extend(serialize_booking(b) for b in mongo.db.bookings.find(query))

    all_items.sort(key=lambda item: item.get("createdAt") or "", reverse=True)
    total = len(all_items)
    start = (page - 1) * limit
    return success_response(data={
        "items": all_items[start:start + limit],
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": (total + limit - 1) // limit,
        "totals_by_service": booking_totals_by_service(),
    })


@admin_bookings_bp.route("/<booking_id>", methods=["GET"])
@admin_required
def get_booking(booking_id):
    booking = mongo.db.bookings.find_one({"$or": [
        {"_id": {"$in": id_variants(booking_id)}},
        {"bookingCode": booking_id},
    ]})
    if not booking:
        return error_response("Booking không tồn tại", 404)
    data = serialize_booking(booking)
    data["payment"] = serialize_payment(booking)
    booking_id_value = booking.get("_id")
    ticket_query = {"$or": [{"bookingId": booking_id_value}, {"bookingId": str(booking_id_value)}, {"bookingCode": booking.get("bookingCode")} ]}
    tickets = list(mongo.db.tickets.find(ticket_query))
    data["tickets"] = [{
        "ticketCode": ticket.get("ticketCode"),
        "seatId": ticket.get("seatId"),
        "seatNumber": ticket.get("seatNumber"),
        "passenger": ticket.get("passenger"),
        "status": ticket.get("status"),
        "issuedAt": serialize_date(ticket.get("issuedAt")),
    } for ticket in tickets]
    return success_response(data=data)
