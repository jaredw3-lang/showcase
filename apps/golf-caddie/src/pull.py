"""Pull your Arccos data and cache it to data/*.json.

Arccos has no official API; this uses the (unofficial) `arccos` client, which
logs in with your ARCCOS_EMAIL / ARCCOS_PASSWORD and caches a JWT afterwards.
Run: `python src/pull.py`  (or `npm run`-style: see README).
"""
import os
import json

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(__file__))
load_dotenv(os.path.join(ROOT, ".env"))
DATA = os.environ.get("GOLF_DATA") or os.path.join(ROOT, "data")
os.makedirs(DATA, exist_ok=True)

from arccos import ArccosClient  # noqa: E402


def ser(x):
    return json.loads(json.dumps(x, default=lambda o: getattr(o, "__dict__", str(o))))


def save(name, obj):
    path = os.path.join(DATA, name + ".json")
    json.dump(ser(obj), open(path, "w"), indent=2)
    return path


def main():
    email = os.environ.get("ARCCOS_EMAIL")
    password = os.environ.get("ARCCOS_PASSWORD")
    if not email or not password:
        raise SystemExit("Set ARCCOS_EMAIL / ARCCOS_PASSWORD in .env")

    c = ArccosClient(email=email, password=password)
    print(f"Logged in: {c.email}  (user {c.user_id})")

    # Simple resources (no args).
    for name, fn in {
        "player_profile": lambda: c.stats.player_profile(),
        "handicap_current": lambda: c.handicap.current(),
        "handicap_history": lambda: c.handicap.history(),
        "smart_distances": lambda: c.clubs.smart_distances(),
        "shot_dispersion": lambda: c.clubs.shot_dispersion(),
        "season_stats": lambda: c.stats.tour_analytics_summary(),
        "personal_bests": lambda: c.stats.personal_bests(),
        "clubs_list": lambda: c.clubs.list(),
    }.items():
        try:
            save(name, fn())
            print(f"  saved {name}")
        except Exception as e:
            print(f"  SKIP {name}: {type(e).__name__}: {e}")

    # Recent rounds.
    rounds = ser(c.rounds.list(limit=25))
    save("rounds_recent", rounds)
    print(f"  saved rounds_recent ({len(rounds)} rounds)")

    # Strokes gained. The library's stats.strokes_gained() (/v2/sga/shots) is
    # rejected with "Not a valid token"; the dashboard analysis the Arccos web
    # app uses works, and holds the same numbers: strokes gained per category vs
    # a goal handicap, what's helping/hurting, per-round trend, miss patterns.
    # Arccos wants the goal as a negative number (-15 = a 15 handicap).
    goal = -abs(float(os.environ.get("GOAL_HCP") or 15))
    try:
        save("strokes_gained", c.stats.dashboard_analysis(goal_hcp=goal, no_of_rounds=20))
        print(f"  saved strokes_gained (last 20 rounds vs {abs(goal):g} handicap)")
    except Exception as e:
        print(f"  SKIP strokes_gained: {type(e).__name__}: {e}")

    # Per-round stats (fairways, greens, putts, strokes gained by category) for
    # the 10 most recent rounds; the hole-by-hole detail is dropped to keep it small.
    stats = {}
    for r in rounds[:10]:
        try:
            d = ser(c.stats.round_tour_analytics(r["roundId"]))
            d.pop("holes", None)
            stats[str(r["roundId"])] = d
        except Exception as e:
            print(f"  SKIP round_stats {r.get('roundId')}: {type(e).__name__}: {e}")
    save("round_stats", stats)
    print(f"  saved round_stats ({len(stats)} rounds)")

    c.close()
    print("Done. Cached to data/")


if __name__ == "__main__":
    main()
