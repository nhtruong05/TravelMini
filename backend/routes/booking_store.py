"""Shared persistence helpers for BUS, FLIGHT and TRAIN bookings."""
from datetime import datetime, timezone


def booking_query(order_type, **criteria):
    return {"orderType": str(order_type).upper(), **criteria}


def sync_payment_and_ticket(db, booking, order_type, *, status, provider=None,
                             transaction_code=None, paid_at=None, failure_reason=None):
    """Idempotently synchronize a transport booking to shared payments/tickets.

    The booking remains the source of truth for its status and passenger snapshot.
    A payment is keyed by booking + transport to prevent duplicate transactions.
    A ticket is created only after a successful payment.
    """
    order_type = str(order_type).upper()
    now = datetime.now(timezone.utc)
    booking_id = booking.get("_id")
    booking_code = booking.get("bookingCode")
    amount = int(booking.get("totalAmount", booking.get("finalAmount", 0)) or 0)
    transaction_code = transaction_code or booking.get("vnpTxnRef") or booking_code
    payment_id = f"PAY-{order_type}-{booking_code}"
    payment_status = "SUCCEEDED" if status in {"PAID", "PAID_DEMO", "PAID_VNPAY", "SUCCEEDED", "CONFIRMED"} else (
        "FAILED" if status in {"FAILED", "PAYMENT_FAILED"} else "PENDING"
    )
    payment_doc = {
        "_id": payment_id,
        "transactionCode": transaction_code,
        "bookingId": booking_id,
        "bookingCode": booking_code,
        "orderType": order_type,
        "provider": provider or booking.get("paymentProvider") or "DEMO",
        "userId": booking.get("userId"),
        "amount": amount,
        "currency": booking.get("currency", "VND"),
        "status": payment_status,
        "createdAt": booking.get("paymentInitiatedAt") or booking.get("createdAt") or now,
        "updatedAt": now,
    }
    if paid_at or payment_status == "SUCCEEDED":
        payment_doc["paidAt"] = paid_at or booking.get("paidAt") or now
    if failure_reason:
        payment_doc["failureReason"] = str(failure_reason)
    db.payments.update_one({"_id": payment_id}, {"$set": payment_doc}, upsert=True)

    if payment_status == "SUCCEEDED":
        ticket_code = booking.get("ticketCode")
        qr_payload = booking.get("qrPayload")
        if ticket_code and qr_payload:
            ticket_id = f"TICKET-{order_type}-{booking_code}"
            ticket_doc = {
                "_id": ticket_id,
                "ticketCode": ticket_code,
                "bookingId": booking_id,
                "bookingCode": booking_code,
                "orderType": order_type,
                "transportType": order_type,
                "tripCode": booking.get("flightCode") or booking.get("trainCode"),
                "passengers": booking.get("passengers", []),
                "seatNumbers": booking.get("seatNumbers", []),
                "seatClass": booking.get("seatClass"),
                "qrPayload": qr_payload,
                "status": "ISSUED",
                "issuedAt": paid_at or booking.get("paidAt") or now,
            }
            db.tickets.update_one({"_id": ticket_id}, {"$set": ticket_doc}, upsert=True)
    return payment_doc
