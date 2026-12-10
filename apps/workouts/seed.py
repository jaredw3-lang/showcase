"""Seed a starter program: a simple home A/B dumbbell routine.

    python3 seed.py          # refuses if the database already has a program

Run once. After that the program lives in the database and changes through the
app (coach suggestions, manual edits), so this file is the starting point, not
the source of truth: editing it later changes nothing. Replace WORKOUTS, PAGES
and LEARNINGS with your own program before the first run.

Exercise tuple: (name, dose, note, tag, pill, track)
  tag   '' | 'prev' (folded-in prevention work) | 'atg' (loaded end range)
  pill  a short label shown next to the exercise ('hip', 'core', ...)
  track 'load' logs weight + reps · 'time' logs seconds · 'none' is not logged
"""
import sys

import db

P = "prev"

WORKOUTS = [
    {
        "code": "A", "name": "Workout A", "rotation": 1,
        "lede": "Horizontal push + pull and squat-pattern legs. Bench anchors the push, "
                "single-arm row anchors the pull.",
        "blocks": [
            ("Warm-up", "~6 min", [
                ("Arm circles + shoulder rolls", "45 sec", "", "", "", "none"),
                ("Bodyweight squat", "×10", "Slow, full range. Sit between the heels.", "", "", "none"),
                ("Cat-cow", "×8", "Move one segment at a time.", P, "back", "none"),
                ("Band pull-aparts", "×15", "Shoulder blades back and down.", P, "shoulder", "none"),
            ]),
            ("Strength", "~30 min · rest 90s", [
                ("DB bench press", "3 × 8–10", "Elbows ~45° from the body. Two-second lower.", "", "", "load"),
                ("Single-arm DB row", "3 × 10 ea", "Pull to the hip, not the chest.", "", "", "load"),
                ("Goblet squat", "3 × 10", "Heels down, chest tall, elbows inside the knees at the bottom.", "", "", "load"),
                ("Split squat", "3 × 8 ea", "Front knee travels over the toes. Add load once 3 × 10 is easy.", "", "", "load"),
                ("DB lateral raise", "2 × 12–15", "Lead with the elbows. Light is fine.", "", "", "load"),
            ]),
            ("Core", "~5 min", [
                ("Dead bug", "2 × 8 ea", "Low back stays glued to the floor.", P, "core", "none"),
                ("Side plank", "2 × 30s ea", "", P, "core", "time"),
            ]),
            ("Cool-down", "~4 min", [
                ("Couch stretch", "45 sec ea", "Squeeze the glute to sink deeper.", "", "", "none"),
                ("Child's pose", "60 sec", "", "", "", "none"),
            ]),
        ],
    },
    {
        "code": "B", "name": "Workout B", "rotation": 1,
        "lede": "Vertical push + pull and hinge-pattern legs. Overhead press anchors the "
                "push, the Romanian deadlift anchors the legs.",
        "blocks": [
            ("Warm-up", "~6 min", [
                ("Hip circles", "×8 ea way", "", "", "", "none"),
                ("Glute bridge", "×12", "Pause one second at the top.", P, "hip", "none"),
                ("Thoracic rotations", "×8 ea", "On all fours, hand behind the head.", P, "back", "none"),
            ]),
            ("Strength", "~30 min · rest 90s", [
                ("Standing DB overhead press", "3 × 8", "Ribs down, squeeze the glutes.", "", "", "load"),
                ("Chest-supported DB row", "3 × 10–12", "Bench on an incline, chest stays on the pad.", "", "", "load"),
                ("Romanian deadlift", "3 × 8–10", "Soft knee, hinge until the hamstrings load, squeeze at the top.", "", "", "load"),
                ("Hip thrust", "3 × 10–12", "Upper back on the bench, DB across the hips.", "", "", "load"),
                ("Hammer curl", "2 × 12", "", "", "", "load"),
            ]),
            ("Core", "~5 min", [
                ("Pallof press (band)", "2 × 10 ea", "Resist the rotation.", P, "core", "none"),
                ("Plank", "2 × 45s", "", P, "core", "time"),
            ]),
            ("Cool-down", "~4 min", [
                ("Figure-4 glute stretch", "45 sec ea", "", "", "", "none"),
                ("Doorway chest stretch", "45 sec", "", "", "", "none"),
            ]),
        ],
    },
    {
        "code": "AM", "name": "Morning mobility", "rotation": 0,
        "lede": "~8 minutes, daily. Unloaded mobility for hips, ankles and upper back.",
        "blocks": [
            ("Routine", "~8 min · daily", [
                ("Ankle knee-to-wall", "×10 ea", "Heel stays down.", P, "ankle", "none"),
                ("90/90 hip switches", "×8 ea", "", P, "hip", "none"),
                ("Deep squat hold", "60 sec", "Hold onto a door frame if needed.", P, "hip", "none"),
                ("Wall slides", "×10", "Forearms on the wall, slide up without shrugging.", P, "shoulder", "none"),
            ]),
        ],
    },
]

PAGES = [
    ("mobility", "Mobility", """
The out-of-gym work. Small and daily beats long and occasional.

## Daily
- **Morning mobility** (8 min): the AM routine in the program.
- **Hourly reset at the desk**: stand up, roll the shoulders back, look around.

## Before a run or a round of golf
- Leg swings · hip circles · thoracic rotations · a few bodyweight squats
"""),
    ("progression", "Progression", """
How the weights go up.

## Double progression
- Each lift has a rep range (for example **3 × 8–10**).
- When every set hits the top of the range with good form, go up one dumbbell step next time.
- If a set falls below the bottom of the range, stay at that weight.

## Deload
- Every 6–8 weeks, or when sleep and energy are poor: one week at half the sets.
"""),
]

LATER = []

LEARNINGS = [
    ("2026-11-02", "Goblet squat depth is limited by the ankles, not the hips",
     "Squats got deeper on days after the ankle knee-to-wall drill.\n"
     "A small plate under the heels gave the same depth straight away.",
     "Ankle knee-to-wall is in the morning routine."),
]


def _insert_workout(conn, w, position):
    wid = conn.execute(
        "INSERT INTO workouts (code, name, lede, rotation, position) VALUES (?, ?, ?, ?, ?)",
        (w["code"], w["name"], w["lede"], w["rotation"], position)).lastrowid
    for bpos, (bname, meta, exercises) in enumerate(w["blocks"]):
        bid = conn.execute(
            "INSERT INTO blocks (workout_id, position, name, meta) VALUES (?, ?, ?, ?)",
            (wid, bpos, bname, meta)).lastrowid
        for epos, (name, dose, note, tag, pill, track) in enumerate(exercises):
            conn.execute(
                "INSERT INTO exercises (block_id, position, name, dose, note, tag, pill, track) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (bid, epos, name, dose, note, tag, pill, track))


def _mark(conn, key):
    conn.execute("INSERT INTO imports (created_at, source, result, saved_at) VALUES (?, ?, '{}', ?)",
                 (db.now(), key, db.now()))


def add_later(conn):
    """Insert LATER workouts into an already-seeded database, once each."""
    added = []
    for key, w in LATER:
        if conn.execute("SELECT 1 FROM imports WHERE source = ?", (key,)).fetchone():
            continue
        if not db.get_workout(conn, code=w["code"]):
            pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM workouts").fetchone()["n"]
            _insert_workout(conn, w, pos)
            added.append(w["name"])
        _mark(conn, key)
    conn.commit()
    return added


def seed(conn):
    if conn.execute("SELECT COUNT(*) AS n FROM workouts").fetchone()["n"]:
        return False
    for wpos, w in enumerate(WORKOUTS):
        _insert_workout(conn, w, wpos)
    for key, _ in LATER:
        _mark(conn, key)
    for pos, (slug, title, body) in enumerate(PAGES):
        db.save_page(conn, slug, title, body.strip(), position=pos)
    for learned_on, title, body, tie in LEARNINGS:
        db.add_learning(conn, title, body, tie, learned_on=learned_on)
    conn.commit()
    return True


if __name__ == "__main__":
    conn = db.connect()
    if seed(conn):
        print(f"Seeded {db.DB_PATH}")
    else:
        print("Program already present — nothing changed.", file=sys.stderr)
