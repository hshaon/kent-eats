"""Data-access layer 
"""
import json
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from peewee import JOIN, IntegrityError, fn
from pymongo.errors import PyMongoError, WriteError

import config
import mongo
from models import OpeningHours, Restaurant, RestaurantStats, Review, User, db

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Campus landmarks used as "where am I?" on the search page (approximate).
LANDMARKS = {
    "library": ("KSU University Library", -81.3436, 41.1465),
    "student_center": ("Kent Student Center", -81.3414, 41.1473),
    "tri_towers": ("Tri-Towers", -81.3381, 41.1513),
    "rec_center": ("Student Rec & Wellness Center", -81.3330, 41.1455),
    "downtown": ("Downtown Kent (Acorn Alley)", -81.3585, 41.1535),
}


class DataError(Exception):
    """A rule was broken. `message` is for users, `detail` is the raw DB text."""

    def __init__(self, message, detail=None):
        super().__init__(message)
        self.message = message
        self.detail = detail


class SimulatedFailure(Exception):
    pass


# Constraint name (from schema.sql) -> message shown to the user.
FRIENDLY = {
    "reviews_one_per_user": "You already reviewed this restaurant. Edit your existing review instead.",
    "reviews_rating_range": "Rating must be between 1 and 5.",
    "reviews_body_length": "Review text must be between 1 and 2000 characters.",
    "reviews_restaurant_fk": "This restaurant has reviews, so it cannot be deleted (ON DELETE RESTRICT).",
    "restaurants_name_unique": "A restaurant with that name already exists.",
    "restaurants_name_not_blank": "Restaurant name cannot be blank.",
    "restaurants_price_level_range": "Price level must be between 1 and 4.",
    "restaurants_owner_role": "The owner must be a user with role 'owner' or 'admin'.",
    "opening_hours_not_zero_length": "Opening and closing time cannot be the same.",
    "opening_hours_weekday_range": "Weekday must be between 0 (Monday) and 6 (Sunday).",
    "stats_sum_consistent": "Restaurant statistics would become inconsistent.",
}


def _friendly(exc):
    """Map a database error to a user message using the constraint's name."""
    text = str(exc).strip()
    # Peewee wraps the psycopg2 error; psycopg2 exposes the constraint name in .diag
    original = exc.args[0] if exc.args else None
    constraint = getattr(getattr(original, "diag", None), "constraint_name", None)
    if constraint in FRIENDLY:
        return DataError(FRIENDLY[constraint], detail=text)
    for name, message in FRIENDLY.items():
        if name in text:
            return DataError(message, detail=text)
    return DataError("The database rejected this change.", detail=text)


def _rows(sql, params=None):
    """Run a raw parameterized query (Chapter 2 style) and return dicts."""
    cursor = db.execute_sql(sql, params)
    columns = [c[0] for c in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def log_event(event_type, **fields):
    """Best effort: analytics must never break a real write."""
    try:
        doc = {"type": event_type, "ts": datetime.now(timezone.utc), **fields}
        mongo.get_db().activity_log.insert_one(doc)
    except PyMongoError:
        pass


def local_now():
    return datetime.now(ZoneInfo(config.LOCAL_TZ))


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
def login_choices(limit_students=15):
    staff = User.select().where(User.role != "student").order_by(User.role, User.id)
    students = User.select().where(User.role == "student").order_by(User.id).limit(limit_students)
    return [{"id": u.id, "name": u.name, "role": u.role} for u in list(staff) + list(students)]


def get_user(user_id):
    u = User.get_or_none(User.id == user_id)
    return None if u is None else {"id": u.id, "name": u.name, "role": u.role, "email": u.email}


def owners():
    q = User.select().where(User.role.in_(["owner", "admin"])).order_by(User.name)
    return [{"id": u.id, "name": u.name, "role": u.role} for u in q]


# ---------------------------------------------------------------------------
# "Open now" - raw SQL so the time logic is visible. Handles overnight hours
# (e.g. 16:00-02:00) by also checking yesterday's row after midnight.
# ---------------------------------------------------------------------------
OPEN_NOW_SQL = """
EXISTS (
    SELECT 1 FROM opening_hours h
    WHERE h.restaurant_id = r.id AND (
          (h.weekday = %(dow)s  AND h.opens < h.closes AND %(t)s >= h.opens AND %(t)s < h.closes)
       OR (h.weekday = %(dow)s  AND h.opens > h.closes AND %(t)s >= h.opens)
       OR (h.weekday = %(prev)s AND h.opens > h.closes AND %(t)s < h.closes)
    )
)"""

SEARCH_SQL = f"""
SELECT r.id, r.name, r.cuisine, r.price_level, r.accepts_flex, r.delivers,
       s.review_count, s.avg_rating,
       {OPEN_NOW_SQL} AS is_open
FROM restaurants r
LEFT JOIN restaurant_stats s ON s.restaurant_id = r.id
WHERE r.id = ANY(%(ids)s)
  AND (%(cuisine)s IS NULL OR r.cuisine = %(cuisine)s)
"""


def cuisines():
    q = Restaurant.select(Restaurant.cuisine).distinct().order_by(Restaurant.cuisine)
    return [r.cuisine for r in q]


def neighborhoods():
    return [{"id": d["_id"], "name": d["name"]}
            for d in mongo.get_db().neighborhoods.find({}, {"name": 1}).sort("name")]


def search(landmark="library", max_m=1000, cuisine=None, neighborhood=None,
           open_now=False, weekday=None, at_time=None, user_id=None):
    """Mongo finds what is NEAR; Postgres decides what is OPEN and how GOOD."""
    name, lon, lat = LANDMARKS.get(landmark, LANDMARKS["library"])
    now = local_now()
    weekday = now.weekday() if weekday is None else weekday
    at_time = at_time or now.time().replace(second=0, microsecond=0)
    mdb = mongo.get_db()

    # 1) MongoDB: optional neighborhood filter with $geoWithin
    geo_query = {}
    if neighborhood:
        hood = mdb.neighborhoods.find_one({"_id": neighborhood})
        if hood:
            inside = mdb.locations.find(
                {"location": {"$geoWithin": {"$geometry": hood["area"]}}}, {"_id": 1})
            geo_query = {"_id": {"$in": [d["_id"] for d in inside]}}

    # 2) MongoDB: $geoNear returns places sorted by distance, with the distance
    pipeline = [
        {"$geoNear": {
            "near": mongo.point(lon, lat),
            "distanceField": "distance_m",
            "maxDistance": int(max_m),
            "spherical": True,
            "query": geo_query,
        }},
        {"$project": {"distance_m": {"$round": ["$distance_m", 0]}, "name": 1}},
    ]
    nearby = list(mdb.locations.aggregate(pipeline))
    distance = {d["_id"]: d["distance_m"] for d in nearby}

    # 3) PostgreSQL: cuisine filter, ratings and open/closed for those ids
    params = {"ids": list(distance), "cuisine": cuisine or None,
              "dow": weekday, "prev": (weekday - 1) % 7, "t": at_time}
    rows = _rows(SEARCH_SQL, params) if distance else []
    for row in rows:
        row["distance_m"] = int(distance[row["id"]])
    if open_now:
        rows = [r for r in rows if r["is_open"]]
    rows.sort(key=lambda r: r["distance_m"])

    log_event("search", user_id=user_id, landmark=landmark, cuisine=cuisine or None,
              neighborhood=neighborhood or None, results=len(rows))

    shown_pipeline = json.loads(json.dumps(pipeline, default=str))
    return {
        "landmark": name,
        "weekday": weekday,
        "at_time": at_time,
        "results": rows,
        "explain": {
            "mongo_pipeline": json.dumps(shown_pipeline, indent=2),
            "sql": SEARCH_SQL.strip(),
            "sql_params": {k: str(v) if k != "ids" else v for k, v in params.items()},
        },
    }


def who_delivers(landmark):
    """$geoIntersects: which delivery-zone polygons contain this point?"""
    name, lon, lat = LANDMARKS.get(landmark, LANDMARKS["library"])
    zones = mongo.get_db().delivery_zones.find(
        {"area": {"$geoIntersects": {"$geometry": mongo.point(lon, lat)}}}, {"_id": 1})
    ids = [z["_id"] for z in zones]
    if not ids:
        return []
    q = Restaurant.select().where(Restaurant.id.in_(ids)).order_by(Restaurant.name)
    return [{"id": r.id, "name": r.name, "cuisine": r.cuisine} for r in q]


# ---------------------------------------------------------------------------
# Restaurants
# ---------------------------------------------------------------------------
def list_restaurants(owner_id=None):
    q = (Restaurant.select(Restaurant, RestaurantStats, User)
         .join(RestaurantStats, on=(RestaurantStats.restaurant == Restaurant.id), attr="st")
         .switch(Restaurant)
         .join(User, JOIN.LEFT_OUTER, on=(Restaurant.owner == User.id), attr="owner_user")
         .order_by(Restaurant.name))
    if owner_id is not None:
        q = q.where(Restaurant.owner == owner_id)
    out = []
    for r in q:
        owner_user = getattr(r, "owner_user", None)
        out.append({
            "id": r.id, "name": r.name, "cuisine": r.cuisine, "price_level": r.price_level,
            "owner_name": owner_user.name if owner_user and owner_user.id else None,
            "review_count": r.st.review_count,
            "avg_rating": r.st.avg_rating,
        })
    return out


def get_restaurant(restaurant_id):
    r = Restaurant.get_or_none(Restaurant.id == restaurant_id)
    if r is None:
        return None
    stats = RestaurantStats.get_or_none(RestaurantStats.restaurant == restaurant_id)
    hours = {h.weekday: h for h in OpeningHours.select().where(OpeningHours.restaurant == r.id)}
    mdb = mongo.get_db()
    location = mdb.locations.find_one({"_id": r.id}) or {}
    menu = mdb.menus.find_one({"_id": r.id}) or {"sections": []}
    menu.pop("_id", None)
    menu.pop("updated_at", None)
    now = local_now()
    open_now = _rows(f"SELECT {OPEN_NOW_SQL} AS is_open FROM restaurants r WHERE r.id = %(id)s",
                     {"id": r.id, "dow": now.weekday(), "prev": (now.weekday() - 1) % 7,
                      "t": now.time()})[0]["is_open"]
    coords = location.get("location", {}).get("coordinates", [None, None])
    return {
        "id": r.id, "name": r.name, "cuisine": r.cuisine, "price_level": r.price_level,
        "accepts_flex": r.accepts_flex, "delivers": r.delivers, "address": r.address,
        "owner_id": r.owner_id,
        "review_count": stats.review_count if stats else 0,
        "avg_rating": stats.avg_rating if stats else None,
        "hours": [{"weekday": d, "day": WEEKDAYS[d],
                   "opens": hours[d].opens if d in hours else None,
                   "closes": hours[d].closes if d in hours else None} for d in range(7)],
        "is_open": open_now,
        "lon": coords[0], "lat": coords[1],
        "menu": menu,
        "menu_json": json.dumps(menu, indent=2),
    }


def _validate_restaurant_form(data):
    try:
        price = int(data.get("price_level", ""))
        lon = float(data.get("lon", ""))
        lat = float(data.get("lat", ""))
    except ValueError:
        raise DataError("Price level must be a whole number and lon/lat must be numbers.")
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise DataError("Longitude must be -180..180 and latitude -90..90.")
    owner = data.get("owner_id") or None
    return {
        "name": (data.get("name") or "").strip(),
        "cuisine": (data.get("cuisine") or "").strip() or "Other",
        "price_level": price,  # range checked by the database CHECK constraint
        "accepts_flex": bool(data.get("accepts_flex")),
        "delivers": bool(data.get("delivers")),
        "address": (data.get("address") or "").strip() or None,
        "owner": int(owner) if owner else None,
    }, lon, lat


def create_restaurant(data):
    """Postgres row + stats row in one transaction, then the Mongo documents.

    Two databases cannot share one transaction, so if the Mongo write fails we
    undo the Postgres insert (a compensating action).
    """
    fields, lon, lat = _validate_restaurant_form(data)
    try:
        with db.atomic():
            r = Restaurant.create(created_at=datetime.now(), **fields)
            RestaurantStats.insert(restaurant=r.id).execute()
    except IntegrityError as e:
        raise _friendly(e)
    try:
        mdb = mongo.get_db()
        mdb.locations.insert_one({"_id": r.id, "name": r.name, "address": r.address,
                                  "location": mongo.point(lon, lat)})
        mdb.menus.insert_one({"_id": r.id, "sections": [], "updated_at": datetime.now(timezone.utc)})
        if r.delivers:
            mdb.delivery_zones.replace_one(
                {"_id": r.id}, {"_id": r.id, "area": mongo.circle_polygon(lon, lat, 2000)}, upsert=True)
    except PyMongoError as e:
        with db.atomic():
            RestaurantStats.delete().where(RestaurantStats.restaurant == r.id).execute()
            Restaurant.delete().where(Restaurant.id == r.id).execute()
        raise DataError("Could not save the location in MongoDB, so the restaurant was not created.",
                        detail=str(e))
    return r.id


def update_restaurant(restaurant_id, data):
    fields, lon, lat = _validate_restaurant_form(data)
    try:
        with db.atomic():
            Restaurant.update(**fields).where(Restaurant.id == restaurant_id).execute()
    except IntegrityError as e:
        raise _friendly(e)
    mdb = mongo.get_db()
    mdb.locations.update_one({"_id": restaurant_id},
                             {"$set": {"name": fields["name"], "address": fields["address"],
                                       "location": mongo.point(lon, lat)}}, upsert=True)
    if fields["delivers"]:
        mdb.delivery_zones.update_one(
            {"_id": restaurant_id},
            {"$setOnInsert": {"area": mongo.circle_polygon(lon, lat, 2000)}}, upsert=True)
    else:
        mdb.delivery_zones.delete_one({"_id": restaurant_id})


def set_hours(restaurant_id, rows):
    """Replace a restaurant's whole week atomically.

    rows: list of (weekday, "HH:MM", "HH:MM"); days not listed are closed.
    """
    parsed = []
    for weekday, opens, closes in rows:
        try:
            parsed.append({"restaurant": restaurant_id, "weekday": int(weekday),
                           "opens": time.fromisoformat(opens), "closes": time.fromisoformat(closes)})
        except ValueError:
            raise DataError(f"{WEEKDAYS[int(weekday)]}: times must look like 09:30.")
    try:
        with db.atomic():
            OpeningHours.delete().where(OpeningHours.restaurant == restaurant_id).execute()
            if parsed:
                OpeningHours.insert_many(parsed).execute()
    except IntegrityError as e:
        raise _friendly(e)


def set_menu(restaurant_id, menu_text):
    """The $jsonSchema validator on the menus collection checks the shape."""
    try:
        doc = json.loads(menu_text)
    except json.JSONDecodeError as e:
        raise DataError(f"Menu is not valid JSON: {e}")
    if not isinstance(doc, dict):
        raise DataError('Menu must be a JSON object like {"sections": [...]}')
    doc["updated_at"] = datetime.now(timezone.utc)
    try:
        mongo.get_db().menus.replace_one({"_id": restaurant_id}, doc, upsert=True)
    except WriteError as e:
        raise DataError("MongoDB rejected the menu: every section needs a name and items, and "
                        "every item needs a name and a non-negative price.",
                        detail=str(e.details.get("errInfo", e)) if e.details else str(e))


def delete_restaurant(restaurant_id):
    """Fails if the restaurant has reviews (RESTRICT); hours + stats CASCADE."""
    try:
        with db.atomic():
            hours = OpeningHours.select().where(OpeningHours.restaurant == restaurant_id).count()
            deleted = Restaurant.delete().where(Restaurant.id == restaurant_id).execute()
    except IntegrityError as e:
        raise _friendly(e)
    if deleted:
        mdb = mongo.get_db()
        for coll in ("locations", "menus", "delivery_zones"):
            mdb[coll].delete_one({"_id": restaurant_id})
    return {"deleted": deleted, "cascaded_hours": hours}


# ---------------------------------------------------------------------------
# Reviews - every write updates restaurant_stats in the SAME transaction
# ---------------------------------------------------------------------------
def get_reviews(restaurant_id, page=1, per_page=20):
    q = (Review.select(Review, User).join(User)
         .where(Review.restaurant == restaurant_id)
         .order_by(Review.created_at.desc(), Review.id.desc()))
    total = q.count()
    rows = [{"id": rv.id, "user_id": rv.user.id, "user": rv.user.name, "rating": rv.rating,
             "body": rv.body, "created_at": rv.created_at, "updated_at": rv.updated_at}
            for rv in q.paginate(page, per_page)]
    return {"rows": rows, "page": page, "pages": max(1, -(-total // per_page)), "total": total}


def get_user_review(user_id, restaurant_id):
    rv = Review.get_or_none((Review.user == user_id) & (Review.restaurant == restaurant_id))
    return None if rv is None else {"id": rv.id, "rating": rv.rating, "body": rv.body}


def _rating(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise DataError("Rating must be a whole number.")


def add_review(user_id, restaurant_id, rating, body, simulate_failure=False):
    rating = _rating(rating)  # range 1..5 is enforced by the database
    try:
        with db.atomic():
            Review.create(user=user_id, restaurant=restaurant_id, rating=rating,
                          body=(body or "").strip(), created_at=datetime.now())
            if simulate_failure:
                raise SimulatedFailure(
                    "Simulated crash after INSERT INTO reviews but before UPDATE restaurant_stats. "
                    "The transaction was rolled back: no review was saved and the stats did not change.")
            (RestaurantStats
             .update(review_count=RestaurantStats.review_count + 1,
                     rating_sum=RestaurantStats.rating_sum + rating)
             .where(RestaurantStats.restaurant == restaurant_id)
             .execute())
    except IntegrityError as e:
        raise _friendly(e)
    except SimulatedFailure as e:
        raise DataError(str(e))
    log_event("review", user_id=user_id, restaurant_id=restaurant_id, rating=rating)


def update_review(user_id, restaurant_id, rating, body):
    rating = _rating(rating)
    try:
        with db.atomic():
            # FOR UPDATE locks the row so two edits cannot both read the old rating
            old = (Review.select().where((Review.user == user_id) & (Review.restaurant == restaurant_id))
                   .for_update().get_or_none())
            if old is None:
                raise DataError("You have no review here to edit.")
            Review.update(rating=rating, body=(body or "").strip(), updated_at=datetime.now()) \
                  .where(Review.id == old.id).execute()
            RestaurantStats.update(rating_sum=RestaurantStats.rating_sum + (rating - old.rating)) \
                           .where(RestaurantStats.restaurant == restaurant_id).execute()
    except IntegrityError as e:
        raise _friendly(e)


def delete_review(user_id, restaurant_id):
    with db.atomic():
        old = (Review.select().where((Review.user == user_id) & (Review.restaurant == restaurant_id))
               .for_update().get_or_none())
        if old is None:
            raise DataError("You have no review here to delete.")
        Review.delete().where(Review.id == old.id).execute()
        RestaurantStats.update(review_count=RestaurantStats.review_count - 1,
                               rating_sum=RestaurantStats.rating_sum - old.rating) \
                       .where(RestaurantStats.restaurant == restaurant_id).execute()


def record_view(restaurant_id, user_id=None):
    log_event("view", user_id=user_id, restaurant_id=restaurant_id)


def count_reviews():
    return Review.select(fn.COUNT(Review.id)).scalar()
