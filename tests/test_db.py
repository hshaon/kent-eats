"""Database-rule tests.
"""
import os
import sys
import unittest
from datetime import datetime, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["MONGODB_DB"] = "kent_eats_test"

import config  # noqa: E402

config.MONGODB_DB = "kent_eats_test"

import mongo  # noqa: E402
import repository as repo  # noqa: E402
from models import OpeningHours, RestaurantStats, Review, User, db, init_db, load_schema  # noqa: E402

TEST_URL = os.environ.get("TEST_DATABASE_URL",
                          "postgresql://postgres:postgres@localhost:5432/kent_eats_test")
LIBRARY = repo.LANDMARKS["library"]


class KentEatsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db(TEST_URL)

    def setUp(self):
        load_schema()
        mongo.setup(mongo.get_db(), drop=True)
        now = datetime.now()
        self.admin = User.create(name="Admin", email="a@x.edu", role="admin", created_at=now)
        self.student = User.create(name="Stu", email="s@x.edu", role="student", created_at=now)
        self.student2 = User.create(name="Stu Two", email="s2@x.edu", role="student", created_at=now)
        # ~100 m east of the library
        self.rid = repo.create_restaurant({
            "name": "Test Diner", "cuisine": "Diner", "price_level": "2",
            "owner_id": str(self.admin.id), "lon": str(LIBRARY[1] + 0.0012), "lat": str(LIBRARY[2]),
            "delivers": "1"})

    def stats(self):
        s = RestaurantStats.get(RestaurantStats.restaurant == self.rid)
        return s.review_count, s.rating_sum, s.avg_rating

    # --- constraints -------------------------------------------------------
    def test_rating_check_constraint(self):
        with self.assertRaises(repo.DataError) as cm:
            repo.add_review(self.student.id, self.rid, 6, "too good")
        self.assertIn("between 1 and 5", cm.exception.message)
        self.assertEqual(self.stats()[0], 0)

    def test_one_review_per_user(self):
        repo.add_review(self.student.id, self.rid, 4, "nice")
        with self.assertRaises(repo.DataError) as cm:
            repo.add_review(self.student.id, self.rid, 5, "again")
        self.assertIn("already reviewed", cm.exception.message)
        self.assertEqual(self.stats()[:2], (1, 4))

    def test_blank_review_rejected(self):
        with self.assertRaises(repo.DataError):
            repo.add_review(self.student.id, self.rid, 3, "   ")

    def test_price_level_check(self):
        with self.assertRaises(repo.DataError) as cm:
            repo.create_restaurant({"name": "X", "price_level": "7", "lon": "-81.34", "lat": "41.15"})
        self.assertIn("Price level", cm.exception.message)

    def test_trigger_rejects_student_owner(self):
        with self.assertRaises(repo.DataError) as cm:
            repo.create_restaurant({"name": "Y", "price_level": "1", "owner_id": str(self.student.id),
                                    "lon": "-81.34", "lat": "41.15"})
        self.assertIn("owner", cm.exception.message)

    # --- transactions ------------------------------------------------------
    def test_stats_follow_add_edit_delete(self):
        repo.add_review(self.student.id, self.rid, 4, "good")
        repo.add_review(self.student2.id, self.rid, 2, "meh")
        self.assertEqual(self.stats()[:2], (2, 6))
        self.assertEqual(float(self.stats()[2]), 3.0)  # generated column
        repo.update_review(self.student2.id, self.rid, 5, "changed my mind")
        self.assertEqual(self.stats()[:2], (2, 9))
        repo.delete_review(self.student.id, self.rid)
        self.assertEqual(self.stats()[:2], (1, 5))

    def test_simulated_failure_rolls_back(self):
        with self.assertRaises(repo.DataError):
            repo.add_review(self.student.id, self.rid, 5, "great", simulate_failure=True)
        self.assertEqual(Review.select().count(), 0)  # the INSERT was undone
        self.assertEqual(self.stats()[:2], (0, 0))

    # --- referential actions -----------------------------------------------
    def test_delete_blocked_when_reviews_exist(self):
        repo.add_review(self.student.id, self.rid, 4, "good")
        with self.assertRaises(repo.DataError) as cm:
            repo.delete_restaurant(self.rid)
        self.assertIn("RESTRICT", cm.exception.message)

    def test_delete_cascades_hours_and_stats(self):
        repo.set_hours(self.rid, [(0, "09:00", "17:00"), (1, "09:00", "17:00")])
        result = repo.delete_restaurant(self.rid)
        self.assertEqual(result["cascaded_hours"], 2)
        self.assertEqual(OpeningHours.select().count(), 0)
        self.assertEqual(RestaurantStats.select().count(), 0)
        self.assertIsNone(mongo.get_db().locations.find_one({"_id": self.rid}))

    def test_bad_hours_roll_back_whole_week(self):
        repo.set_hours(self.rid, [(0, "09:00", "17:00")])
        with self.assertRaises(repo.DataError):
            repo.set_hours(self.rid, [(1, "09:00", "17:00"), (2, "10:00", "10:00")])
        days = [h.weekday for h in OpeningHours.select()]
        self.assertEqual(days, [0])  # old week kept, nothing half-written

    # --- open now (incl. past midnight) -----------------------------------
    def test_open_now_handles_overnight(self):
        repo.set_hours(self.rid, [(4, "20:00", "02:00")])  # Friday 8pm - Saturday 2am

        def is_open(weekday, at):
            res = repo.search("library", 1000, weekday=weekday, at_time=at)["results"]
            return res[0]["is_open"]

        self.assertTrue(is_open(4, time(21, 0)))   # Friday 9pm
        self.assertTrue(is_open(5, time(1, 30)))   # Saturday 1:30am (yesterday's row)
        self.assertFalse(is_open(5, time(3, 0)))   # Saturday 3am
        self.assertFalse(is_open(4, time(19, 0)))  # Friday 7pm

    # --- MongoDB -----------------------------------------------------------
    def test_geo_near_and_delivery(self):
        far = repo.create_restaurant({"name": "Far Away", "price_level": "1",
                                      "lon": str(LIBRARY[1] - 0.05), "lat": str(LIBRARY[2])})
        ids = [r["id"] for r in repo.search("library", 1000)["results"]]
        self.assertIn(self.rid, ids)
        self.assertNotIn(far, ids)
        self.assertIn(self.rid, [d["id"] for d in repo.who_delivers("library")])

    def test_menu_validator(self):
        repo.set_menu(self.rid, '{"sections": [{"name": "Main", "items": [{"name": "Soup", "price": 4}]}]}')
        with self.assertRaises(repo.DataError):
            repo.set_menu(self.rid, '{"sections": [{"name": "Main", "items": [{"name": "Soup", "price": -1}]}]}')


if __name__ == "__main__":
    unittest.main()
