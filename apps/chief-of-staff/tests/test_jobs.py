"""Scheduled page and bot jobs: python3 -m pytest tests/test_jobs.py"""
import datetime as dt
import io
import os
import plistlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ANTHROPIC_API_KEY"] = ""

import cos  # noqa: E402
import db  # noqa: E402
import jobs  # noqa: E402
import recur  # noqa: E402

D = dt.date
T = dt.datetime


def run(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        cos.main(list(argv))
    return out.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init()
        self.conn = db.connect()
        cos.journal = lambda line: None
        self.sent = []

    def job(self, rule_kind="days", run_time="20:30", created="2026-12-01T09:00:00", **kw):
        if rule_kind == "days":
            kw.setdefault("rule_n", 1)
            kw.setdefault("anchor_date", created[:10])
        tid = db.add_template(self.conn, kw.pop("title", "Dinner check"), rule_kind,
                              notes=kw.pop("notes", "do the dinner check"), agent=True,
                              run_time=run_time, **kw)
        self.conn.execute("UPDATE templates SET created_at = ? WHERE id = ?", (created, tid))
        self.conn.commit()
        return tid

    def fire(self, when, fail=False):
        def send(text):
            if fail:
                raise RuntimeError("bot down")
            self.sent.append((when, text))
        return jobs.fire_due(self.conn, now=when, send=send, log=lambda m: None)


class EveryNMonths(Base):
    def quarterly(self, anchor="2027-03-20"):
        return {"rule_kind": "monthly", "rule_n": 3, "rule_day": 20, "anchor_date": anchor}

    def test_quarterly_lands_on_the_anchor_months(self):
        t = self.quarterly()
        self.assertEqual(recur.upcoming(t, 5, today=D(2026, 12, 8)),
                         [D(2027, 3, 20), D(2027, 6, 20), D(2027, 9, 20), D(2027, 12, 20), D(2028, 3, 20)])
        self.assertEqual(recur.describe(t), "quarterly on the 20th (Mar, Jun, Sep, Dec)")

    def test_anchor_mid_cycle_and_past(self):
        t = self.quarterly(anchor="2026-12-20")       # Dec, Mar, Jun, Sep
        self.assertEqual(recur.next_occurrence(t, D(2026, 12, 20)), D(2027, 3, 20))
        self.assertEqual(recur.next_occurrence(t, D(2026, 12, 19)), D(2026, 12, 20))
        self.assertEqual(recur.next_occurrence(t, D(2027, 4, 1)), D(2027, 6, 20))

    def test_nothing_before_the_start(self):
        # Made in Dec 2026 to start in March: Dec 20 is in step but must not run.
        t = self.quarterly()
        self.assertEqual(recur.next_occurrence(t, D(2026, 11, 30)), D(2027, 3, 20))

    def test_plain_monthly_unchanged(self):
        for n in (None, 1):
            t = {"rule_kind": "monthly", "rule_n": n, "rule_day": 31, "anchor_date": "2026-01-01"}
            self.assertEqual(recur.next_occurrence(t, D(2027, 1, 31)), D(2027, 2, 28))
            self.assertEqual(recur.describe(t), "monthly on the 31st")

    def test_bot_jobs_never_become_todos(self):
        self.job()
        db.add_template(self.conn, "Pay rent", "monthly", rule_day=1)
        recur.spawn_due(self.conn, today=D(2027, 1, 1))
        titles = [r["title"] for r in self.conn.execute("SELECT title FROM tasks")]
        self.assertEqual(titles, ["Pay rent"])


class FireDue(Base):
    def test_daily_fires_once_at_its_time(self):
        self.job()
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 29)), [])
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 30)), ["Dinner check"])
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 31)), [])
        self.assertEqual(self.fire(T(2026, 12, 9, 20, 30)), ["Dinner check"])
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[0][1].endswith("do the dinner check"))
        self.assertIn("Chief of Staff Scheduled tab", self.sent[0][1])

    def test_new_job_runs_the_same_day(self):
        self.job(created="2026-12-08T09:00:00", run_time="10:00")
        self.assertEqual(self.fire(T(2026, 12, 8, 10, 0)), ["Dinner check"])

    def test_missed_daily_runs_are_skipped_not_piled_up(self):
        self.job()
        self.fire(T(2026, 12, 1, 20, 30))
        # Mac off Dec 2-4; back on Dec 5 at 09:00: nothing until tonight.
        self.assertEqual(self.fire(T(2026, 12, 5, 9, 0)), [])
        self.assertEqual(self.fire(T(2026, 12, 5, 20, 30)), ["Dinner check"])
        self.assertEqual(len(self.sent), 2)

    def test_missed_quarterly_runs_late_once(self):
        self.job("monthly", run_time="10:00", title="Expenses", rule_n=3, rule_day=20,
                 anchor_date="2027-03-20")
        self.assertEqual(self.fire(T(2027, 3, 19, 10, 0)), [])
        self.assertEqual(self.fire(T(2027, 3, 22, 8, 0)), ["Expenses"])   # Mac was off on the 20th
        self.assertEqual(self.fire(T(2027, 3, 22, 8, 1)), [])
        row = db.get_template(self.conn, 1)
        self.assertIn("late", row["last_result"])
        self.assertEqual(jobs.next_run(row, now=T(2027, 3, 22, 9, 0)), T(2027, 6, 20, 10, 0))

    def test_weekly(self):
        self.job("weekly", run_time="18:00", rule_dow=4)              # Friday
        self.assertEqual(self.fire(T(2026, 12, 10, 18, 0)), [])        # Thursday
        self.assertEqual(self.fire(T(2026, 12, 11, 18, 0)), ["Dinner check"])

    def test_failed_send_is_retried_after_a_pause(self):
        self.job()
        import unittest.mock as m
        with m.patch("db.now", return_value="2026-12-08T20:30:00"):
            self.assertEqual(self.fire(T(2026, 12, 8, 20, 30), fail=True), [])
        self.assertIn("failed", db.get_template(self.conn, 1)["last_result"])
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 31)), [])           # not every minute
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 40)), ["Dinner check"])

    # --- from the review of PR #45
    def test_made_after_todays_time_waits_for_tomorrow(self):
        self.job(created="2026-12-07T21:00:00")                            # 8:30pm job made at 9pm
        self.assertEqual(self.fire(T(2026, 12, 7, 21, 1)), [])
        self.assertEqual(jobs.next_run(db.get_template(self.conn, 1), now=T(2026, 12, 7, 21, 1)),
                         T(2026, 12, 8, 20, 30))
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 30)), ["Dinner check"])

    def test_start_date_respected_for_every_rule(self):
        now = T(2026, 12, 8, 12, 0)
        cases = [("monthly", {"rule_day": 20}), ("weekly", {"rule_dow": 4}),
                 ("yearly", {"rule_month": 12, "rule_day": 20}), ("days", {"rule_n": 1})]
        for kind, kw in cases:
            tid = self.job(kind, title=kind, anchor_date="2027-03-20", **kw)
            nxt = jobs.next_run(db.get_template(self.conn, tid), now=now)
            self.assertGreaterEqual(nxt.date(), D(2027, 3, 20), kind)

    def test_long_gap_runs_the_latest_missed_once(self):
        tid = self.job("monthly", run_time="10:00", title="Expenses", rule_n=3, rule_day=31,
                       anchor_date="2027-03-31")
        db.mark_job_run(self.conn, tid, "2027-03-31", "started")
        self.assertEqual(self.fire(T(2028, 1, 5, 10, 0)), ["Expenses"])   # Jun, Sep missed; Dec late
        self.assertEqual(self.fire(T(2028, 1, 5, 10, 1)), [])
        self.assertEqual(self.fire(T(2028, 1, 5, 10, 2)), [])
        self.assertEqual(db.get_template(self.conn, tid)["last_due"], "2027-12-31")

    def test_far_future_start_still_has_a_next_run(self):
        tid = self.job("monthly", run_time="10:00", rule_n=3, rule_day=20, anchor_date="2031-03-20")
        self.assertEqual(jobs.next_run(db.get_template(self.conn, tid), now=T(2026, 12, 8)),
                         T(2031, 3, 20, 10, 0))

    def test_one_broken_job_does_not_stop_the_others(self):
        bad = self.job(title="Bad")
        self.conn.execute("UPDATE templates SET run_time = '25:99' WHERE id = ?", (bad,))
        self.conn.commit()
        self.job(title="Good")
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 30)), ["Good"])
        self.assertIsNone(jobs.next_run(db.get_template(self.conn, bad)))

    def test_timeout_counts_as_probably_sent(self):
        self.job()
        def slow(text):
            raise jobs.MaybeSent("voice timed out")
        self.assertEqual(jobs.fire_due(self.conn, now=T(2026, 12, 8, 20, 30), send=slow,
                                       log=lambda m: None), ["Dinner check"])
        self.assertIn("probably", db.get_template(self.conn, 1)["last_result"])
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 31)), [])            # not sent twice

    def test_unapproved_job_never_runs(self):
        tid = self.job()
        self.conn.execute("UPDATE templates SET approved = 0 WHERE id = ?", (tid,))
        self.conn.commit()
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 30)), [])

    def test_paused_job_does_not_fire(self):
        tid = self.job()
        db.set_template_active(self.conn, tid, False)
        self.assertEqual(self.fire(T(2026, 12, 8, 20, 30)), [])


class Cli(Base):
    def test_job_add_quarterly_and_list(self):
        out = run("job-add", "Quarterly expenses", "--task", "do the expense report",
                  "--every", "quarterly", "--start", "2027-03-20", "--at", "10am")
        self.assertIn("quarterly on the 20th (Mar, Jun, Sep, Dec) at 10:00", out)
        self.assertIn("Approve", out)                    # made from a shell: waits for Alex
        t = db.get_template(db.connect(), 1)
        self.assertEqual((t["agent"], t["rule_n"], t["rule_day"], t["run_time"]), (1, 3, 20, "10:00"))
        self.assertIn("do the expense report", run("jobs", "--full"))

    def test_job_add_weekly_and_set(self):
        run("job-add", "Remodel watch", "--task", "x", "--every", "weekly", "--weekday", "fri", "--at", "18:00")
        self.assertIn("waiting for Alex's Approve", run("jobs"))
        conn = db.connect()
        conn.execute("UPDATE templates SET approved = 1")
        conn.commit()
        out = run("job-set", "j1", "--task", "something else")
        self.assertIn("Approve", out)
        self.assertEqual(db.get_template(db.connect(), 1)["approved"], 0)   # rewrite needs OK again
        # --resume from a shell must not approve it.
        self.assertIn("waiting for Alex's Approve", run("job-set", "j1", "--resume"))
        conn = db.connect()
        conn.execute("UPDATE templates SET approved = 1")
        conn.commit()
        self.assertIn("every Friday", run("jobs"))
        self.assertIn("[paused]", run("job-set", "j1", "--pause"))
        self.assertIn("at 19:00", run("job-set", "1", "--resume", "--at", "7pm"))
        run("job-set", "j1", "--drop")
        self.assertIn("No bot jobs", run("jobs"))

    def test_bad_weekday_is_a_clear_error(self):
        with self.assertRaises(SystemExit) as e:
            run("job-add", "X", "--task", "x", "--every", "weekly", "--weekday", "funday")
        self.assertIn("mon|tue", str(e.exception))

    def test_notify_fires_bot_jobs(self):
        run("job-add", "Ping", "--task", "say hi", "--every", "daily", "--at", "00:00")
        conn = db.connect()
        conn.execute("UPDATE templates SET approved = 1, created_at = '2026-01-01T00:00:00', "
                     "anchor_date = '2026-01-01'")
        conn.commit()
        got = []
        cos.cmd_notify(conn, cos.build_parser().parse_args(["notify"]), send=lambda m: None,
                       now=T.now().replace(hour=23, minute=59), bot=got.append)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].endswith("say hi"))


class Background(unittest.TestCase):
    def test_describe_schedule(self):
        d = jobs.describe_schedule
        self.assertEqual(d({"StartInterval": 300}), "every 5 minutes")
        self.assertEqual(d({"StartInterval": 60}), "every minute")
        self.assertEqual(d({"StartInterval": 10800}), "every 3 hours")
        self.assertEqual(d({"StartCalendarInterval": {"Hour": 17, "Minute": 0}}), "daily at 5 pm")
        self.assertEqual(d({"StartCalendarInterval": {"Weekday": 0, "Hour": 10, "Minute": 0}}), "Sundays at 10 am")
        self.assertEqual(d({"StartCalendarInterval": {"Minute": 0}}), "every hour")
        self.assertEqual(d({"StartCalendarInterval": [{"Hour": h, "Minute": 15} for h in range(0, 24, 3)]}),
                         "every 3 hours")
        self.assertEqual(d({"KeepAlive": True}), "always running")
        self.assertEqual(d({"StartCalendarInterval": [{"Weekday": 1, "Hour": 9, "Minute": 0},
                                                     {"Weekday": 4, "Hour": 9, "Minute": 0}]}),
                         "Mondays at 9 am; Thursdays at 9 am")

    def test_background_jobs_reads_plists_and_health(self):
        folder = tempfile.mkdtemp()

        def put(label, **kw):
            with open(os.path.join(folder, label + ".plist"), "wb") as f:
                plistlib.dump({"Label": label, **kw}, f)
        put("com.todoagent.run", StartCalendarInterval={"Hour": 17, "Minute": 0})
        put("com.budget.web", KeepAlive=True)
        put("com.shop.web", KeepAlive=True)
        put("com.google.keystone.agent", StartInterval=3600)
        put("com.new.thing", StartInterval=600)
        rows = jobs.background_jobs(folder, status={
            "com.todoagent.run": (None, 0), "com.budget.web": (None, 0), "com.new.thing": (None, 1),
            "com.shop.web": (123, -15)})
        by = {r["label"]: r for r in rows}
        self.assertNotIn("com.google.keystone.agent", by)
        self.assertEqual(by["com.todoagent.run"]["name"], "To-do agent: works on new to-dos")
        self.assertTrue(by["com.todoagent.run"]["ok"])
        self.assertEqual(by["com.budget.web"]["group"], "always")
        self.assertEqual(by["com.budget.web"]["health"], "not running")
        self.assertTrue(by["com.shop.web"]["ok"])          # running; -15 is an old restart
        self.assertEqual(by["com.new.thing"]["name"], "com.new.thing")     # unknown still shows
        self.assertIn("failed", by["com.new.thing"]["health"])


class Reminders(unittest.TestCase):
    def test_lists_only_repeating(self):
        import json
        path = os.path.join(tempfile.mkdtemp(), "r.json")
        with open(path, "w") as f:
            json.dump({"next_id": 3, "reminders": [
                {"id": 1, "when": "2026-12-08 08:00", "text": "vitamins", "repeat": "daily"},
                {"id": 2, "when": "2026-12-09 10:00", "text": "one-off", "repeat": None}]}, f)
        rows = jobs.telegram_reminders(path)
        self.assertEqual([r["text"] for r in rows], ["vitamins"])
        self.assertEqual(jobs.telegram_reminders("/nonexistent"), [])


class Pages(Base):
    def client(self):
        import app
        c = app.app.test_client()
        with c.session_transaction() as sess:
            sess["in"] = True
        return c

    def test_scheduled_page_and_actions(self):
        tid = self.job("monthly", run_time="10:00", title="Quarterly expenses",
                       rule_n=3, rule_day=20, anchor_date="2027-03-20")
        db.add_template(self.conn, "Pay rent", "monthly", rule_day=1)
        c = self.client()
        page = c.get("/scheduled").get_data(as_text=True)
        self.assertIn("Quarterly expenses", page)
        self.assertIn("quarterly on the 20th", page)
        self.assertIn("Pay rent", page)
        self.assertIn("Automatic routines", page)
        c.post(f"/scheduled/{tid}/time", data={"run_time": "11:30"})
        self.assertEqual(db.get_template(db.connect(), tid)["run_time"], "11:30")
        c.post(f"/scheduled/{tid}/time", data={"run_time": "25:99"})     # rejected
        self.assertEqual(db.get_template(db.connect(), tid)["run_time"], "11:30")
        conn = db.connect()
        conn.execute("UPDATE templates SET approved = 0 WHERE id = ?", (tid,))
        conn.commit()
        self.assertIn("needs your OK", c.get("/scheduled").get_data(as_text=True))
        c.post(f"/scheduled/{tid}/approve")
        row = db.get_template(db.connect(), tid)
        self.assertEqual(row["approved"], 1)
        self.assertEqual(row["created_at"][:10], db.today())     # counts from approval
        c.post(f"/scheduled/{tid}/pause")
        self.assertEqual(db.get_template(db.connect(), tid)["active"], 0)
        # Bot jobs stay off the Repeating page.
        self.assertNotIn("Quarterly expenses", c.get("/recurring").get_data(as_text=True))

    def test_repeating_form_monthly_ignores_the_days_box(self):
        c = self.client()
        c.post("/recurring/add", data={"title": "Pay rent", "rule_kind": "monthly",
                                       "rule_day": "1", "rule_n": "90"})
        t = db.connect().execute("SELECT * FROM templates").fetchone()
        self.assertIsNone(t["rule_n"])
        self.assertEqual(recur.describe(t), "monthly on the 1st")


if __name__ == "__main__":
    unittest.main()
