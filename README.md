# Kent Eats

A small food finder for Kent State students

| Database | Holds | Why |
|---|---|---|
| **PostgreSQL** (Peewee ORM + raw SQL) | users, restaurants, opening hours, reviews, restaurant_stats | Relationships, constraints, transactions, window functions |
| **MongoDB** (PyMongo) | locations (GeoJSON), neighborhoods, delivery zones, menus, activity log | Geospatial queries, flexible documents, high-volume event log, aggregation |

Both databases use the same restaurant id (`restaurants.id` = `locations._id` = `menus._id`).

## The pages

1. **Search** `/`: pick a campus landmark. MongoDB `$geoNear` finds places within N meters
   (optionally `$geoWithin` a neighborhood polygon). PostgreSQL then adds the rating and
   decides **open now**, including hours past midnight. "Who delivers here?" uses `$geoIntersects`.
2. **Restaurant** `/restaurant/<id>`: hours, the menu (a MongoDB document) and paginated reviews.
   Adding, editing or deleting a review updates `restaurant_stats` **in the same transaction**. A
   checkbox simulates a crash mid-transaction to show the rollback.
3. **Admin** `/admin`: owners edit their own restaurants and admins edit all of them. Covers create/edit, replacing hours
   atomically, editing the menu JSON (checked by a `$jsonSchema` validator), and delete (RESTRICT vs CASCADE).
4. **Reports** `/reports`: window functions (RANK, moving average, running total, LAG) and
   aggregation pipelines (trending, hour of day, funnel). Each report shows its query and execution plan.



## Setup

### 1. Install the servers
* **PostgreSQL 12+** (needs generated columns), user `postgres` / password `postgres`, or set `DATABASE_URL`.
* **MongoDB 5+**, running on `localhost:27017`. MongoDB Atlas also works: set `MONGODB_URI`.

Create the databases (the test one is only for `unittest`):
```
createdb -U postgres kent_eats
createdb -U postgres kent_eats_test
```

### 2. Python
```
python -m venv .venv
.venv\Scripts\activate          # Windows   (source .venv/bin/activate on Mac/Linux/Codespaces)
pip install -r requirements.txt
```

### 3. Configure (only if your settings differ from the defaults)
```
$env:DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/kent_eats"    # PowerShell
$env:MONGODB_URI  = "mongodb://localhost:27017"
```

### 4. Load data, run, test
```
python seed.py                  # rebuilds both databases: ~4k users, 30 restaurants, ~60k reviews, ~80k events
flask --app app run --debug     # http://127.0.0.1:5000
python index_experiment.py      # writes docs/index_experiment.md
python -m unittest -v           # uses kent_eats_test databases
```

## Design notes

* **Why denormalize `restaurant_stats`?** Search and listing pages show counts and averages for every
  restaurant. Re-aggregating 60k reviews on every page view is wasteful, so we keep a running count and sum.
  It can only stay correct if it changes in the same transaction as the review, and the
  `stats_sum_consistent` CHECK plus the audit report catch any drift.
* **Row locking:** `update_review` / `delete_review` read the old rating `FOR UPDATE`, so two
  concurrent edits can't both apply a delta computed from the same old value.
* **Two databases, no shared transaction:** Postgres is written first (source of truth). If the Mongo
  write fails, the Postgres row is deleted again (a compensating action). Activity logging is
  best-effort, so an analytics outage never blocks a review.
* **Why MongoDB for menus?** A pizza menu has sizes and toppings; a café has drink options. A document
  fits that, and the `$jsonSchema` validator still enforces the shared core (name and a price ≥ 0).

## Robustness 
* In production MongoDB would run as a **replica set** (3 members). If the primary fails, an election
  promotes a secondary. With `w: "majority"` writes, an acknowledged review event survives failover.
  Reads from secondaries may lag (eventual consistency), which is fine for the Reports page but not for "my review".
* `activity_log` is the only collection that grows without bound. It would be the first to
  **shard** (for example on `{restaurant_id: 1, ts: 1}`), or to expire with a TTL index after N days.
* PostgreSQL would use streaming replication and a hot standby. Back up both databases with `scripts/backup.ps1`.
