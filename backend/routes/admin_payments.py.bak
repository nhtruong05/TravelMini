"""Admin payment listing/export from the unified payments collection."""
import csv
from datetime import datetime
from io import StringIO

from flask import Blueprint, make_response, request
from routes.admin_compat import mongo
from routes.admin_auth_guard import admin_required
from routes.admin_response import error_response, success_response

admin_payments_bp = Blueprint("admin_payments", __name__)
PAYMENT_STATUSES = {"PENDING", "PROCESSING", "PAID", "SUCCEEDED", "FAILED", "SUCCEEDED_REFUND_REQUIRED"}
PAYMENT_SERVICES = {"BUS", "FLIGHT", "TRAIN"}
CSV_FIELDS = ("transactionCode", "bookingCode", "orderType", "provider", "userId", "amount", "currency", "status", "createdAt", "paidAt")


def build_payment_query():
    status = request.args.get("status", "ALL").upper()
    service = request.args.get("service", "ALL").upper()
    search = request.args.get("search", "").strip()
    if status not in {"ALL", *PAYMENT_STATUSES}:
        return None, error_response("Trạng thái thanh toán không hợp lệ", 400)
    if service not in {"ALL", *PAYMENT_SERVICES}:
        return None, error_response("Loại dịch vụ không hợp lệ", 400)
    return {"status": status, "service": service, "search": search}, None


def serialize_payment(payment):
    def serialize_date(value):
        return value.isoformat() if isinstance(value, datetime) else value
    raw_status = str(payment.get("status", "PENDING")).upper()
    if raw_status == "SUCCEEDED":
        raw_status = "PAID"
    return {
        "id": str(payment.get("_id", "")),
        "transactionCode": payment.get("transactionCode"),
        "bookingCode": payment.get("bookingCode"),
        "orderType": payment.get("orderType"),
        "provider": payment.get("provider"),
        "userId": payment.get("userId"),
        "amount": payment.get("amount", payment.get("finalAmount")),
        "currency": payment.get("currency", "VND"),
        "status": raw_status,
        "createdAt": serialize_date(payment.get("createdAt")),
        "paidAt": serialize_date(payment.get("paidAt")),
    }


def collect_payment_rows(filters):
    query = {}
    if filters["service"] != "ALL":
        query["orderType"] = filters["service"]
    rows = list(mongo.db.payments.find(query))
    wanted_status = filters["status"]
    if wanted_status != "ALL":
        accepted = {"PAID", "SUCCEEDED"} if wanted_status == "PAID" else {wanted_status}
        rows = [row for row in rows if str(row.get("status", "PENDING")).upper() in accepted]
    search = filters["search"].casefold()
    if search:
        fields = ("bookingCode", "transactionCode", "provider", "userId")
        rows = [row for row in rows if any(search in str(row.get(field, "")).casefold() for field in fields)]
    rows.sort(key=lambda row: row.get("createdAt") if isinstance(row.get("createdAt"), datetime) else datetime.min, reverse=True)
    return rows



def is_real_payment(payment):
    provider = str(
        payment.get("provider") or ""
    ).strip().upper()

    return (
        provider != "DEMO"
        and str(payment.get("status", "")).upper()
        in {"PAID", "SUCCEEDED"}
    )


def payment_summary(rows):

    paid = [
        row for row in rows
        if str(row.get("status", "")).upper()
        in {"PAID", "SUCCEEDED"}
    ]

    real_paid = [
        row for row in paid
        if is_real_payment(row)
    ]

    demo_paid = [
        row for row in paid
        if str(row.get("provider", "")).upper() == "DEMO"
    ]

    return {
        "total": len(rows),

        # Only real payment transactions.
        "revenue": sum(
            int(
                row.get("amount")
                or row.get("finalAmount")
                or 0
            )
            for row in real_paid
        ),

        "pending": sum(
            str(row.get("status", "")).upper()
            in {"PENDING", "PROCESSING"}
            for row in rows
        ),

        "failed": sum(
            str(row.get("status", "")).upper() == "FAILED"
            for row in rows
        ),

        "paid": len(real_paid),

        # Keep DEMO transactions visible for admin auditing.
        "demo": len(demo_paid),
    }



@admin_payments_bp.route("", methods=["GET"])
@admin_required
def list_payments():
    filters, error = build_payment_query()
    if error:
        return error
    try:
        page = max(int(request.args.get("page", 1)), 1)
        limit = min(max(int(request.args.get("limit", 10)), 1), 100)
    except ValueError:
        return error_response("Trang và số dòng mỗi trang phải là số nguyên", 400)
    rows = collect_payment_rows(filters)
    total = len(rows)
    start = (page - 1) * limit
    return success_response(data={
        "items": [serialize_payment(row) for row in rows[start:start + limit]],
        "total": total, "page": page, "limit": limit,
        "total_pages": (total + limit - 1) // limit,
        "summary": payment_summary(rows),
    })


@admin_payments_bp.route("/export", methods=["GET"])
@admin_required
def export_payments():
    filters, error = build_payment_query()
    if error:
        return error
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(CSV_FIELDS)
    for payment in collect_payment_rows(filters):
        serialized = serialize_payment(payment)
        writer.writerow([serialized.get(field) for field in CSV_FIELDS])
    response = make_response("\ufeff" + output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = 'attachment; filename="payments.csv"'
    return response
