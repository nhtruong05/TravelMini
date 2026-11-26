"""Compatibility adapter: admin routes share the existing Travel Mini MongoClient."""

class _MongoCompat:
    @property
    def db(self):
        # Import lazily because app.py imports these route modules during startup.
        from app import db
        return db


mongo = _MongoCompat()
