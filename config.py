"""Connection settings. Override any of these with environment variables."""
import os

# PostgreSQL holds the relational core (users, restaurants, hours, reviews, stats).
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/kent_eats"
)

# MongoDB holds locations (GeoJSON), menus (documents) and the activity log.
MONGODB_URI = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DB = os.environ.get("MONGODB_DB", "kent_eats")

# Optional: a read-only Mongo account used only by the Reports page (see README).
MONGODB_REPORTS_URI = os.environ.get("MONGODB_REPORTS_URI", MONGODB_URI)

SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")

# Local time zone used for "open now" and for the hour-of-day report.
LOCAL_TZ = "America/New_York"
