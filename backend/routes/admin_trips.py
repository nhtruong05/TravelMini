"""
admin_trips.py — Quản lý chuyến chạy / lịch chạy (Trip Management)
Hỗ trợ 3 loại: BUS (trips), FLIGHT (flight_trips), TRAIN (rail_trips)
"""

import re
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, request

from routes.admin_compat import mongo
from routes.admin_auth_guard import admin_required
from routes.admin_pagination import paginate
from routes.admin_response import error_response, success_response
from routes.admin_helpers import id_query, id_variants, find_by_id

admin_trips_bp = Blueprint("admin_trips", __name__)

VALID_SERVICE_TYPES = {"BUS", "FLIGHT", "TRAIN"}
VALID_STATUSES = {"SCHEDULED", "RUNNING", "COMPLETED", "CANCELLED"}

# Mapping collection: serviceType → (trip_col, booking_col)
TRIP_COLLECTIONS = {
    "BUS":    ("trips",        "bookings"),
    "FLIGHT": ("flight_trips", "bookings"),
    "TRAIN":  ("rail_trips",   "bookings"),
}

# Trạng thái hợp lệ có thể chuyển sang
STATUS_TRANSITIONS = {
    "SCHEDULED":  {"RUNNING", "CANCELLED"},
    "RUNNING":    {"COMPLETED"},
    "COMPLETED":  set(),
    "CANCELLED":  set(),
}

# Các trường được bảo vệ khi đã có vé xác nhận
PROTECTED_FIELDS = {"departureTime", "arrivalTime", "routeId", "vehicleId", "basePrice"}

BOOKING_CONFIRMED_STATUSES = {"CONFIRMED", "PAID", "COMPLETED", "TICKET_ISSUED", "PAID_DEMO"}
VN_TZ = timezone(timedelta(hours=7))


def find_transport_location(location_id):
    """Resolve a bus location, airport, or rail station from its source collection."""
    location = find_by_id(mongo.db.locations, location_id) or mongo.db.locations.find_one({"code": str(location_id)})
    if location:
        return location
    for collection_name in ("flight_airports", "rail_stations"):
        location = find_by_id(mongo.db[collection_name], location_id) or mongo.db[collection_name].find_one({"code": str(location_id)})
        if location:
            return location
    return None


def parse_local_datetime(value):
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=VN_TZ)
    return parsed.astimezone(VN_TZ)


def booking_query_for_trip(service_type, trip):
    if service_type == "FLIGHT":
        return {"orderType": "FLIGHT", "flightCode": trip.get("flightCode")}
    if service_type == "TRAIN":
        return {"orderType": "TRAIN", "trainCode": trip.get("trainCode")}
    return {"orderType": "BUS", "tripId": {"$in": id_variants(str(trip.get("_id", "")))}}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_object_id(value):
    try:
        return ObjectId(value)
    except (InvalidId, TypeError, ValueError):
        return None


def id_variants(value):
    """Return string and ObjectId alternatives for existing and newly seeded records."""
    value = str(value)
    parsed = to_object_id(value)
    return [value, parsed] if parsed is not None else [value]


def get_trip_col(service_type):
    return TRIP_COLLECTIONS[service_type][0]


def get_booking_col(service_type):
    return TRIP_COLLECTIONS[service_type][1]


def count_confirmed_bookings(service_type, trip_id_str):
    trip = find_by_id(mongo.db[get_trip_col(service_type)], trip_id_str)
    if not trip:
        return 0
    query = booking_query_for_trip(service_type, trip)
    return mongo.db[get_booking_col(service_type)].count_documents({
        **query, "status": {"$in": list(BOOKING_CONFIRMED_STATUSES)}
    })


def count_total_bookings(service_type, trip_id_str):
    trip = find_by_id(mongo.db[get_trip_col(service_type)], trip_id_str)
    if not trip:
        return 0
    return mongo.db[get_booking_col(service_type)].count_documents(booking_query_for_trip(service_type, trip))


def count_confirmed_seats(service_type, trip_id_str):
    trip = find_by_id(mongo.db[get_trip_col(service_type)], trip_id_str)
    if not trip:
        return 0
    query = booking_query_for_trip(service_type, trip)
    query["status"] = {"$in": list(BOOKING_CONFIRMED_STATUSES)}
    total = 0
    for booking in mongo.db[get_booking_col(service_type)].find(query, {"passengers": 1, "seatIds": 1, "passengerCount": 1}):
        if isinstance(booking.get("seatIds"), list) and booking["seatIds"]:
            total += len(booking["seatIds"])
        elif isinstance(booking.get("passengers"), list) and booking["passengers"]:
            total += len(booking["passengers"])
        else:
            total += int(booking.get("passengerCount", 1) or 1)
    return total

def get_trip_code(trip):
    return (
        trip.get("tripCode") or trip.get("flightNumber") or trip.get("flightCode")
        or trip.get("trainNumber") or trip.get("trainCode") or trip.get("serviceNumber") or ""
    )


def auto_generate_trip_code(service_type, route):
    if service_type != "BUS":
        return None
    origin_id = str(route.get("originLocationId") or route.get("originCode") or "")
    dest_id = str(route.get("destinationLocationId") or route.get("destinationCode") or "")
    origin = find_by_id(mongo.db.locations, origin_id) or mongo.db.locations.find_one({"code": origin_id})
    dest = find_by_id(mongo.db.locations, dest_id) or mongo.db.locations.find_one({"code": dest_id})
    orig_code = (origin or {}).get("code") or origin_id[:4].upper()
    dest_code = (dest or {}).get("code") or dest_id[:4].upper()
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"BUS-{orig_code}-{dest_code}-{date_str}"
    pattern = re.compile(f"^{re.escape(prefix)}-")
    existing = mongo.db.trips.find({"tripCode": pattern}, {"tripCode": 1})
    seqs = []
    for doc in existing:
        parts = str(doc.get("tripCode", "")).rsplit("-", 1)
        if len(parts) == 2 and parts[1].isdigit():
            seqs.append(int(parts[1]))
    return f"{prefix}-{(max(seqs) + 1) if seqs else 1:03d}"


def _iso_or_value(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def serialize_trip(trip, service_type, include_bookings=False):
    trip_id_str = str(trip["_id"])
    _, booking_col = TRIP_COLLECTIONS[service_type]
    booked_count = count_confirmed_seats(service_type, trip_id_str)

    route_id = str(trip.get("routeId") or "")
    route = find_by_id(mongo.db.routes, route_id) if route_id else None
    origin = (route or {}).get("originName") or trip.get("originName")
    destination = (route or {}).get("destinationName") or trip.get("destinationName")
    if not origin and route:
        loc = find_transport_location(route.get("originLocationId") or route.get("originCode", ""))
        origin = (loc or {}).get("name")
    if not destination and route:
        loc = find_transport_location(route.get("destinationLocationId") or route.get("destinationCode", ""))
        destination = (loc or {}).get("name")

    provider_id = str(trip.get("providerId") or "")
    provider = find_by_id(mongo.db.providers, provider_id) if provider_id else None
    dep = trip.get("departureAt") or trip.get("departureTime")
    arr = trip.get("arrivalAt") or trip.get("arrivalTime")
    if isinstance(dep, str) and trip.get("departureDate") and len(dep) <= 8:
        dep = f"{trip.get('departureDate')}T{dep}"
    if isinstance(arr, str) and trip.get("arrivalDate") and len(arr) <= 8:
        arr = f"{trip.get('arrivalDate')}T{arr}"
    if not dep and trip.get("departureDate"):
        dep = f"{trip.get('departureDate')}T{trip.get('departureTimeOfDay') or '00:00'}"
    if not arr and trip.get("arrivalDate"):
        arr = f"{trip.get('arrivalDate')}T{trip.get('arrivalTimeOfDay') or '00:00'}"

    available = int(trip.get("availableSeats", 0) or 0)
    seat_capacity = int(trip.get("seatCapacity", 0) or (available + booked_count))
    if seat_capacity < available + booked_count:
        seat_capacity = available + booked_count
    if not seat_capacity:
        seat_capacity = int(trip.get("seatCapacity", 0) or 0)
    remaining = available if "availableSeats" in trip else max(seat_capacity - booked_count, 0)
    created = trip.get("createdAt") or trip.get("created_at")
    updated = trip.get("updatedAt") or trip.get("updated_at")

    data = {
        "id": trip_id_str,
        "serviceType": service_type,
        "tripCode": get_trip_code(trip),
        "routeId": route_id,
        "originName": origin or trip.get("originCode", ""),
        "destinationName": destination or trip.get("destinationCode", ""),
        "providerId": provider_id,
        "providerName": (provider or {}).get("name") or trip.get("provider") or trip.get("airline") or trip.get("operator"),
        "vehicleId": trip.get("vehicleId"),
        "departureTime": _iso_or_value(dep),
        "arrivalTime": _iso_or_value(arr),
        "basePrice": trip.get("basePrice", trip.get("price", 0)),
        "seatCapacity": seat_capacity,
        "bookedCount": booked_count,
        "remaining": remaining,
        "status": trip.get("status", "SCHEDULED"),
        "createdAt": _iso_or_value(created),
        "updatedAt": _iso_or_value(updated),
    }

    if include_bookings:
        booking_query = booking_query_for_trip(service_type, trip)
        raw_bookings = list(mongo.db[booking_col].find(booking_query).sort("createdAt", -1).limit(50))
        bookings_out = []
        for booking in raw_bookings:
            created_at = booking.get("createdAt") or booking.get("created_at")
            bookings_out.append({
                "id": str(booking.get("_id", "")),
                "bookingCode": booking.get("bookingCode") or booking.get("booking_code") or str(booking.get("_id", ""))[:8].upper(),
                "passengerName": booking.get("passengerName") or booking.get("passenger_name") or booking.get("contactName") or ((booking.get("passengers") or [{}])[0].get("fullName")),
                "phone": booking.get("phone") or booking.get("contactPhone") or ((booking.get("passengers") or [{}])[0].get("phone")),
                "status": booking.get("status"),
                "finalAmount": booking.get("finalAmount") or booking.get("final_amount") or booking.get("totalAmount") or 0,
                "createdAt": _iso_or_value(created_at),
            })
        data["bookings"] = bookings_out
        data["totalBookings"] = count_total_bookings(service_type, trip_id_str)
    return data


def build_query(args):
    clauses = []
    status = args.get("status", "").strip().upper()
    if status:
        if status not in VALID_STATUSES:
            return None, "Trạng thái chuyến không hợp lệ"
        clauses.append({"status": status})

    route_id = args.get("routeId", "").strip()
    if route_id:
        clauses.append({"routeId": {"$in": id_variants(route_id)}})

    provider_id = args.get("supplierId", "").strip()
    if provider_id:
        clauses.append({"providerId": {"$in": id_variants(provider_id)}})

    date_from = args.get("dateFrom", "").strip()
    date_to = args.get("dateTo", "").strip()
    if date_from or date_to:
        parsed_from = parsed_to = None
        if date_from:
            try:
                parsed_from = datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                return None, "Ngày bắt đầu phải có định dạng YYYY-MM-DD"
        if date_to:
            try:
                parsed_to = datetime.strptime(date_to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                return None, "Ngày kết thúc phải có định dạng YYYY-MM-DD"
        if parsed_from and parsed_to and parsed_from > parsed_to:
            return None, "Ngày bắt đầu không được sau ngày kết thúc"
        dt_filter = {}
        str_filter = {}
        if parsed_from:
            dt_filter["$gte"] = parsed_from
            str_filter["$gte"] = date_from
        if parsed_to:
            dt_filter["$lt"] = parsed_to + timedelta(days=1)
            str_filter["$lte"] = date_to
        clauses.append({"$or": [
            {"departureTime": dt_filter}, {"departureAt": dt_filter},
            {"departureDate": str_filter},
        ]})

    search = args.get("search", "").strip()
    if search:
        pattern = re.compile(re.escape(search), re.IGNORECASE)
        clauses.append({"$or": [
            {"tripCode": pattern}, {"flightNumber": pattern}, {"flightCode": pattern},
            {"trainNumber": pattern}, {"trainCode": pattern}, {"serviceNumber": pattern},
        ]})
    if not clauses:
        return {}, None
    return {"$and": clauses} if len(clauses) > 1 else clauses[0], None


# ---------------------------------------------------------------------------
# GET /api/admin/trips — Danh sách chuyến
# ---------------------------------------------------------------------------

@admin_trips_bp.route("", methods=["GET"])
@admin_required
def list_trips():
    try:
        page = max(int(request.args.get("page", 1)), 1)
        limit = min(max(int(request.args.get("limit", 10)), 1), 100)
    except ValueError:
        return error_response("Trang và số dòng mỗi trang phải là số nguyên", 400)
    service_type = request.args.get("serviceType", "").strip().upper()
    if service_type and service_type not in VALID_SERVICE_TYPES:
        return error_response("Loại phương tiện không hợp lệ", 400)

    query, error = build_query(request.args)
    if error:
        return error_response(error, 400)

    if service_type and service_type in VALID_SERVICE_TYPES:
        # Lấy từ đúng collection
        trip_col = get_trip_col(service_type)
        result = paginate(mongo.db[trip_col], query, page, limit, "departureTime", 1)
        if service_type == "BUS" and not result["items"]:
            result = paginate(mongo.db[trip_col], query, page, limit, "departureAt", 1)
        result["items"] = [serialize_trip(t, service_type) for t in result["items"]]
    else:
        # Fetch enough sorted records from each collection for an accurate merged page.
        offset = (page - 1) * limit
        fetch_limit = offset + limit
        all_trips = []
        total = 0
        for stype in ["BUS", "FLIGHT", "TRAIN"]:
            col = get_trip_col(stype)
            collection = mongo.db[col]
            total += collection.count_documents(query)
            sort_field = "departureAt" if stype == "BUS" else "departureTime"
            trips = list(collection.find(query).sort(sort_field, 1).limit(fetch_limit))
            all_trips.extend((trip, stype) for trip in trips)

        all_trips.sort(key=lambda item: (
            (item[0].get("departureAt") or item[0].get("departureTime") or item[0].get("departureDate") or "").isoformat()
            if hasattr(item[0].get("departureAt") or item[0].get("departureTime") or item[0].get("departureDate"), "isoformat")
            else str(item[0].get("departureAt") or item[0].get("departureTime") or item[0].get("departureDate") or "")
        ))
        page_trips = all_trips[offset:offset + limit]
        result = {
            "items": [serialize_trip(trip, stype) for trip, stype in page_trips],
            "total": total,
            "page": page,
            "limit": limit,
            "total_pages": max((total + limit - 1) // limit, 1),
        }

    return success_response(data=result)


# ---------------------------------------------------------------------------
# POST /api/admin/trips — Tạo chuyến mới
# ---------------------------------------------------------------------------

@admin_trips_bp.route("", methods=["POST"])
@admin_required
def create_trip():
    data = request.get_json(silent=True) or {}
    service_type = str(data.get("serviceType", "")).strip().upper()
    if service_type not in VALID_SERVICE_TYPES:
        return error_response("Loại phương tiện không hợp lệ. Dùng BUS, FLIGHT hoặc TRAIN", 400)

    route_id = str(data.get("routeId", "")).strip()
    route = find_by_id(mongo.db.routes, route_id)
    if not route:
        return error_response("Tuyến không tồn tại", 404)
    if route.get("status", "ACTIVE") != "ACTIVE":
        return error_response("Tuyến đang tạm ngừng, không thể tạo chuyến", 400)
    route_type = str(route.get("serviceType") or route.get("transport") or "BUS").upper()
    if route_type != service_type:
        return error_response("Loại phương tiện không khớp với tuyến đã chọn", 400)

    provider_id = str(data.get("supplierId", "")).strip()
    provider = find_by_id(mongo.db.providers, provider_id)
    if not provider or provider.get("status", "ACTIVE") != "ACTIVE":
        return error_response("Nhà cung cấp không tồn tại hoặc đang tạm ngừng", 400)
    provider_type = str(provider.get("type") or provider.get("transport") or "").upper()
    if provider_type and provider_type != service_type:
        return error_response("Loại nhà cung cấp không khớp với loại phương tiện", 400)
    if str(route.get("supplierId") or route.get("providerId") or "") != provider_id:
        return error_response("Nhà cung cấp không khớp với tuyến đã chọn", 400)

    dep_raw, arr_raw = data.get("departureTime"), data.get("arrivalTime")
    if not dep_raw or not arr_raw:
        return error_response("Vui lòng nhập giờ khởi hành và giờ đến", 400)
    try:
        dep_local = parse_local_datetime(dep_raw)
        arr_local = parse_local_datetime(arr_raw)
    except (TypeError, ValueError):
        return error_response("Định dạng thời gian không hợp lệ (dùng ISO 8601)", 400)
    if dep_local >= arr_local:
        return error_response("Giờ khởi hành phải trước giờ đến", 400)

    try:
        base_price = int(round(float(data.get("basePrice", 0))))
        seat_capacity = int(data.get("seatCapacity", 0))
    except (TypeError, ValueError):
        return error_response("Giá hoặc sức chứa không hợp lệ", 400)
    if base_price <= 0 or seat_capacity <= 0:
        return error_response("Giá và sức chứa phải lớn hơn 0", 400)

    origin_id = str(route.get("originLocationId") or route.get("originCode") or "")
    destination_id = str(route.get("destinationLocationId") or route.get("destinationCode") or "")
    origin_doc = find_transport_location(origin_id)
    destination_doc = find_transport_location(destination_id)
    if not origin_doc or not destination_doc:
        return error_response("Không tìm thấy thông tin điểm đi hoặc điểm đến của tuyến", 400)

    now = datetime.now(timezone.utc)
    dep_utc = dep_local.astimezone(timezone.utc)
    arr_utc = arr_local.astimezone(timezone.utc)
    origin_code = str(origin_doc.get("code") or origin_id)
    destination_code = str(destination_doc.get("code") or destination_id)
    origin_name = str(origin_doc.get("name") or route.get("originName") or origin_code)
    destination_name = str(destination_doc.get("name") or route.get("destinationName") or destination_code)
    origin_city = str(origin_doc.get("city") or "")
    destination_city = str(destination_doc.get("city") or "")
    duration_minutes = max(1, int((arr_utc - dep_utc).total_seconds() // 60))

    doc = {
        "routeId": route_id,
        "providerId": provider_id,
        "departureTime": dep_utc,
        "arrivalTime": arr_utc,
        "departureAt": dep_utc,
        "arrivalAt": arr_utc,
        "basePrice": base_price,
        "seatCapacity": seat_capacity,
        "status": "SCHEDULED",
        "createdAt": now,
        "updatedAt": now,
        "originCode": origin_code,
        "destinationCode": destination_code,
        "originName": origin_name,
        "destinationName": destination_name,
        "originCity": origin_city,
        "destinationCity": destination_city,
        "departureDate": dep_local.date().isoformat(),
        "arrivalDate": arr_local.date().isoformat(),
        "departureHour": dep_local.hour,
        "durationMinutes": duration_minutes,
    }

    trip_collection = mongo.db[get_trip_col(service_type)]
    generated_seats = []

    if service_type == "BUS":
        vehicle_type = str(data.get("vehicleType") or "Xe giường nằm đơn").strip()
        vehicle_key = vehicle_type.casefold()
        if "limousine" in vehicle_key:
            seat_kind, columns, decks = "LIMOUSINE_SEAT", 3, 1
        elif "đôi" in vehicle_key or "double" in vehicle_key:
            seat_kind, columns, decks = "SLEEPER_DOUBLE", 2, 2
        else:
            seat_kind, columns, decks = "SLEEPER_SINGLE", 3, 2

        trip_code = auto_generate_trip_code("BUS", route)
        doc.update({
            "_id": trip_code,
            "tripCode": trip_code,
            "transport": "BUS",
            "provider": provider.get("name", "Nhà xe"),
            "providerLogoText": str(provider.get("name", "TM"))[:2].upper(),
            "vehicleType": vehicle_type,
            "seatLayout": seat_kind,
            "seatType": seat_kind,
        })
        vehicle_id = str(data.get("vehicleId", "")).strip()
        if vehicle_id:
            doc["vehicleId"] = vehicle_id
        else:
            vehicle_id = f"ADMIN-{provider_id}-{trip_code}"
            doc["vehicleId"] = vehicle_id
        provider_code = str(data.get("providerTripCode", "")).strip()
        if provider_code:
            doc["providerTripCode"] = provider_code

        # Create physical seat documents so the customer API can calculate availability.
        remaining = seat_capacity
        seat_index = 1
        for deck in range(1, decks + 1):
            seats_this_deck = (remaining + (decks - deck)) // (decks - deck + 1)
            remaining -= seats_this_deck
            for local_index in range(seats_this_deck):
                row = local_index // columns + 1
                column = local_index % columns + 1
                prefix = "L" if seat_kind == "LIMOUSINE_SEAT" else ("D" if seat_kind == "SLEEPER_DOUBLE" else "A")
                seat_number = f"{prefix}{seat_index:02d}"
                generated_seats.append({
                    "_id": f"{trip_code}-{seat_number}",
                    "tripId": trip_code,
                    "seatNumber": seat_number,
                    "seatType": seat_kind,
                    "row": row,
                    "column": column,
                    "deck": deck,
                    "coach": "A",
                    "status": "AVAILABLE",
                    "holdId": None,
                    "heldUntil": None,
                    "demoSeed": False,
                })
                seat_index += 1

    elif service_type == "FLIGHT":
        flight_number = str(data.get("flightNumber", "")).strip().upper()
        if not flight_number:
            return error_response("Vui lòng nhập số hiệu chuyến bay", 400)
        flight_prefix = f"TMF-{origin_code}-{destination_code}-{dep_local:%Y%m%d}-{flight_number}"
        sequence = trip_collection.count_documents({"flightCode": {"$regex": f"^{re.escape(flight_prefix)}"}}) + 1
        flight_code = f"{flight_prefix}-{sequence:02d}"
        doc.update({
            "transport": "FLIGHT",
            "flightNumber": flight_number,
            "flightCode": flight_code,
            "airline": provider.get("name", "Hãng bay mô phỏng"),
            "airlineCode": str(provider.get("code") or "TM")[:3].upper(),
            "originCode": origin_code,
            "originName": origin_name,
            "originCity": origin_city,
            "destinationCode": destination_code,
            "destinationName": destination_name,
            "destinationCity": destination_city,
            "departureDate": dep_local.date().isoformat(),
            "departureTime": dep_local.strftime("%H:%M"),
            "arrivalDate": arr_local.date().isoformat(),
            "arrivalTime": arr_local.strftime("%H:%M"),
            "durationMinutes": duration_minutes,
            "stops": max(0, int(data.get("stops", 0) or 0)),
            "availableSeats": seat_capacity,
        })

    elif service_type == "TRAIN":
        train_number = str(data.get("trainNumber", "")).strip().upper()
        if not train_number:
            return error_response("Vui lòng nhập số hiệu tàu", 400)
        train_prefix = f"TMR-{origin_code}-{destination_code}-{dep_local:%Y%m%d}-{train_number}"
        sequence = trip_collection.count_documents({"trainCode": {"$regex": f"^{re.escape(train_prefix)}"}}) + 1
        train_code = f"{train_prefix}-{sequence:02d}"
        train_type = str(data.get("trainType") or "STANDARD").strip().upper()
        doc.update({
            "transport": "TRAIN",
            "trainNumber": train_number,
            "trainCode": train_code,
            "trainType": train_type,
            "trainTypeLabel": str(data.get("trainTypeLabel") or ("Tàu cao tốc (DEMO)" if train_type == "HIGH_SPEED_DEMO" else "Tàu hỏa (DEMO)")),
            "operator": provider.get("name", "Đường sắt mô phỏng"),
            "serviceNumber": train_number,
            "originCode": origin_code,
            "originName": origin_name,
            "originCity": origin_city,
            "destinationCode": destination_code,
            "destinationName": destination_name,
            "destinationCity": destination_city,
            "departureDate": dep_local.date().isoformat(),
            "departureTime": dep_local.strftime("%H:%M"),
            "arrivalDate": arr_local.date().isoformat(),
            "arrivalTime": arr_local.strftime("%H:%M"),
            "durationMinutes": duration_minutes,
            "availableSeats": seat_capacity,
        })

    inserted_id = None
    try:
        result = trip_collection.insert_one(doc)
        inserted_id = result.inserted_id
        if generated_seats:
            mongo.db.seats.insert_many(generated_seats, ordered=True)
    except Exception as exc:
        if inserted_id is not None:
            trip_collection.delete_one({"_id": inserted_id})
            if generated_seats:
                mongo.db.seats.delete_many({"tripId": str(doc.get("_id"))})
        return error_response(f"Không thể tạo chuyến hoặc sơ đồ ghế: {str(exc)}", 409)

    return success_response(
        data={"id": str(inserted_id), "tripCode": get_trip_code(doc), "generatedSeats": len(generated_seats)},
        message="Tạo chuyến thành công",
        status_code=201,
    )


# ---------------------------------------------------------------------------
# GET /api/admin/trips/<id> — Chi tiết chuyến
# ---------------------------------------------------------------------------

@admin_trips_bp.route("/<trip_id>", methods=["GET"])
@admin_required
def get_trip(trip_id):
    service_type = request.args.get("serviceType", "").strip().upper()
    if service_type in VALID_SERVICE_TYPES:
        trip_col = get_trip_col(service_type)
        trip = find_by_id(mongo.db[trip_col], trip_id)
        if trip:
            return success_response(data=serialize_trip(trip, service_type, include_bookings=True))

    # Tìm trong cả 3 collection nếu không có serviceType
    for stype in ["BUS", "FLIGHT", "TRAIN"]:
        trip = find_by_id(mongo.db[get_trip_col(stype)], trip_id)
        if trip:
            return success_response(data=serialize_trip(trip, stype, include_bookings=True))

    return error_response("Chuyến không tồn tại", 404)


# ---------------------------------------------------------------------------
# PUT /api/admin/trips/<id> — Sửa thông tin chuyến
# ---------------------------------------------------------------------------

@admin_trips_bp.route("/<trip_id>", methods=["PUT"])
@admin_required
def update_trip(trip_id):
    data = request.get_json() or {}
    service_type = str(data.get("serviceType", "")).strip().upper()
    if service_type not in VALID_SERVICE_TYPES:
        return error_response("Vui lòng cung cấp serviceType hợp lệ (BUS/FLIGHT/TRAIN)", 400)

    trip_col = get_trip_col(service_type)
    trip = find_by_id(mongo.db[trip_col], trip_id)
    if not trip:
        return error_response("Chuyến không tồn tại", 404)

    if trip.get("status") in {"COMPLETED", "CANCELLED"}:
        return error_response("Không thể sửa chuyến đã hoàn thành hoặc đã hủy", 400)

    confirmed = count_confirmed_bookings(service_type, trip_id)
    blocked = []
    updates = {}

    # Kiểm tra từng trường được bảo vệ
    for field in PROTECTED_FIELDS:
        if field in data and confirmed > 0:
            blocked.append(field)

    if blocked:
        return error_response(
            f"Không thể sửa các trường sau vì đã có {confirmed} vé xác nhận: {', '.join(blocked)}. "
            "Vui lòng hủy hoặc xử lý booking trước.",
            409,
        )

    # Các trường có thể sửa tự do
    free_fields = {
        "FLIGHT": ["flightNumber"],
        "TRAIN": ["trainNumber"],
        "BUS": ["providerTripCode"],
    }
    for field in free_fields.get(service_type, []):
        if field in data:
            val = str(data[field]).strip()
            if val:
                updates[field] = val.upper() if field in {"flightNumber", "trainNumber"} else val

    # Các trường được bảo vệ: chỉ cập nhật nếu không có confirmed booking
    if confirmed == 0:
        if "departureTime" in data:
            try:
                updates["departureTime"] = datetime.fromisoformat(
                    str(data["departureTime"]).replace("Z", "+00:00")
                )
            except ValueError:
                return error_response("Định dạng departureTime không hợp lệ", 400)

        if "arrivalTime" in data:
            try:
                updates["arrivalTime"] = datetime.fromisoformat(
                    str(data["arrivalTime"]).replace("Z", "+00:00")
                )
            except ValueError:
                return error_response("Định dạng arrivalTime không hợp lệ", 400)

        if service_type == "BUS":
            if "departureTime" in updates:
                updates["departureAt"] = updates["departureTime"]
                updates["departureDate"] = updates["departureTime"].date().isoformat()
                updates["departureHour"] = updates["departureTime"].hour
            if "arrivalTime" in updates:
                updates["arrivalAt"] = updates["arrivalTime"]

        # Validate dep < arr
        dep = updates.get("departureTime", trip.get("departureTime") or trip.get("departureAt"))
        arr = updates.get("arrivalTime", trip.get("arrivalTime") or trip.get("arrivalAt"))
        if dep and arr and dep >= arr:
            return error_response("Giờ khởi hành phải trước giờ đến", 400)

        if "basePrice" in data:
            try:
                price = float(data["basePrice"])
            except (TypeError, ValueError):
                return error_response("Giá không hợp lệ", 400)
            if price <= 0:
                return error_response("Giá phải lớn hơn 0", 400)
            updates["basePrice"] = price

        if "seatCapacity" in data:
            try:
                cap = int(data["seatCapacity"])
            except (TypeError, ValueError):
                return error_response("Sức chứa không hợp lệ", 400)
            if cap <= 0:
                return error_response("Sức chứa phải lớn hơn 0", 400)
            updates["seatCapacity"] = cap

        if "routeId" in data:
            rid = str(data["routeId"]).strip()
            route = find_by_id(mongo.db.routes, rid)
            if not route or route.get("status") != "ACTIVE":
                return error_response("Tuyến không tồn tại hoặc đang tạm ngừng", 400)
            if str(route.get("serviceType") or route.get("transport") or "BUS").upper() != service_type:
                return error_response("Tuyến không khớp loại phương tiện", 400)
            if str(route.get("supplierId") or route.get("providerId", "")) != str(trip.get("providerId", "")):
                return error_response("Tuyến không thuộc nhà cung cấp của chuyến", 400)
            updates["routeId"] = rid

        if "vehicleId" in data and service_type == "BUS":
            updates["vehicleId"] = str(data["vehicleId"]).strip() or None

    if not updates:
        return error_response("Không có thông tin nào để cập nhật", 400)

    updates["updatedAt"] = datetime.now(timezone.utc)
    mongo.db[trip_col].update_one(id_query(trip_id), {"$set": updates})

    return success_response(message="Cập nhật chuyến thành công")


# ---------------------------------------------------------------------------
# PATCH /api/admin/trips/<id>/status — Đổi trạng thái chuyến
# ---------------------------------------------------------------------------

@admin_trips_bp.route("/<trip_id>/status", methods=["PATCH"])
@admin_required
def update_trip_status(trip_id):
    data = request.get_json() or {}
    service_type = str(data.get("serviceType", "")).strip().upper()
    if service_type not in VALID_SERVICE_TYPES:
        return error_response("Vui lòng cung cấp serviceType hợp lệ", 400)

    new_status = str(data.get("status", "")).strip().upper()
    if new_status not in VALID_STATUSES:
        return error_response(f"Trạng thái không hợp lệ. Dùng: {', '.join(VALID_STATUSES)}", 400)

    trip_col = get_trip_col(service_type)
    trip = find_by_id(mongo.db[trip_col], trip_id)
    if not trip:
        return error_response("Chuyến không tồn tại", 404)

    current_status = trip.get("status", "SCHEDULED")
    allowed_next = STATUS_TRANSITIONS.get(current_status, set())

    if new_status not in allowed_next:
        if not allowed_next:
            return error_response(f"Chuyến đang ở trạng thái '{current_status}', không thể thay đổi nữa", 400)
        return error_response(
            f"Không thể chuyển từ '{current_status}' sang '{new_status}'. "
            f"Trạng thái hợp lệ tiếp theo: {', '.join(allowed_next)}",
            400,
        )

    confirmed = count_confirmed_bookings(service_type, trip_id)
    mongo.db[trip_col].update_one(
        id_query(trip_id),
        {"$set": {"status": new_status, "updatedAt": datetime.now(timezone.utc)}},
    )

    extra = {}
    if new_status == "CANCELLED" and confirmed > 0:
        extra["warning"] = f"Có {confirmed} vé đã xác nhận. Vui lòng xử lý hoàn tiền cho khách hàng."
        extra["confirmedBookingCount"] = confirmed

    return success_response(message=f"Đã chuyển trạng thái sang '{new_status}'", **extra)
