"""Build a fresh demo database: the starter program plus four weeks of history.

    WORKOUTS_DB=data/demo.db python3 demo_seed.py

Deletes the database at WORKOUTS_DB (or the default path) first, so running it
again resets the demo. All of the people, numbers and notes here are made up.
"""
import datetime
import json
import os

import db
import seed

START_WEIGHTS = {  # lb per dumbbell, first session; +2.5 lb every second time
    "DB bench press": 35, "Single-arm DB row": 40, "Goblet squat": 40, "Split squat": 20,
    "DB lateral raise": 12.5, "Standing DB overhead press": 25, "Chest-supported DB row": 30,
    "Romanian deadlift": 40, "Hip thrust": 50, "Hammer curl": 20,
}
REPS = {"DB lateral raise": 14, "Hip thrust": 11, "Chest-supported DB row": 11, "Hammer curl": 12,
        "Single-arm DB row": 10, "Goblet squat": 10}
NOTES = ["Felt strong.", "Short on sleep, kept it easy.", "", "Last set of RDLs was a grind.",
         "Added a set of lateral raises at the end.", "", "Great session.", "Knees felt good on split squats."]


def build():
    path = db.DB_PATH
    if os.path.exists(path):
        os.remove(path)
    conn = db.connect()
    seed.seed(conn)

    today = datetime.datetime.now().replace(hour=7, minute=10, second=0, microsecond=0)
    rotation = [db.get_workout(conn, code="A"), db.get_workout(conn, code="B")]
    days_ago = [27, 25, 22, 20, 18, 15, 13, 11, 8, 6, 4, 1]
    for i, ago in enumerate(days_ago):
        w = rotation[i % 2]
        started = today - datetime.timedelta(days=ago)
        sid = db.start_session(conn, w["id"])
        tree = db.workout_tree(conn, w["id"])
        clock = started
        for block in tree["blocks"]:
            for ex in block["exercises"]:
                if ex["track"] == "load" and ex["name"] in START_WEIGHTS:
                    weight = START_WEIGHTS[ex["name"]] + 2.5 * (i // 4)
                    for set_no in (1, 2, 3):
                        clock += datetime.timedelta(minutes=3)
                        reps = REPS.get(ex["name"], 9) - (1 if set_no == 3 and i % 3 == 0 else 0)
                        set_id = db.log_set(conn, sid, ex["name"], weight=weight, reps=reps,
                                            exercise_id=ex["id"], set_no=set_no)
                        conn.execute("UPDATE sets SET created_at = ? WHERE id = ?",
                                     (clock.isoformat(timespec="seconds"), set_id))
                elif ex["track"] == "time":
                    for set_no in (1, 2):
                        clock += datetime.timedelta(minutes=1)
                        set_id = db.log_set(conn, sid, ex["name"], seconds=30 + 5 * (i // 3),
                                            exercise_id=ex["id"], set_no=set_no)
                        conn.execute("UPDATE sets SET created_at = ? WHERE id = ?",
                                     (clock.isoformat(timespec="seconds"), set_id))
        finished = clock + datetime.timedelta(minutes=8)
        db.finish_session(conn, sid, feel=[4, 3, 4, 5, 3, 4, 4, 5][i % 8], notes=NOTES[i % len(NOTES)])
        conn.execute("UPDATE sessions SET started_at = ?, finished_at = ? WHERE id = ?",
                     (started.isoformat(timespec="seconds"), finished.isoformat(timespec="seconds"), sid))

    # A sample coach conversation and the suggestion it produced.
    stamp = (today - datetime.timedelta(days=1, hours=-1)).isoformat(timespec="seconds")
    for role, text in [
        ("user", "Goblet squats are getting easy at 45. What next?"),
        ("assistant", "You've hit 3 × 10 at 45 lb two sessions running, so the rep range says go up. "
                      "Your heaviest dumbbell pair is the limit for goblet squats soon, so I'd suggest "
                      "swapping to a front-foot-elevated split squat on A days: it's harder at the same "
                      "weight. I've put that in Changes for you to confirm."),
    ]:
        conn.execute("INSERT INTO messages (session_id, role, content, created_at) VALUES (NULL, ?, ?, ?)",
                     (role, text, stamp))
    squat = conn.execute("SELECT id FROM exercises WHERE name = 'Goblet squat'").fetchone()
    db.add_change(conn, "Goblet squat is maxing out the available dumbbells. Swap it for a front-foot-elevated "
                        "split squat, which is harder at the same weight.",
                  {"op": "edit", "exercise_id": squat["id"], "name": "Front-foot-elevated split squat",
                   "dose": "3 × 8 ea", "note": "Front foot on a 2–3 inch plate. Back knee to the floor."},
                  source="coach")
    conn.commit()
    print(f"demo database ready: {path}")


if __name__ == "__main__":
    build()
