"""Index experiments 
"""
import json
import statistics
from pathlib import Path

import mongo
from models import db, init_db
from reports import summarize_mongo_explain

OUT = Path(__file__).with_name("docs") / "index_experiment.md"
lines = []


def out(text=""):
    print(text)
    lines.append(text)


# ---------------------------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------------------------
def pg_explain(sql, params, runs=5):
    """Run EXPLAIN ANALYZE several times; return (plan text, median ms, top node)."""
    times, plan_json = [], None
    for _ in range(runs):
        row = db.execute_sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params).fetchone()
        plan_json = row[0] if isinstance(row[0], list) else json.loads(row[0])
        times.append(plan_json[0]["Execution Time"])
    text = "\n".join(r[0] for r in db.execute_sql("EXPLAIN (ANALYZE, COSTS OFF) " + sql, params).fetchall())

    def nodes(plan):
        yield plan["Node Type"] + (f" on {plan['Relation Name']}" if "Relation Name" in plan else "") + \
              (f" using {plan['Index Name']}" if "Index Name" in plan else "")
        for child in plan.get("Plans", []):
            yield from nodes(child)

    return text, statistics.median(times), " -> ".join(nodes(plan_json[0]["Plan"]))


def postgres_experiment():
    busiest = db.execute_sql(
        "SELECT restaurant_id FROM reviews GROUP BY restaurant_id ORDER BY COUNT(*) DESC LIMIT 1").fetchone()[0]
    total = db.execute_sql("SELECT COUNT(*) FROM reviews").fetchone()[0]
    sql = ("SELECT id, rating, created_at FROM reviews "
           "WHERE restaurant_id = %s ORDER BY created_at DESC LIMIT 20")

    out("## PostgreSQL: newest 20 reviews for one restaurant")
    out(f"Table size: {total:,} reviews. Query (the Restaurant page runs this):")
    out("```sql\n" + sql.replace("%s", str(busiest)) + "\n```")

    db.execute_sql("DROP INDEX IF EXISTS idx_reviews_restaurant_created")
    db.execute_sql("ANALYZE reviews")
    before_text, before_ms, before_nodes = pg_explain(sql, (busiest,))

    db.execute_sql("CREATE INDEX idx_reviews_restaurant_created ON reviews (restaurant_id, created_at DESC)")
    db.execute_sql("ANALYZE reviews")
    after_text, after_ms, after_nodes = pg_explain(sql, (busiest,))

    out("| | plan | median time |")
    out("|---|---|---|")
    out(f"| without index | {before_nodes} | {before_ms:.3f} ms |")
    out(f"| with `(restaurant_id, created_at DESC)` | {after_nodes} | {after_ms:.3f} ms |")
    out(f"\nSpeed-up: **{before_ms / after_ms:.1f}x**\n")
    out("<details><summary>EXPLAIN ANALYZE output</summary>\n")
    out("Without index:\n```\n" + before_text + "\n```\nWith index:\n```\n" + after_text + "\n```\n</details>\n")

    # A query already served by the index that UNIQUE(user_id, restaurant_id) creates.
    sql2 = "SELECT restaurant_id, rating FROM reviews WHERE user_id = %s"
    text2, ms2, nodes2 = pg_explain(sql2, (100,))
    out("## PostgreSQL: one user's reviews (no new index needed)")
    out("The constraint `reviews_one_per_user UNIQUE (user_id, restaurant_id)` already built an index "
        "whose first column is user_id, so this query can use it:")
    out(f"\n`{sql2}` -> **{nodes2}**, {ms2:.3f} ms\n")


# ---------------------------------------------------------------------------
# MongoDB
# ---------------------------------------------------------------------------
def mongo_explain(cursor):
    return summarize_mongo_explain(cursor.explain())


def mongo_experiment():
    mdb = mongo.get_db()
    log = mdb.activity_log
    rid = mdb.locations.find_one(sort=[("_id", 1)])["_id"]
    query = {"restaurant_id": rid, "type": "view"}

    out("## MongoDB: latest 20 views of one restaurant")
    out(f"Collection size: {log.estimated_document_count():,} events. Query:")
    out(f"```js\ndb.activity_log.find({json.dumps(query)}).sort({{ts: -1}}).limit(20)\n```")

    for name in ("restaurant_type_ts", "type_ts"):
        if name in log.index_information():
            log.drop_index(name)
    before = mongo_explain(log.find(query).sort("ts", -1).limit(20))
    mongo.setup(mdb)  # recreates every index
    after = mongo_explain(log.find(query).sort("ts", -1).limit(20))
    out("Without index:\n```\n" + before + "\n```")
    out("With `{restaurant_id: 1, type: 1, ts: -1}`:\n```\n" + after + "\n```\n")

    out("## MongoDB: geospatial queries need a 2dsphere index")
    hood = mdb.neighborhoods.find_one({"_id": "campus"})
    within = {"location": {"$geoWithin": {"$geometry": hood["area"]}}}
    near = {"location": {"$near": {"$geometry": mongo.point(-81.3436, 41.1465), "$maxDistance": 800}}}
    mdb.locations.drop_index("location_2dsphere")
    before_within = mongo_explain(mdb.locations.find(within))
    try:
        list(mdb.locations.find(near))
        near_error = "(no error)"
    except Exception as e:  # $near refuses to run without a geo index
        near_error = str(e).split(", full error")[0]
    mongo.setup(mdb)
    after_within = mongo_explain(mdb.locations.find(within))
    out("`$geoWithin` (campus polygon) without the index:\n```\n" + before_within + "\n```")
    out("With the `2dsphere` index:\n```\n" + after_within + "\n```")
    out("`$near` without the index fails outright:\n```\n" + near_error + "\n```\n")


def main():
    init_db()
    db.connect(reuse_if_open=True)
    out("# Index experiment results\n")
    postgres_experiment()
    mongo_experiment()
    db.close()
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nSaved to {OUT}")


if __name__ == "__main__":
    main()
