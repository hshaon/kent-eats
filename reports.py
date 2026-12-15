"""Analytics for the Reports page.
"""
import json
from datetime import datetime, timedelta, timezone

import config
import mongo
from models import db


def _sql_report(title, description, sql, params=None, explain=True):
    cursor = db.execute_sql(sql, params)
    columns = [c[0] for c in cursor.description]
    rows = cursor.fetchall()
    plan = ""
    if explain:
        plan_rows = db.execute_sql("EXPLAIN (ANALYZE, COSTS OFF) " + sql, params).fetchall()
        plan = "\n".join(r[0] for r in plan_rows)
    return {"kind": "SQL", "title": title, "description": description, "query": sql.strip(),
            "columns": columns, "rows": rows, "plan": plan}


def _mongo_report(title, description, collection, pipeline, columns):
    mdb = mongo.reports_db()
    docs = list(mdb[collection].aggregate(pipeline))
    rows = [[d.get(c) for c in columns] for d in docs]
    explain = mdb.command("explain", {"aggregate": collection, "pipeline": pipeline, "cursor": {}},
                          verbosity="executionStats")
    return {"kind": "MongoDB", "title": title, "description": description,
            "query": f"db.{collection}.aggregate(" + json.dumps(pipeline, indent=2, default=str) + ")",
            "columns": columns, "rows": rows, "plan": summarize_mongo_explain(explain)}


def summarize_mongo_explain(explain):
    """Pull the useful parts out of a (large) explain document."""
    stages, docs_examined, keys_examined, millis = [], None, None, None

    def walk(node):
        nonlocal docs_examined, keys_examined, millis
        if isinstance(node, dict):
            if "stage" in node and isinstance(node["stage"], str):
                stages.append(node["stage"])
            stats = node.get("executionStats")
            if isinstance(stats, dict):
                docs_examined = stats.get("totalDocsExamined", docs_examined)
                keys_examined = stats.get("totalKeysExamined", keys_examined)
                millis = stats.get("executionTimeMillis", millis)
            if "winningPlan" in node:
                walk(node["winningPlan"])
            for key, value in node.items():
                if key in ("rejectedPlans", "allPlansExecution", "winningPlan"):
                    continue
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(explain)
    seen = []
    for s in stages:
        if s not in seen:
            seen.append(s)
    return (f"plan stages     : {' -> '.join(seen) or '(n/a)'}\n"
            f"keys examined   : {keys_examined}\n"
            f"docs examined   : {docs_examined}\n"
            f"execution time  : {millis} ms")


# ---------------------------------------------------------------------------
# SQL reports
# ---------------------------------------------------------------------------
STATS_AUDIT_SQL = """
SELECT r.id, r.name,
       s.review_count            AS stored_count,
       COUNT(v.id)               AS actual_count,
       s.rating_sum              AS stored_sum,
       COALESCE(SUM(v.rating),0) AS actual_sum,
       (s.review_count = COUNT(v.id) AND s.rating_sum = COALESCE(SUM(v.rating),0)) AS consistent
FROM restaurants r
JOIN restaurant_stats s ON s.restaurant_id = r.id
LEFT JOIN reviews v     ON v.restaurant_id = r.id
GROUP BY r.id, r.name, s.review_count, s.rating_sum
ORDER BY consistent, r.name
"""

CUISINE_RANK_SQL = """
SELECT cuisine, name, review_count, avg_rating, rank_in_cuisine
FROM (
    SELECT r.cuisine, r.name, s.review_count, s.avg_rating,
           RANK() OVER (PARTITION BY r.cuisine ORDER BY s.avg_rating DESC NULLS LAST) AS rank_in_cuisine
    FROM restaurants r
    JOIN restaurant_stats s ON s.restaurant_id = r.id
) ranked
WHERE rank_in_cuisine <= 3
ORDER BY cuisine, rank_in_cuisine
"""

MOVING_AVG_SQL = """
WITH daily AS (
    SELECT created_at::date AS day, COUNT(*) AS n, SUM(rating) AS total
    FROM reviews
    WHERE restaurant_id = %(rid)s
    GROUP BY created_at::date
)
SELECT day,
       n                                        AS reviews_that_day,
       ROUND(total::numeric / n, 2)             AS daily_avg,
       ROUND((SUM(total) OVER w)::numeric / (SUM(n) OVER w), 2) AS moving_avg_30d,
       SUM(n) OVER w                            AS reviews_in_window
FROM daily
WINDOW w AS (ORDER BY day RANGE BETWEEN INTERVAL '29 days' PRECEDING AND CURRENT ROW)
ORDER BY day DESC
LIMIT 30
"""

MONTHLY_TREND_SQL = """
WITH monthly AS (
    SELECT date_trunc('month', created_at)::date AS month,
           COUNT(*) AS reviews,
           ROUND(AVG(rating), 2) AS avg_rating
    FROM reviews
    GROUP BY 1
)
SELECT month, reviews,
       SUM(reviews) OVER (ORDER BY month)             AS running_total,
       reviews - LAG(reviews) OVER (ORDER BY month)   AS change_vs_prev_month,
       avg_rating
FROM monthly
ORDER BY month
"""

CRITICS_SQL = """
WITH scored AS (
    SELECT user_id,
           rating - AVG(rating) OVER (PARTITION BY restaurant_id) AS diff_from_place_avg
    FROM reviews
)
SELECT u.name, COUNT(*) AS reviews,
       ROUND(AVG(diff_from_place_avg), 2) AS avg_vs_place_average
FROM scored
JOIN users u ON u.id = scored.user_id
GROUP BY u.id, u.name
HAVING COUNT(*) >= 10
ORDER BY avg_vs_place_average
LIMIT 10
"""


def sql_reports(restaurant_id):
    return [
        _sql_report(
            "Integrity audit: restaurant_stats vs. real reviews",
            "restaurant_stats is updated in the same transaction as every review write. "
            "If that is done right, every row is consistent (inconsistent rows sort first).",
            STATS_AUDIT_SQL, explain=False),
        _sql_report(
            "Top 3 restaurants per cuisine",
            "RANK() OVER (PARTITION BY cuisine ...): ranking restarts for each cuisine.",
            CUISINE_RANK_SQL),
        _sql_report(
            "30-day moving average rating (selected restaurant)",
            "A RANGE window of 30 calendar days, weighted by number of reviews per day.",
            MOVING_AVG_SQL, {"rid": restaurant_id}),
        _sql_report(
            "Reviews per month: running total and month-over-month change",
            "SUM() OVER (ORDER BY month) gives the running total; LAG() looks at the previous row.",
            MONTHLY_TREND_SQL),
        _sql_report(
            "Harshest critics (10+ reviews)",
            "Each rating minus AVG(rating) OVER (PARTITION BY restaurant): negative = harsher than others.",
            CRITICS_SQL),
    ]


# ---------------------------------------------------------------------------
# MongoDB reports
# ---------------------------------------------------------------------------
def mongo_reports(days=7):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    month_ago = datetime.now(timezone.utc) - timedelta(days=30)
    return [
        _mongo_report(
            f"Trending: most-viewed restaurants (last {days} days)",
            "$match -> $group -> $sort -> $limit, then $lookup to get names from locations.",
            "activity_log",
            [
                {"$match": {"type": "view", "ts": {"$gte": since}}},
                {"$group": {"_id": "$restaurant_id", "views": {"$sum": 1},
                            "viewers": {"$addToSet": "$user_id"}}},
                {"$sort": {"views": -1}},
                {"$limit": 10},
                {"$lookup": {"from": "locations", "localField": "_id",
                             "foreignField": "_id", "as": "loc"}},
                {"$project": {"_id": 0, "restaurant": {"$arrayElemAt": ["$loc.name", 0]},
                              "views": 1, "unique_viewers": {"$size": "$viewers"}}},
            ],
            ["restaurant", "views", "unique_viewers"]),
        _mongo_report(
            "Searches by hour of day (local time, last 30 days)",
            "$hour with a timezone turns UTC timestamps into Kent local hours.",
            "activity_log",
            [
                {"$match": {"type": "search", "ts": {"$gte": month_ago}}},
                {"$group": {"_id": {"$hour": {"date": "$ts", "timezone": config.LOCAL_TZ}},
                            "searches": {"$sum": 1}}},
                {"$sort": {"_id": 1}},
                {"$project": {"_id": 0, "hour": "$_id", "searches": 1}},
            ],
            ["hour", "searches"]),
        _mongo_report(
            "Most-searched cuisines (last 30 days)",
            "Only searches that picked a cuisine.",
            "activity_log",
            [
                {"$match": {"type": "search", "ts": {"$gte": month_ago}, "cuisine": {"$ne": None}}},
                {"$group": {"_id": "$cuisine", "searches": {"$sum": 1}}},
                {"$sort": {"searches": -1}},
                {"$project": {"_id": 0, "cuisine": "$_id", "searches": 1}},
            ],
            ["cuisine", "searches"]),
        _mongo_report(
            "Funnel: search -> view -> review (last 30 days)",
            "How many events and distinct users at each step.",
            "activity_log",
            [
                {"$match": {"ts": {"$gte": month_ago}}},
                {"$group": {"_id": "$type", "events": {"$sum": 1},
                            "users": {"$addToSet": "$user_id"}}},
                {"$project": {"_id": 0, "step": "$_id", "events": 1,
                              "distinct_users": {"$size": "$users"},
                              "order": {"$indexOfArray": [["search", "view", "review"], "$_id"]}}},
                {"$sort": {"order": 1}},
            ],
            ["step", "events", "distinct_users"]),
    ]
