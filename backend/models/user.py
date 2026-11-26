from datetime import datetime, timezone
from werkzeug.security import generate_password_hash, check_password_hash


def create_user_document(name, email, password, phone=""):
    """Create a safe default customer document for the users collection."""
    now = datetime.now(timezone.utc)
    return {
        "name": str(name).strip(),
        "email": str(email).strip().lower(),
        "phone": str(phone or "").strip(),
        "password_hash": generate_password_hash(password),
        # Do not concatenate roles here: every registration creates a CUSTOMER.
        "role": "CUSTOMER",
        "created_at": now,
        "updated_at": now,
        "emailHistory": [],
    }


def verify_password(user, password):
    password_hash = (user or {}).get("password_hash")
    return bool(password_hash and check_password_hash(password_hash, password))
