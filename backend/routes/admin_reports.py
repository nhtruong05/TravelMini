
from datetime import datetime, timezone, timedelta

from flask import Blueprint, request

from routes.admin_compat import mongo
from routes.admin_auth_guard import admin_required
from routes.admin_response import success_response, error_response
from routes.admin_helpers import find_by_id


admin_reports_bp = Blueprint("admin_reports", __name__)


def get_date_range(period):
    now = datetime.now(timezone.utc)

    if period == "week":
        start = now - timedelta(days=7)
    elif period == "month":
        start = now - timedelta(days=30)
    elif period == "year":
        start = now - timedelta(days=365)
    else:
        start = None

    return start, now


def is_real_payment(booking):
    """
    Only count real payment transactions.
    DEMO bookings remain visible but never contribute to revenue.
    """
    provider = str(
        booking.get("paymentProvider")
        or booking.get("provider")
        or ""
    ).strip().upper()

    payment_status = str(
        booking.get("paymentStatus") or ""
    ).strip().upper()

    if provider == "DEMO":
        return False

    if payment_status == "PAID_DEMO":
        return False

    return True


def get_booking_amount(booking):
    """
    Support different amount field names across services.
    """
    amount = (
        booking.get("finalAmount")
        or booking.get("totalAmount")
        or booking.get("subtotal")
        or 0
    )

    try:
        return max(int(amount), 0)
    except (ValueError, TypeError):
        return 0


@admin_reports_bp.route("/revenue", methods=["GET"])
@admin_required
def revenue_report():

    period = request.args.get("period", "all").strip().lower()

    if period not in {"week", "month", "year", "all"}:
        return error_response(
            "Ky doanh thu khong hop le",
            400
        )

    supplier_id = request.args.get("supplierId", "").strip()
    start, end = get_date_range(period)

    provider = (
        find_by_id(mongo.db.providers, supplier_id)
        if supplier_id else None
    )
    provider_name = (provider or {}).get("name")

    service_statuses = {
        "bus": ("BUS", {"PAID", "COMPLETED", "TICKET_ISSUED"}),
        "flight": ("FLIGHT", {"CONFIRMED", "PAID", "COMPLETED", "TICKET_ISSUED"}),
        "train": ("TRAIN", {"CONFIRMED", "PAID", "COMPLETED", "TICKET_ISSUED"}),
    }

    report_services = ("bus", "flight", "train")

    by_service = {
        key: {"revenue": 0, "count": 0}
        for key in report_services
    }

    daily_buckets = {
        key: {}
        for key in report_services
    }

    for service, (order_type, statuses) in service_statuses.items():

        bookings = mongo.db.bookings.find({
            "orderType": order_type,
            "status": {"$in": list(statuses)}
        })

        for booking in bookings:

            booking_code = booking.get("bookingCode")

            if not booking_code:
                continue

            # Find successful REAL payment.
            payment = mongo.db.payments.find_one({
                "bookingCode": booking_code,
                "orderType": order_type,
                "status": "SUCCEEDED",
                "provider": "VNPAY"
            }, sort=[
                ("paidAt", -1),
                ("updatedAt", -1)
            ])

            # No successful VNPay payment = no real revenue.
            if not payment:
                continue

            # Supplier filtering.
            if supplier_id:
                actual_id = str(
                    booking.get("providerId") or ""
                )

                actual_name = (
                    booking.get("provider")
                    or booking.get("airline")
                    or booking.get("operator")
                    or ""
                )

                if (
                    actual_id != supplier_id
                    and (
                        not provider_name
                        or actual_name != provider_name
                    )
                ):
                    continue

            paid_at = (
                payment.get("paidAt")
                or booking.get("paidAt")
                or payment.get("createdAt")
            )

            if start:
                if not isinstance(paid_at, datetime):
                    continue

                if paid_at < start or paid_at > end:
                    continue

            try:
                amount = int(payment.get("amount") or 0)
            except (ValueError, TypeError):
                continue

            if amount <= 0:
                continue

            by_service[service]["revenue"] += amount
            by_service[service]["count"] += 1

            if isinstance(paid_at, datetime):
                day = paid_at.date().isoformat()
            else:
                day = str(booking.get("departureDate", ""))

            if day:
                bucket = daily_buckets[service].setdefault(
                    day,
                    {
                        "_id": day,
                        "revenue": 0,
                        "count": 0
                    }
                )

                bucket["revenue"] += amount
                bucket["count"] += 1

    daily = {
        service: [
            daily_buckets[service][key]
            for key in sorted(daily_buckets[service])
        ]
        for service in daily_buckets
    }

    total_revenue = sum(
        item["revenue"]
        for item in by_service.values()
    )

    total_bookings = sum(
        item["count"]
        for item in by_service.values()
    )

    return success_response(data={
        "total_revenue": total_revenue,
        "total_bookings": total_bookings,
        "supplier_id": supplier_id or None,
        "by_service": by_service,
        "daily": daily
    })


@admin_reports_bp.route("/stats", methods=["GET"])
@admin_required
def stats():

    total_users = mongo.db.users.count_documents({
        "role": "CUSTOMER"
    })

    total_bus_trips = mongo.db.trips.count_documents({})
    total_flight_trips = mongo.db.flight_trips.count_documents({})
    total_rail_trips = mongo.db.rail_trips.count_documents({})

    bookings_by_service = {
        "bus": mongo.db.bookings.count_documents({
            "orderType": "BUS"
        }),
        "flight": mongo.db.bookings.count_documents({
            "orderType": "FLIGHT"
        }),
        "train": mongo.db.bookings.count_documents({
            "orderType": "TRAIN"
        }),
    }

    bookings_by_service["all"] = sum(
        bookings_by_service.values()
    )

    pending_bookings = mongo.db.bookings.count_documents({
        "status": {
            "$in": ["PENDING", "PENDING_PAYMENT"]
        }
    })

    active_routes = mongo.db.routes.count_documents({
        "$or": [
            {"status": "ACTIVE"},
            {"status": {"$exists": False}}
        ]
    })

    return success_response(data={
        "total_users": total_users,
        "total_trips": (
            total_bus_trips
            + total_flight_trips
            + total_rail_trips
        ),
        "total_bookings": bookings_by_service["all"],
        "bookings_by_service": bookings_by_service,
        "active_routes": active_routes,
        "trips_by_service": {
            "bus": total_bus_trips,
            "flight": total_flight_trips,
            "train": total_rail_trips,
        },
        "pending_bookings": pending_bookings,
    })
