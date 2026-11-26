
import os
from datetime import timedelta

from dotenv import load_dotenv
from flask import Flask, jsonify
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from routes.refunds import refunds_bp

load_dotenv()

app = Flask(__name__)

CORS(
    app,
    resources={
        r"/api/*": {
            "origins": os.getenv("CORS_ORIGINS", "*").split(",")
        }
    }
)

app.config["JWT_SECRET_KEY"] = os.getenv(
    "JWT_SECRET_KEY",
    "change-this-secret-in-backend-env"
)

app.config["JWT_ACCESS_TOKEN_EXPIRES"] = timedelta(
    hours=int(os.getenv("JWT_ACCESS_TOKEN_HOURS", "8"))
)

jwt = JWTManager(app)

# MongoDB configuration
mongo_uri = os.getenv("MONGO_URI", "mongodb://localhost:27017/")
db_name = os.getenv("MONGO_DB_NAME", "travel_mini")

client = MongoClient(
    mongo_uri,
    serverSelectionTimeoutMS=5000,
    tz_aware=True
)

db = client[db_name]
app.config["DB"] = db

app.register_blueprint(refunds_bp)

@jwt.token_in_blocklist_loader
def is_token_revoked(jwt_header, jwt_payload):
    jti = jwt_payload.get("jti")
    return bool(
        jti and db.revoked_tokens.find_one(
            {"jti": jti},
            {"_id": 1}
        )
    )


# ==========================================
# USER MODULES
# ==========================================

from routes.auth import auth_bp  # noqa: E402
from routes.bus import bus_bp  # noqa: E402
from routes.flights import flights_bp  # noqa: E402
from routes.profile_history import profile_history_bp  # noqa: E402
from routes.trains import trains_bp  # noqa: E402


# ==========================================
# ADMIN MODULES
# ==========================================

from routes.admin_users import admin_users_bp  # noqa: E402
from routes.admin_bookings import admin_bookings_bp  # noqa: E402
from routes.admin_suppliers import admin_suppliers_bp  # noqa: E402
from routes.admin_locations import admin_locations_bp  # noqa: E402
from routes.admin_routes import admin_routes_bp  # noqa: E402
from routes.admin_trips import admin_trips_bp  # noqa: E402
from routes.admin_promotions import admin_promotions_bp  # noqa: E402
from routes.admin_reports import admin_reports_bp  # noqa: E402
from routes.admin_support import admin_support_bp  # noqa: E402
from routes.admin_cms import admin_cms_bp  # noqa: E402
from routes.admin_payments import admin_payments_bp  # noqa: E402


# ==========================================
# REGISTER USER BLUEPRINTS
# ==========================================

app.register_blueprint(auth_bp)
app.register_blueprint(bus_bp)
app.register_blueprint(flights_bp)
app.register_blueprint(profile_history_bp)
app.register_blueprint(trains_bp)


# ==========================================
# REGISTER ADMIN BLUEPRINTS
# ==========================================

app.register_blueprint(
    admin_users_bp,
    url_prefix="/api/admin/users"
)

app.register_blueprint(
    admin_bookings_bp,
    url_prefix="/api/admin/bookings"
)

app.register_blueprint(
    admin_suppliers_bp,
    url_prefix="/api/admin/suppliers"
)

app.register_blueprint(
    admin_locations_bp,
    url_prefix="/api/admin/locations"
)

app.register_blueprint(
    admin_routes_bp,
    url_prefix="/api/admin/routes"
)

app.register_blueprint(
    admin_trips_bp,
    url_prefix="/api/admin/trips"
)

app.register_blueprint(
    admin_promotions_bp,
    url_prefix="/api/admin/promotions"
)

app.register_blueprint(
    admin_reports_bp,
    url_prefix="/api/admin/reports"
)

app.register_blueprint(
    admin_support_bp,
    url_prefix="/api/admin/support"
)

app.register_blueprint(
    admin_cms_bp,
    url_prefix="/api/admin/cms"
)

app.register_blueprint(
    admin_payments_bp,
    url_prefix="/api/admin/payments"
)


# ==========================================
# HEALTH CHECK
# ==========================================

@app.get("/api/health")
def health_check():
    try:
        client.admin.command("ping")

        return jsonify({
            "success": True,
            "message": "Travel Mini API is running",
            "database": db.name,
            "mongodb": "connected"
        }), 200

    except PyMongoError:
        return jsonify({
            "success": False,
            "message": "Cannot connect to MongoDB"
        }), 503


# ==========================================
# HOME
# ==========================================

@app.get("/")
def home():
    return jsonify({
        "message": "Welcome to Travel Mini API",
        "modules": [
            "user",
            "admin",
            "bus",
            "flights",
            "trains"
        ]
    }), 200


if __name__ == "__main__":
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG", "false").lower() == "true",
        use_reloader=False,
    )
