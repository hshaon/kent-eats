"""Peewee ORM models that mirror schema.sql.
"""
from pathlib import Path

from peewee import (
    BooleanField, CompositeKey, DatabaseProxy, DateTimeField, DecimalField,
    ForeignKeyField, IntegerField, Model, SmallIntegerField, TextField, TimeField,
)
from playhouse.db_url import connect

import config

db = DatabaseProxy()
SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def init_db(url=None):
    """Bind the models to a real database (like db.init() in Chapter 6)."""
    database = connect(url or config.DATABASE_URL)
    db.initialize(database)
    return database


def load_schema():
    """Drop and recreate every table from schema.sql."""
    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    db.connect(reuse_if_open=True)
    with db.atomic():
        # Use the raw psycopg2 cursor so the whole file (including the
        # plpgsql function body) is sent as-is.
        db.connection().cursor().execute(sql)


class BaseModel(Model):
    class Meta:
        database = db


class User(BaseModel):
    name = TextField()
    email = TextField(unique=True)
    role = TextField(default="student")
    created_at = DateTimeField()

    class Meta:
        table_name = "users"


class Restaurant(BaseModel):
    name = TextField()
    cuisine = TextField()
    price_level = SmallIntegerField()
    accepts_flex = BooleanField(default=False)
    delivers = BooleanField(default=False)
    address = TextField(null=True)
    owner = ForeignKeyField(User, column_name="owner_id", null=True,
                            backref="restaurants", on_delete="SET NULL")
    created_at = DateTimeField()

    class Meta:
        table_name = "restaurants"


class OpeningHours(BaseModel):
    restaurant = ForeignKeyField(Restaurant, column_name="restaurant_id",
                                 backref="hours", on_delete="CASCADE")
    weekday = SmallIntegerField()  # 0 = Monday
    opens = TimeField()
    closes = TimeField()

    class Meta:
        table_name = "opening_hours"
        primary_key = CompositeKey("restaurant", "weekday")


class Review(BaseModel):
    user = ForeignKeyField(User, column_name="user_id", backref="reviews",
                           on_delete="RESTRICT")
    restaurant = ForeignKeyField(Restaurant, column_name="restaurant_id",
                                 backref="reviews", on_delete="RESTRICT")
    rating = SmallIntegerField()
    body = TextField()
    created_at = DateTimeField()
    updated_at = DateTimeField(null=True)

    class Meta:
        table_name = "reviews"


class RestaurantStats(BaseModel):
    restaurant = ForeignKeyField(Restaurant, column_name="restaurant_id",
                                 primary_key=True, backref="stats", on_delete="CASCADE")
    review_count = IntegerField(default=0)
    rating_sum = IntegerField(default=0)
    # GENERATED column: read it, never write it. Only use update queries on
    # this model (never instance.save()), which write just the named fields.
    avg_rating = DecimalField(max_digits=3, decimal_places=2, null=True)

    class Meta:
        table_name = "restaurant_stats"


ALL_MODELS = [User, Restaurant, OpeningHours, Review, RestaurantStats]
