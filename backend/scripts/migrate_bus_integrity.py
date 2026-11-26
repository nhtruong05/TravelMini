"""Safe index migration for Travel Mini bus booking.

Default mode is READ ONLY. Preview first:
    python scripts/migrate_bus_integrity.py
Apply only after a database backup:
    python scripts/migrate_bus_integrity.py --apply

This script changes indexes only. It does not modify booking/payment/seat documents.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app import db  # noqa: E402


def find_ticket_duplicates():
    return list(db.tickets.aggregate([
        {"$match": {"bookingId": {"$type": "string"}, "seatId": {"$type": "string"}}},
        {"$group": {
            "_id": {"bookingId": "$bookingId", "seatId": "$seatId"},
            "count": {"$sum": 1},
            "ticketIds": {"$push": "$_id"},
        }},
        {"$match": {"count": {"$gt": 1}}},
    ]))


def find_refund_payment_duplicates():
    return list(db.refunds.aggregate([
        {"$match": {"orderType": "BUS", "paymentId": {"$type": "string"}}},
        {"$group": {
            "_id": "$paymentId",
            "count": {"$sum": 1},
            "refundIds": {"$push": "$_id"},
        }},
        {"$match": {"count": {"$gt": 1}}},
    ]))


def find_booking_code_duplicates():
    return list(db.bookings.aggregate([
        {"$match": {"orderType": "BUS", "bookingCode": {"$type": "string"}}},
        {"$group": {"_id": "$bookingCode", "count": {"$sum": 1}, "ids": {"$push": "$_id"}}},
        {"$match": {"count": {"$gt": 1}}},
    ]))


def find_review_duplicates():
    return list(db.reviews.aggregate([
        {"$match": {"bookingId": {"$type": "string"}, "userId": {"$type": "string"}}},
        {"$group": {
            "_id": {"bookingId": "$bookingId", "userId": "$userId"},
            "count": {"$sum": 1},
        }},
        {"$match": {"count": {"$gt": 1}}},
    ]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Actually apply index changes")
    args = parser.parse_args()

    print("=" * 76)
    print("TRAVEL MINI - BUS INDEX MIGRATION")
    print("MODE:", "APPLY" if args.apply else "READ ONLY - DRY RUN")
    print("DATABASE:", db.name)
    print("=" * 76)

    seat_hold_indexes = db.seat_holds.index_information()
    ttl_indexes = [
        name for name, spec in seat_hold_indexes.items()
        if "expiresAt" in dict(spec.get("key", [])) and "expireAfterSeconds" in spec
    ]
    print("TTL indexes on seat_holds.expiresAt:", ttl_indexes or "none")

    ticket_duplicates = find_ticket_duplicates()
    print("Duplicate bookingId + seatId ticket pairs:", len(ticket_duplicates))
    for row in ticket_duplicates[:20]:
        print("  ", row)

    refund_duplicates = find_refund_payment_duplicates()
    print("Duplicate BUS refund paymentId values:", len(refund_duplicates))
    for row in refund_duplicates[:20]:
        print("  ", row)
    booking_code_duplicates = find_booking_code_duplicates()
    print("Duplicate BUS booking codes:", len(booking_code_duplicates))
    review_duplicates = find_review_duplicates()
    print("Duplicate user + booking reviews:", len(review_duplicates))

    if not args.apply:
        print("\nDry run complete. No database changes were made.")
        print("Back up the database, review duplicates, then rerun with --apply.")
        return 0

    blocked = False
    if ticket_duplicates:
        print("\nSTOP: ticket duplicates exist. Unique ticket index was NOT created.")
        blocked = True
    if refund_duplicates:
        print("\nSTOP: refund duplicates exist. Unique refund index was NOT created.")
        blocked = True
    if booking_code_duplicates:
        print("\nSTOP: booking code duplicates exist. Unique booking code index was NOT created.")
        blocked = True
    if review_duplicates:
        print("\nSTOP: review duplicates exist. Unique review index was NOT created.")
        blocked = True
    if blocked:
        print("\nMigration stopped. Resolve duplicate data and rerun --apply.")
        return 2

    for name in ttl_indexes:
        print("Dropping TTL index:", name)
        db.seat_holds.drop_index(name)

    db.seat_holds.create_index(
        [("status", 1), ("expiresAt", 1)],
        name="status_1_expiresAt_1",
        background=True,
    )
    db.bookings.create_index(
        [("holdId", 1), ("orderType", 1)],
        name="holdId_1_orderType_1",
        background=True,
    )
    db.bookings.create_index(
        [("status", 1), ("holdExpiresAt", 1)],
        name="status_1_holdExpiresAt_1",
        background=True,
    )
    db.payments.create_index(
        [("bookingId", 1), ("provider", 1), ("status", 1)],
        name="bookingId_1_provider_1_status_1",
        background=True,
    )

    if not ticket_duplicates:
        db.tickets.create_index(
            [("bookingId", 1), ("seatId", 1)],
            unique=True,
            partialFilterExpression={
                "bookingId": {"$type": "string"},
                "seatId": {"$type": "string"},
            },
            name="uniq_ticket_booking_seat",
            background=True,
        )
    if not refund_duplicates:
        db.refunds.create_index(
            [("orderType", 1), ("paymentId", 1)],
            unique=True,
            partialFilterExpression={
                "orderType": "BUS",
                "paymentId": {"$type": "string"},
            },
            name="uniq_bus_refund_payment",
            background=True,
        )
    if not booking_code_duplicates:
        db.bookings.create_index(
            [("orderType", 1), ("bookingCode", 1)],
            unique=True,
            partialFilterExpression={"orderType": "BUS", "bookingCode": {"$type": "string"}},
            name="uniq_bus_booking_code",
            background=True,
        )
    if not review_duplicates:
        db.reviews.create_index(
            [("bookingId", 1), ("userId", 1)],
            unique=True,
            partialFilterExpression={"bookingId": {"$type": "string"}, "userId": {"$type": "string"}},
            name="uniq_review_booking_user",
            background=True,
        )

    if blocked:
        print("\nMigration partially complete. Resolve duplicate data and rerun --apply.")
        return 2
    print("\nMigration complete. Index changes applied; documents were not modified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
