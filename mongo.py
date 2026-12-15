"""MongoDB side of Kent Eats (PyMongo).

Collections
-----------
locations       {_id: restaurant_id, name, address, location: GeoJSON Point}
neighborhoods   {_id: slug, name, area: GeoJSON Polygon}
delivery_zones  {_id: restaurant_id, area: GeoJSON Polygon}
menus           {_id: restaurant_id, sections: [...], updated_at}   (validated)
activity_log    {type: search|view|review, ts, user_id, restaurant_id?, cuisine?, landmark?}

GeoJSON coordinates are [longitude, latitude] - longitude first!
"""
import math

from pymongo import ASCENDING, DESCENDING, GEOSPHERE, MongoClient
from pymongo.errors import CollectionInvalid

import config

_clients = {}


def get_client(uri=None):
    uri = uri or config.MONGODB_URI
    if uri not in _clients:
        _clients[uri] = MongoClient(uri, serverSelectionTimeoutMS=5000, tz_aware=True)
    return _clients[uri]


def get_db(uri=None, name=None):
    return get_client(uri)[name or config.MONGODB_DB]


def reports_db():
    """Connection used by the Reports page (can be a read-only account)."""
    return get_db(config.MONGODB_REPORTS_URI)


# ---------------------------------------------------------------------------
# Menu documents differ by restaurant (pizza sizes, coffee add-ons...), which
# is why they live in MongoDB. We still validate the parts every menu shares.
# ---------------------------------------------------------------------------
MENU_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["sections"],
        "properties": {
            "sections": {
                "bsonType": "array",
                "items": {
                    "bsonType": "object",
                    "required": ["name", "items"],
                    "properties": {
                        "name": {"bsonType": "string", "minLength": 1},
                        "items": {
                            "bsonType": "array",
                            "items": {
                                "bsonType": "object",
                                "required": ["name", "price"],
                                "properties": {
                                    "name": {"bsonType": "string", "minLength": 1},
                                    "price": {"bsonType": ["double", "int", "decimal"],
                                              "minimum": 0},
                                    "tags": {"bsonType": "array",
                                             "items": {"bsonType": "string"}},
                                },
                            },
                        },
                    },
                },
            }
        },
    }
}

INDEXES = {
    "locations": [([("location", GEOSPHERE)], "location_2dsphere")],
    "neighborhoods": [([("area", GEOSPHERE)], "area_2dsphere")],
    "delivery_zones": [([("area", GEOSPHERE)], "area_2dsphere")],
    "activity_log": [
        ([("restaurant_id", ASCENDING), ("type", ASCENDING), ("ts", DESCENDING)],
         "restaurant_type_ts"),
        ([("type", ASCENDING), ("ts", DESCENDING)], "type_ts"),
    ],
}


def setup(db=None, drop=False):
    """Create collections, the menu validator and all indexes."""
    db = db if db is not None else get_db()
    if drop:
        for name in ["locations", "neighborhoods", "delivery_zones", "menus", "activity_log"]:
            db.drop_collection(name)
    try:
        db.create_collection("menus", validator=MENU_VALIDATOR)
    except CollectionInvalid:  # already exists: make sure the validator is current
        db.command("collMod", "menus", validator=MENU_VALIDATOR)
    for coll, specs in INDEXES.items():
        for keys, name in specs:
            db[coll].create_index(keys, name=name)
    return db


# ---------------------------------------------------------------------------
# Geo helpers
# ---------------------------------------------------------------------------
def point(lon, lat):
    return {"type": "Point", "coordinates": [float(lon), float(lat)]}


def rectangle(west, south, east, north):
    """A GeoJSON polygon for a lon/lat box (first point repeated at the end)."""
    return {"type": "Polygon", "coordinates": [[
        [west, south], [east, south], [east, north], [west, north], [west, south]
    ]]}


def circle_polygon(lon, lat, radius_m, sides=24):
    """Approximate a circle as a polygon (GeoJSON has no circle type)."""
    ring = []
    for i in range(sides):
        angle = 2 * math.pi * i / sides
        dlat = (radius_m / 111_320) * math.sin(angle)
        dlon = (radius_m / (111_320 * math.cos(math.radians(lat)))) * math.cos(angle)
        ring.append([round(lon + dlon, 6), round(lat + dlat, 6)])
    ring.append(ring[0])
    return {"type": "Polygon", "coordinates": [ring]}
