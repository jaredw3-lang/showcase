"""Build fresh demo data for the golf caddie: a made-up 18-handicap, two weekly
practice notes, and a page of swing tips.

    GOLF_DATA=/tmp/golf/data GOLF_PROFILE=/tmp/golf/profile python3 demo_seed.py

Deletes those two folders first, so running it again resets the demo. Every
round, course and number here is invented.
"""
import datetime
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "src"))
DATA = os.environ.get("GOLF_DATA") or os.path.join(ROOT, "data")
PROFILE = os.environ.get("GOLF_PROFILE") or os.path.join(ROOT, "profile")
USER = "alex"

PROFILE_JSON = {
    "overall": {"handicap": 17.8, "total_rounds": 64, "holes_played": 1008, "avg_18_score_est": 90.1},
    "category_ranking_weak_to_strong": [
        {"category": "approach", "value": -18.2}, {"category": "chip", "value": -14.0},
        {"category": "drive", "value": -9.5}, {"category": "putt", "value": -7.1}, {"category": "sand", "value": -3.0}],
    "biggest_leaks": ["approach", "chip"],
    "strengths": ["sand", "putt"],
    "clubs": [
        {"label": "Driver", "carry_yd": 232, "miss": "starts right, fades more"},
        {"label": "3-wood", "carry_yd": 208, "miss": "low left when rushed"},
        {"label": "Hybrid", "carry_yd": 186},
        {"label": "5-iron", "carry_yd": 168, "miss": "short of the target"},
        {"label": "7-iron", "carry_yd": 148, "miss": "short of the target"},
        {"label": "9-iron", "carry_yd": 126},
        {"label": "PW", "carry_yd": 112},
        {"label": "SW", "carry_yd": 82},
    ],
    "strokes_gained": {
        "goal_handicap": 15, "rounds_covered": 20,
        "per_round": {"total": -3.6, "driving": -0.4, "approach": -2.1, "short_game": -0.8, "putting": -0.3},
        "hurting": [{"area": "approach", "what": "approaches from 150-200 yd", "sg": -1.2},
                    {"area": "short", "what": "pitches from 25-50 yd", "sg": -0.6}],
        "approach_misses_pct": {"gir": 24, "short": 44, "long": 9, "left": 11, "right": 12},
    },
}

TIPS = [
    ("Slicing the driver", "Tee it higher and feel the right elbow stay close on the way down."),
    ("Thin irons", "Ball one inch back; keep the chest over it through impact."),
    ("Chunked chips", "Weight left, hands ahead, let the bounce skim the grass."),
    ("Nervous on the first tee", "Three-quarter swing, aim at the widest part of the fairway."),
    ("Short putts", "Pick a spot an inch in front of the ball and roll it over the spot."),
]
LEARNED = [
    ("Pulling short irons", "Hold the finish for a two-count", "confirmed 3×"),
    ("Topping fairway woods", "Sweep it, don't hit down", "confirmed 1×"),
]


def _round(date, course, score, to_par, sg, fairways, gir, putts):
    return {"date": date, "course": course, "holes": 18, "to_par": to_par, "score": score,
            "strokes_gained": sg, "fairways_hit": fairways, "greens_in_regulation": gir, "putts": putts}


def build():
    for path in (DATA, PROFILE):
        if os.path.isdir(path):
            shutil.rmtree(path)
    os.makedirs(os.path.join(DATA, "recaps"))
    os.makedirs(os.path.join(DATA, "live"))
    json.dump(PROFILE_JSON, open(os.path.join(DATA, "profile.json"), "w"), indent=2)

    today = datetime.date.today()
    last_sunday = today - datetime.timedelta(days=(today.weekday() + 1) % 7)
    weeks = [
        (last_sunday, "Your best round in a month: the short game held up",
         [_round(last_sunday.strftime("%a %b %-d"), "Harbor Links", 87, "+15",
                 {"total": -1.4, "driving": 0.2, "approach": -1.6, "short_game": 0.4, "putting": -0.4}, 8, 6, 31)],
         ["87 is your lowest score in six rounds; approach play is still where most strokes go (-1.6).",
          "Up-and-downs went 5 for 12, well above your usual 3; the pitch-box work is showing."],
         [{"title": "Past-the-pin ladder",
           "how": "Targets at 130, 145 and 160 yd. Take the club whose carry is at least 5 yd past each one.",
           "target": "9 of 12 finish pin-high or long."},
          {"title": "30-50 yd pitch box",
           "how": "Five balls each to flags at 30, 40 and 50 yd with the SW.",
           "target": "9 of 15 inside 15 ft."}],
         "Past the flag, every approach. Long is the miss you can afford."),
        (last_sunday - datetime.timedelta(days=7), "Two rounds, same story: approaches finish short",
         [_round((last_sunday - datetime.timedelta(days=8)).strftime("%a %b %-d"), "Cypress Flats", 92, "+20",
                 {"total": -4.1, "driving": -0.6, "approach": -2.4, "short_game": -0.7, "putting": -0.4}, 6, 4, 33),
          _round((last_sunday - datetime.timedelta(days=7)).strftime("%a %b %-d"), "Harbor Links", 90, "+18",
                 {"total": -3.2, "driving": 0.1, "approach": -2.0, "short_game": -0.9, "putting": -0.4}, 7, 5, 34)],
         ["Of 22 missed greens, 15 were short: you're choosing clubs by your best shot, not your average.",
          "Driving was steady in round two (+0.1): keep the higher tee."],
         [{"title": "Stock-carry check",
           "how": "Ten balls each with the 7-iron and 5-iron; note where most of them land, not the best one.",
           "target": "Write down the middle carry for each club."}],
         "Club up when in doubt."),
    ]
    for day, headline, rounds, takeaways, drills, thought in weeks:
        record = {"date": day.isoformat(), "subject": f"⛳ Your golf week — {len(rounds)} round(s)",
                  "rounds": rounds, "headline": headline, "takeaways": takeaways, "drills": drills,
                  "on_course_thought": thought}
        json.dump(record, open(os.path.join(DATA, "recaps", f"{day.isoformat()}.json"), "w"), indent=2)

    import users
    users.TIPS_ROOT = os.path.join(PROFILE, "users")
    users.write_tips(USER, [{"situation": s, "cue": c} for s, c in TIPS])
    with open(users.learned_path(USER), "w") as fh:
        fh.write(users.LEARNED_HEADER + "".join(
            f"- **{s}** -> {c} _(learned {(today - datetime.timedelta(days=20)).isoformat()}, {n})_\n"
            for s, c, n in LEARNED))
    print(f"golf demo data ready: {DATA}, {PROFILE}")


if __name__ == "__main__":
    build()
