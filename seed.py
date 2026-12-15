"""Rebuild both databases with demo data.
"""
import argparse
import random
import time as clock
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from faker import Faker

import config
import mongo
from models import OpeningHours, Restaurant, Review, User, db, init_db, load_schema

LOCAL = ZoneInfo(config.LOCAL_TZ)

NEIGHBORHOODS = {
    # slug: (name, west, south, east, north)
    "downtown": ("Downtown Kent", -81.3640, 41.1495, -81.3530, 41.1585),
    "campus": ("Kent State Campus", -81.3530, 41.1400, -81.3320, 41.1560),
    "east_main": ("East Main Street", -81.3320, 41.1440, -81.3120, 41.1540),
}

# name, cuisine, price, neighborhood, hours template, accepts FLEX, delivers
RESTAURANTS = [
    ("Acorn Street Pizza Co.", "Pizza", 2, "downtown", "late_night", True, True),
    ("Cuyahoga Coffee House", "Cafe", 1, "downtown", "cafe", True, False),
    ("Water Street Tavern", "American", 2, "downtown", "bar_food", False, False),
    ("Golden Flash Noodle Bar", "Asian", 2, "downtown", "lunch_dinner", False, True),
    ("Main & Water Taqueria", "Mexican", 1, "downtown", "late_night", False, True),
    ("River Bend Bistro", "American", 3, "downtown", "dinner", False, False),
    ("The Brick Oven Bakery", "Bakery", 1, "downtown", "breakfast", True, False),
    ("Little Saigon Kitchen", "Vietnamese", 2, "downtown", "lunch_dinner", False, False),
    ("Portage Burger Bar", "Burgers", 2, "downtown", "late_night", False, True),
    ("Kent Curry House", "Indian", 2, "downtown", "lunch_dinner", False, True),
    ("Fourth Street Sushi", "Japanese", 3, "downtown", "dinner", False, False),
    ("Flashes Grill", "Burgers", 1, "campus", "lunch_dinner", True, False),
    ("Hub Street Deli", "Sandwiches", 1, "campus", "lunch", True, False),
    ("Midnight Munchies", "American", 1, "campus", "overnight", True, True),
    ("Library Lane Espresso", "Cafe", 1, "campus", "cafe", True, False),
    ("Tri-Towers Wok", "Chinese", 1, "campus", "lunch_dinner", True, True),
    ("Esplanade Bagels", "Bakery", 1, "campus", "breakfast", True, False),
    ("Campus Pita Stop", "Mediterranean", 1, "campus", "lunch_dinner", True, False),
    ("Blue & Gold Smoothies", "Cafe", 1, "campus", "cafe", True, False),
    ("Risman Ramen", "Japanese", 2, "campus", "lunch_dinner", False, False),
    ("Summit Street Pizza", "Pizza", 1, "campus", "late_night", True, True),
    ("Green Plate Salads", "Healthy", 2, "campus", "lunch", True, False),
    ("Fairchild Diner", "Diner", 1, "east_main", "breakfast", False, False),
    ("East Main BBQ Pit", "BBQ", 2, "east_main", "lunch_dinner", False, True),
    ("Twin Lakes Thai", "Thai", 2, "east_main", "lunch_dinner", False, True),
    ("Brady Lake Fish Fry", "Seafood", 2, "east_main", "dinner", False, False),
    ("Tannery Park Pho", "Vietnamese", 2, "east_main", "lunch_dinner", False, False),
    ("Cascade Mediterranean Grill", "Mediterranean", 2, "east_main", "lunch_dinner", False, False),
    ("Lakeside Wings", "American", 2, "east_main", "late_night", False, True),
    ("Rockwell Taco Truck", "Mexican", 1, "east_main", "lunch", False, False),
]


def t(s):
    return time.fromisoformat(s)


# weekday (0=Mon) -> (opens, closes); missing day = closed; closes < opens = past midnight
HOURS = {
    "cafe": {d: ("07:00", "18:00") for d in range(5)} | {5: ("08:00", "16:00")},
    "breakfast": {d: ("06:30", "14:00") for d in range(7)},
    "lunch": {d: ("10:30", "16:00") for d in range(6)},
    "lunch_dinner": {d: ("11:00", "21:00") for d in range(7)} | {4: ("11:00", "22:30"), 5: ("11:00", "22:30")},
    "dinner": {d: ("16:30", "22:00") for d in range(1, 7)},
    "bar_food": {d: ("16:00", "02:00") for d in range(7)},
    "late_night": {d: ("11:00", "01:00") for d in range(7)} | {d: ("11:00", "03:00") for d in (3, 4, 5)},
    "overnight": {d: ("20:00", "04:00") for d in range(7)},
}

MENUS = {
    "Pizza": [
        {"name": "Pizzas", "items": [
            {"name": "Cheese Pizza", "price": 11.99, "sizes": {"small": 9.99, "large": 15.99}, "tags": ["vegetarian"]},
            {"name": "Pepperoni Pizza", "price": 13.49, "sizes": {"small": 10.99, "large": 17.49}},
            {"name": "Garden Veggie Pizza", "price": 13.99, "tags": ["vegetarian"],
             "toppings": ["peppers", "onions", "mushrooms", "olives"]}]},
        {"name": "Sides", "items": [
            {"name": "Garlic Knots (6)", "price": 4.99, "tags": ["vegetarian"]},
            {"name": "Wings (10)", "price": 12.99, "sauces": ["buffalo", "bbq", "garlic parm"]}]}],
    "Cafe": [
        {"name": "Coffee", "items": [
            {"name": "Latte", "price": 4.75, "options": ["oat milk", "extra shot", "vanilla"]},
            {"name": "Cold Brew", "price": 4.25, "options": ["sweet cream"]},
            {"name": "Chai", "price": 4.50, "tags": ["vegetarian"]}]},
        {"name": "Snacks", "items": [
            {"name": "Blueberry Muffin", "price": 3.25, "tags": ["vegetarian"]},
            {"name": "Avocado Toast", "price": 7.95, "tags": ["vegan"]}]}],
    "Mexican": [
        {"name": "Tacos", "items": [
            {"name": "Carnitas Taco", "price": 3.75, "spice": "medium"},
            {"name": "Veggie Taco", "price": 3.25, "tags": ["vegetarian"], "spice": "mild"},
            {"name": "Birria Tacos (3)", "price": 12.50, "spice": "hot"}]},
        {"name": "Plates", "items": [
            {"name": "Burrito Bowl", "price": 10.95, "proteins": ["chicken", "steak", "tofu"]}]}],
    "Japanese": [
        {"name": "Rolls", "items": [
            {"name": "California Roll", "price": 7.50, "pieces": 8},
            {"name": "Spicy Tuna Roll", "price": 9.50, "pieces": 8},
            {"name": "Avocado Roll", "price": 6.50, "pieces": 6, "tags": ["vegan"]}]},
        {"name": "Bowls", "items": [
            {"name": "Tonkotsu Ramen", "price": 14.00},
            {"name": "Miso Ramen", "price": 13.00, "tags": ["vegetarian"]}]}],
}
GENERIC_MENU = [
    {"name": "Mains", "items": [
        {"name": "House Special", "price": 12.99},
        {"name": "Vegetarian Plate", "price": 10.49, "tags": ["vegetarian"]},
        {"name": "Kids Meal", "price": 6.99}]},
    {"name": "Drinks", "items": [
        {"name": "Fountain Drink", "price": 2.29, "refills": True},
        {"name": "Iced Tea", "price": 2.49}]},
]

REVIEW_TEXT = {
    1: ["Would not come back.", "Cold food and a long wait.", "Order was wrong twice.", "Very disappointing."],
    2: ["Pretty meh.", "Overpriced for what you get.", "Service was slow.", "Not bad, not good."],
    3: ["Decent spot between classes.", "Solid but nothing special.", "Good enough for the price."],
    4: ["Really good, will be back.", "Great late-night option.", "Friendly staff and fast service.",
        "My go-to after a long lab."],
    5: ["Best in Kent, hands down!", "Absolutely loved it.", "Perfect every single time.",
        "Worth the walk from campus."],
}
EXTRA_TEXT = ["", "", " Busy on game days.", " Great with friends.", " Took FLEX, which helped.",
              " Parking is tough downtown.", " Portions are huge.", " Came here during finals week."]


def local_to_utc(dt):
    return dt.replace(tzinfo=LOCAL).astimezone(timezone.utc)


def seed_postgres(fake, n_students):
    print("PostgreSQL: loading schema.sql ...")
    load_schema()
    now = datetime.now()

    with db.atomic():
        admin = User.create(name="Avery Admin", email="admin@example.edu", role="admin", created_at=now)
        owners = [User.create(name=fake.name(), email=f"owner{i}@example.edu", role="owner", created_at=now)
                  for i in range(1, 9)]
        students = [{"name": fake.name(), "email": f"student{i}@example.edu", "role": "student",
                     "created_at": now - timedelta(days=random.randint(0, 700))}
                    for i in range(1, n_students + 1)]
        for i in range(0, len(students), 1000):
            User.insert_many(students[i:i + 1000]).execute()
    student_ids = [u.id for u in User.select(User.id).where(User.role == "student")]
    print(f"  users: 1 admin, {len(owners)} owners, {len(student_ids)} students")

    restaurants = []
    with db.atomic():
        for i, (name, cuisine, price, hood, hours, flex, delivers) in enumerate(RESTAURANTS):
            _, west, south, east, north = NEIGHBORHOODS[hood]
            lon = round(random.uniform(west + 0.0008, east - 0.0008), 6)
            lat = round(random.uniform(south + 0.0008, north - 0.0008), 6)
            owner = owners[i % len(owners)] if i % 5 else admin
            r = Restaurant.create(name=name, cuisine=cuisine, price_level=price, accepts_flex=flex,
                                  delivers=delivers, owner=owner,
                                  address=f"{random.randint(100, 999)} {fake.street_name()}, Kent, OH",
                                  created_at=now - timedelta(days=800))
            OpeningHours.insert_many([
                {"restaurant": r.id, "weekday": d, "opens": t(o), "closes": t(c)}
                for d, (o, c) in HOURS[hours].items()]).execute()
            restaurants.append({"id": r.id, "name": name, "cuisine": cuisine, "hood": hood,
                                "lon": lon, "lat": lat, "delivers": delivers,
                                "quality": random.uniform(2.6, 4.7),
                                "popularity": random.uniform(0.3, 1.0)})
    print(f"  restaurants: {len(restaurants)} (with opening hours)")

    # Reviews: each student reviews some restaurants (never the same one twice)
    rows = []
    for uid in student_ids:
        k = min(len(restaurants), int(random.expovariate(1 / 15)))
        for r in random.sample(restaurants, k):
            rating = max(1, min(5, round(random.gauss(r["quality"], 1.0))))
            days_ago = int(540 * random.random() ** 1.6)  # more recent reviews than old ones
            created = (now - timedelta(days=days_ago)).replace(
                hour=random.randint(8, 23), minute=random.randint(0, 59), second=0, microsecond=0)
            if created > now:
                created -= timedelta(days=1)
            body = random.choice(REVIEW_TEXT[rating]) + random.choice(EXTRA_TEXT)
            rows.append({"user": uid, "restaurant": r["id"], "rating": rating, "body": body,
                         "created_at": created})
    start = clock.time()
    with db.atomic():
        for i in range(0, len(rows), 2000):
            Review.insert_many(rows[i:i + 2000]).as_rowcount().execute()
    print(f"  reviews: {len(rows):,} inserted in {clock.time() - start:.1f}s")

    # Bulk load: build restaurant_stats with one INSERT ... SELECT instead of per-row updates
    db.execute_sql("""
        INSERT INTO restaurant_stats (restaurant_id, review_count, rating_sum)
        SELECT r.id, COUNT(v.id), COALESCE(SUM(v.rating), 0)
        FROM restaurants r LEFT JOIN reviews v ON v.restaurant_id = r.id
        GROUP BY r.id
    """)
    db.execute_sql("ANALYZE")
    return restaurants, student_ids


def seed_mongo(restaurants, student_ids):
    print("MongoDB: rebuilding collections ...")
    mdb = mongo.setup(drop=True)

    mdb.neighborhoods.insert_many([
        {"_id": slug, "name": name, "area": mongo.rectangle(w, s, e, n)}
        for slug, (name, w, s, e, n) in NEIGHBORHOODS.items()])
    mdb.locations.insert_many([
        {"_id": r["id"], "name": r["name"], "location": mongo.point(r["lon"], r["lat"])}
        for r in restaurants])
    for r in restaurants:
        address = Restaurant.get_by_id(r["id"]).address
        mdb.locations.update_one({"_id": r["id"]}, {"$set": {"address": address}})
    mdb.delivery_zones.insert_many([
        {"_id": r["id"], "area": mongo.circle_polygon(r["lon"], r["lat"], random.choice([1500, 2000, 3000]))}
        for r in restaurants if r["delivers"]])
    mdb.menus.insert_many([
        {"_id": r["id"], "sections": MENUS.get(r["cuisine"], GENERIC_MENU),
         "updated_at": datetime.now(timezone.utc)}
        for r in restaurants])
    print(f"  locations: {len(restaurants)}, neighborhoods: {len(NEIGHBORHOODS)}, "
          f"delivery zones: {sum(r['delivers'] for r in restaurants)}, menus: {len(restaurants)}")

    # Activity log for the last 60 days (stored in UTC)
    today = datetime.now(LOCAL).replace(tzinfo=None)
    hours = list(range(24))
    hour_weights = [1, 1, 1, 0.5, 0.2, 0.2, 0.5, 2, 3, 3, 3, 5, 9, 7, 4, 4, 5, 8, 10, 9, 6, 6, 7, 4]
    cuisines = sorted({r["cuisine"] for r in restaurants})
    landmarks = ["library", "student_center", "tri_towers", "rec_center", "downtown"]
    trending = random.sample(restaurants, 3)

    def when(max_days):
        dt = today - timedelta(days=random.randint(0, max_days - 1))
        dt = dt.replace(hour=random.choices(hours, hour_weights)[0], minute=random.randint(0, 59))
        return local_to_utc(min(dt, today))

    events = []
    for _ in range(30_000):
        events.append({"type": "search", "ts": when(60), "user_id": random.choice(student_ids),
                       "landmark": random.choice(landmarks),
                       "cuisine": random.choice(cuisines) if random.random() < 0.5 else None,
                       "results": random.randint(0, 15)})
    weights = [r["popularity"] for r in restaurants]
    for _ in range(45_000):
        r = random.choices(restaurants, weights)[0]
        events.append({"type": "view", "ts": when(60), "user_id": random.choice(student_ids),
                       "restaurant_id": r["id"]})
    for r in trending:  # a few places went viral this week
        for _ in range(1_000):
            events.append({"type": "view", "ts": when(7), "user_id": random.choice(student_ids),
                           "restaurant_id": r["id"]})
    cutoff = today - timedelta(days=60)
    for rv in Review.select().where(Review.created_at >= cutoff):
        events.append({"type": "review", "ts": local_to_utc(rv.created_at), "user_id": rv.user_id,
                       "restaurant_id": rv.restaurant_id, "rating": rv.rating})
    for i in range(0, len(events), 5000):
        mdb.activity_log.insert_many(events[i:i + 5000], ordered=False)
    print(f"  activity_log: {len(events):,} events "
          f"(trending this week: {', '.join(r['name'] for r in trending)})")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--students", type=int, default=4000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    random.seed(args.seed)
    fake = Faker("en_US")
    Faker.seed(args.seed)

    init_db()
    db.connect(reuse_if_open=True)
    restaurants, student_ids = seed_postgres(fake, args.students)
    seed_mongo(restaurants, student_ids)
    db.close()
    print("Done. Start the app with:  .venv\\Scripts\\python -m flask --app app run --debug")


if __name__ == "__main__":
    main()
