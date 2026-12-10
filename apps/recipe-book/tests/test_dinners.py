"""Dinner log: run with  .venv/bin/python -m unittest discover tests
Uses a temporary database and no model calls."""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db  # noqa: E402


class DinnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = os.path.join(self.tmp.name, "t.db")
        db.init()
        self.c = db.connect()
        self.soup = db.create_recipe(self.c, title="Soup", ingredients=["x"],
                                     servings="4", meal_type="soup")
        db.set_satfat(self.c, self.soup, total=6, servings=4)
        self.cake = db.create_recipe(self.c, title="Cake", ingredients=["butter"])
        self.c.commit()

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def cook(self, rid, utc):
        cid = db.start_cook(self.c, rid)
        db.finish_cook(self.c, cid)
        self.c.execute("UPDATE cooks SET cooked_at = ? WHERE id = ?", (utc, cid))
        return cid

    def test_recipe_figures_frozen_per_portion(self):
        did = db.add_dinner(self.c, "2026-12-06", recipe_id=self.soup, portion=2)
        db.set_satfat(self.c, self.soup, total=40, servings=4)   # recipe changes later
        row = self.c.execute("SELECT satfat_g FROM dinners WHERE id=?", (did,)).fetchone()
        self.assertEqual(row[0], 3.0)

    def test_evening_cook_logs_local_day_once(self):
        cid = self.cook(self.soup, "2026-12-07 03:30:00")   # 7:30pm Pacific on the 6th
        os.environ["TZ"] = "America/Los_Angeles"
        import time; time.tzset()
        self.assertIsNotNone(db.dinner_from_cook(self.c, cid))
        self.assertIsNone(db.dinner_from_cook(self.c, cid))
        self.assertEqual(self.c.execute("SELECT day FROM dinners").fetchone()[0], "2026-12-06")

    def test_unfiled_or_dessert_not_dinner(self):
        cid = self.cook(self.cake, "2026-12-06 20:00:00")
        self.assertIsNone(db.dinner_from_cook(self.c, cid))

    def test_leftover_guess_until_pot_is_gone(self):
        db.add_dinner(self.c, "2026-12-06", recipe_id=self.soup)
        g = db.leftover_guess(self.c, "2026-12-07")
        self.assertEqual((g["recipe_id"], g["servings_left"]), (self.soup, 2))
        db.add_dinner(self.c, "2026-12-07", recipe_id=self.soup, leftovers=True)
        self.assertIsNone(db.leftover_guess(self.c, "2026-12-08"))
        self.assertIsNone(db.leftover_guess(self.c, "2026-12-12"))   # too old

    def test_same_dish_same_day_logged_once(self):
        a = db.add_dinner(self.c, "2026-12-06", recipe_id=self.soup, source="cooked")
        b = db.add_dinner(self.c, "2026-12-06", recipe_id=self.soup)
        c = db.add_dinner(self.c, "2026-12-06", text="Tacos")
        d = db.add_dinner(self.c, "2026-12-06", text="tacos")
        self.assertEqual((a, c), (b, d))
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM dinners").fetchone()[0], 2)

    def test_title_kept_if_recipe_deleted(self):
        db.add_dinner(self.c, "2026-12-06", recipe_id=self.cake)
        db.delete_recipe(self.c, self.cake)
        self.assertEqual(self.c.execute("SELECT text FROM dinners").fetchone()[0], "Cake")

    def test_second_pot_guessed_fresh(self):
        db.add_dinner(self.c, "2026-12-01", recipe_id=self.soup)
        db.add_dinner(self.c, "2026-12-02", recipe_id=self.soup, leftovers=True)
        db.add_dinner(self.c, "2026-12-03", recipe_id=self.soup)
        self.assertEqual(db.leftover_guess(self.c, "2026-12-04")["servings_left"], 2)

    def test_satfat_per_serving_uses_stored_yield(self):
        db.update_recipe(self.c, self.soup, servings="8")
        r = db.get_recipe(self.c, self.soup)
        self.assertEqual(r["satfat_per_serving"], 1.5)
        self.assertEqual(r["satfat_stale"], 1)


if __name__ == "__main__":
    unittest.main()
