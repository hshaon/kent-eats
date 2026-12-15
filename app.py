"""Kent Eats - Flask front end

Run:  flask --app app run --debug
"""
from datetime import time

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

import config
import reports
import repository as repo
from models import db, init_db

app = Flask(__name__)
app.secret_key = config.SECRET_KEY
init_db()


@app.before_request
def open_db_and_load_user():
    db.connect(reuse_if_open=True)
    g.user = repo.get_user(session.get("user_id")) if session.get("user_id") else None
    if g.user is None:  # default to the first admin so the demo "just works"
        choices = repo.login_choices(limit_students=0)
        g.user = repo.get_user(choices[0]["id"]) if choices else None


@app.teardown_request
def close_db(exc):
    if not db.is_closed():
        db.close()


@app.context_processor
def inject_globals():
    return {"current_user": g.get("user"), "login_choices": repo.login_choices(),
            "weekdays": repo.WEEKDAYS}


@app.template_filter("hhmm")
def hhmm(value):
    return value.strftime("%H:%M") if isinstance(value, time) else ("closed" if value is None else value)


@app.template_filter("stars")
def stars(value):
    return "-" if value is None else f"{float(value):.2f}"


@app.post("/login-as")
def login_as():
    session["user_id"] = int(request.form["user_id"])
    return redirect(request.form.get("next") or url_for("search"))


def _flash_error(e):
    flash(e.message, "error")
    if e.detail:
        flash(f"Database said: {e.detail}", "detail")


# ---------------------------------------------------------------------------
# Page 1: Search (Mongo $geoNear / $geoWithin / $geoIntersects + Postgres)
# ---------------------------------------------------------------------------
@app.get("/")
def search():
    args = request.args
    landmark = args.get("landmark", "library")
    weekday, at_time = None, None
    if args.get("weekday", "") != "":
        weekday = int(args["weekday"])
    if args.get("at_time"):
        at_time = time.fromisoformat(args["at_time"])
    result = repo.search(
        landmark=landmark,
        max_m=int(args.get("distance", 1000) or 1000),
        cuisine=args.get("cuisine") or None,
        neighborhood=args.get("neighborhood") or None,
        open_now=bool(args.get("open_now")),
        weekday=weekday, at_time=at_time,
        user_id=g.user["id"] if g.user else None,
    )
    return render_template(
        "search.html", result=result, args=args, landmarks=repo.LANDMARKS,
        cuisines=repo.cuisines(), neighborhoods=repo.neighborhoods(),
        delivers=repo.who_delivers(landmark))


# ---------------------------------------------------------------------------
# Page 2: Restaurant detail + reviews (transactions, constraints)
# ---------------------------------------------------------------------------
@app.get("/restaurant/<int:rid>")
def restaurant(rid):
    r = repo.get_restaurant(rid)
    if r is None:
        abort(404)
    repo.record_view(rid, g.user["id"] if g.user else None)
    page = max(1, int(request.args.get("page", 1)))
    return render_template(
        "restaurant.html", r=r, reviews=repo.get_reviews(rid, page),
        my_review=repo.get_user_review(g.user["id"], rid) if g.user else None)


@app.post("/restaurant/<int:rid>/review")
def save_review(rid):
    form = request.form
    try:
        if form.get("mode") == "edit":
            repo.update_review(g.user["id"], rid, form.get("rating"), form.get("body"))
            flash("Review updated (review + stats changed in one transaction).", "ok")
        else:
            repo.add_review(g.user["id"], rid, form.get("rating"), form.get("body"),
                            simulate_failure=bool(form.get("simulate_failure")))
            flash("Review added (review + stats changed in one transaction).", "ok")
    except repo.DataError as e:
        _flash_error(e)
    return redirect(url_for("restaurant", rid=rid))


@app.post("/restaurant/<int:rid>/review/delete")
def remove_review(rid):
    try:
        repo.delete_review(g.user["id"], rid)
        flash("Review deleted.", "ok")
    except repo.DataError as e:
        _flash_error(e)
    return redirect(url_for("restaurant", rid=rid))


# ---------------------------------------------------------------------------
# Page 3: Admin (owners edit their own restaurants, admins edit all)
# ---------------------------------------------------------------------------
def _can_edit(r):
    return g.user and (g.user["role"] == "admin" or
                       (g.user["role"] == "owner" and r and r["owner_id"] == g.user["id"]))


@app.get("/admin")
def admin():
    if not g.user or g.user["role"] == "student":
        return render_template("admin.html", allowed=False)
    owner_filter = None if g.user["role"] == "admin" else g.user["id"]
    edit = None
    if request.args.get("edit"):
        edit = repo.get_restaurant(int(request.args["edit"]))
        if edit and not _can_edit(edit):
            flash("You can only edit restaurants you own.", "error")
            edit = None
    return render_template("admin.html", allowed=True, edit=edit,
                           restaurants=repo.list_restaurants(owner_filter),
                           owners=repo.owners(), landmarks=repo.LANDMARKS)


def _require_edit(rid):
    r = repo.get_restaurant(rid)
    if r is None:
        abort(404)
    if not _can_edit(r):
        abort(403)
    return r


@app.post("/admin/restaurant")
def admin_create():
    if not g.user or g.user["role"] == "student":
        abort(403)
    form = request.form.to_dict()
    if g.user["role"] == "owner":
        form["owner_id"] = g.user["id"]
    try:
        rid = repo.create_restaurant(form)
        flash("Restaurant created (Postgres row + stats row, then Mongo location/menu).", "ok")
        return redirect(url_for("admin", edit=rid))
    except repo.DataError as e:
        _flash_error(e)
        return redirect(url_for("admin"))


@app.post("/admin/restaurant/<int:rid>")
def admin_update(rid):
    _require_edit(rid)
    form = request.form.to_dict()
    if g.user["role"] == "owner":
        form["owner_id"] = g.user["id"]
    try:
        repo.update_restaurant(rid, form)
        flash("Restaurant updated.", "ok")
    except repo.DataError as e:
        _flash_error(e)
    return redirect(url_for("admin", edit=rid))


@app.post("/admin/restaurant/<int:rid>/hours")
def admin_hours(rid):
    _require_edit(rid)
    rows = []
    for d in range(7):
        if request.form.get(f"open_{d}"):
            rows.append((d, request.form.get(f"opens_{d}", ""), request.form.get(f"closes_{d}", "")))
    try:
        repo.set_hours(rid, rows)
        flash("Hours replaced in one transaction.", "ok")
    except repo.DataError as e:
        _flash_error(e)
    return redirect(url_for("admin", edit=rid))


@app.post("/admin/restaurant/<int:rid>/menu")
def admin_menu(rid):
    _require_edit(rid)
    try:
        repo.set_menu(rid, request.form.get("menu", ""))
        flash("Menu saved to MongoDB (passed the $jsonSchema validator).", "ok")
    except repo.DataError as e:
        _flash_error(e)
    return redirect(url_for("admin", edit=rid))


@app.post("/admin/restaurant/<int:rid>/delete")
def admin_delete(rid):
    _require_edit(rid)
    try:
        result = repo.delete_restaurant(rid)
        flash(f"Restaurant deleted. ON DELETE CASCADE also removed {result['cascaded_hours']} "
              f"opening-hours rows and its stats row.", "ok")
        return redirect(url_for("admin"))
    except repo.DataError as e:
        _flash_error(e)
        return redirect(url_for("admin", edit=rid))


# ---------------------------------------------------------------------------
# Page 4: Reports (window functions + aggregation pipelines + plans)
# ---------------------------------------------------------------------------
@app.get("/reports")
def reports_page():
    all_restaurants = repo.list_restaurants()
    rid = int(request.args.get("rid") or (all_restaurants[0]["id"] if all_restaurants else 0))
    days = int(request.args.get("days", 7) or 7)
    return render_template("reports.html", restaurants=all_restaurants, rid=rid, days=days,
                           sql_reports=reports.sql_reports(rid),
                           mongo_reports=reports.mongo_reports(days))


@app.errorhandler(403)
def forbidden(e):
    flash("You are not allowed to do that as the current user.", "error")
    return redirect(url_for("admin"))


if __name__ == "__main__":
    app.run(debug=True)
