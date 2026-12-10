"""Derive a player profile from the cached Arccos data (run pull.py first).

Writes:
  data/profile.json          - structured profile (fed to the caddie/coach)
  profile/player-profile.md  - human-readable summary

Arccos category "handicaps": less negative = stronger, more negative = a bigger
leak (verified against overall + golf sense). Dispersion xMean: + = right, - = left.
"""
import os
import json

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(__file__))
load_dotenv(os.path.join(ROOT, ".env"))
DATA = os.environ.get("GOLF_DATA") or os.path.join(ROOT, "data")
PROFILE = os.environ.get("GOLF_PROFILE") or os.path.join(ROOT, "profile")
os.makedirs(PROFILE, exist_ok=True)

# Arccos's API only exposes an internal skill number, not your real (GHIN)
# handicap index — set HANDICAP in .env for the true one.
def _real_handicap():
    v = os.environ.get("HANDICAP")
    try:
        return float(v) if v else None
    except ValueError:
        return None


def load(name):
    return json.load(open(os.path.join(DATA, name + ".json")))


def infer_club(dist):
    """Rough club label from carry distance (yd). Approximate — user can rename."""
    if dist is None:
        return "wedge/other"
    for lo, name in [(235, "Driver"), (205, "3-wood"), (185, "5-wood/hybrid"),
                     (170, "hybrid / 4-iron"), (158, "5-iron"), (148, "6-iron"),
                     (138, "7-iron"), (128, "8-iron"), (115, "9-iron"),
                     (100, "PW"), (85, "GW"), (72, "SW")]:
        if dist >= lo:
            return name
    return "LW"


def bias_word(x):
    a = abs(x)
    dirn = "right" if x > 0 else "left"
    if a < 4:
        return "fairly straight"
    return f"{'slight' if a < 8 else 'moderate' if a < 13 else 'strong'} miss {dirn}"


def load_opt(name):
    path = os.path.join(DATA, name + ".json")
    return json.load(open(path)) if os.path.exists(path) else None


def _v(x):
    """Arccos wraps most numbers as {"unit": ..., "value": ...}."""
    return x.get("value") if isinstance(x, dict) and "value" in x else x


INSIGHT_LABELS = {
    "approachByTerrain": "approaches from the {}",
    "approachByPinDistance": "approaches from {}",
    "distanceVsAccuracy": "driving {}",
    "puttingByLength": "putts from {}",
    "chipByPinDistance": "chips from {}",
    "sandByPinDistance": "bunker shots from {}",
}


def sg_digest(sg):
    """Boil Arccos's dashboard analysis down to what a coach needs.

    Strokes gained are per round versus the goal handicap (GOAL_HCP, default 15):
    negative = losing strokes to a 15-handicapper there.
    """
    if not sg:
        return None
    o, d, a, sh, pu = (sg.get(k, {}) for k in ("overall", "driving", "approach", "short", "putting"))
    sec = o.get("overallSection", {})
    ins = o.get("caddieInsights", {})

    def insight(i):
        where = _v(i.get("fromDistance")) or i.get("from") or ""
        unit = {"Yards": "yd", "ft": "ft"}.get((i.get("fromDistance") or {}).get("unit"), "")
        what = INSIGHT_LABELS.get(i.get("label"), i.get("label") + " {}").format(f"{where} {unit}".strip())
        return {"area": i.get("shotType"), "what": what, "sg": i.get("sga")}

    gir = a.get("gir", {})
    acc = d.get("drivingAccuracy", {})
    putts = pu.get("avgPuttsPerRound", {})
    score = o.get("scoreAnalysis", {})
    return {
        "goal_handicap": abs(float(os.environ.get("GOAL_HCP") or 15)),
        "rounds_covered": len(o.get("trendAnalysis") or []),
        "per_round": {"total": sec.get("sga"), "driving": sec.get("drivingSga"), "approach": sec.get("approachSga"),
                      "short_game": sec.get("shortSga"), "putting": sec.get("puttingSga")},
        "helping": [insight(i) for i in ins.get("helping", [])],
        "hurting": [insight(i) for i in ins.get("hurting", [])],
        "approach_by_distance_yd": {_v(x["slab"]): x["sga"] for x in a.get("approachByPinDistance", [])},
        "approach_by_lie": {x["terrain"]: x["sga"] for x in a.get("approachByTerrain", [])},
        "approach_misses_pct": {k: _v(gir.get(k)) for k in ("gir", "short", "long", "left", "right")},
        "approach_proximity_ft": {"all": _v((gir.get("allApproach") or {}).get("actual")),
                                  "goal": _v((gir.get("allApproach") or {}).get("goal"))},
        "driving": {"avg_yd": _v((d.get("drivingDistance") or {}).get("averageDistance")),
                    "fairway_pct": _v((acc.get("hitFairway") or {}).get("percentage")),
                    "miss_left_pct": _v((acc.get("missedLeft") or {}).get("percentage")),
                    "miss_right_pct": _v((acc.get("missedRight") or {}).get("percentage")),
                    "sg_penalties": (d.get("distanceVsAccuracy") or {}).get("sgPenalties")},
        "chipping": [{"from_yd": _v(x["slab"]), "up_and_down_pct": _v(x.get("upAndDown")),
                      "goal_pct": _v(x.get("upAndDownGoal")), "leave_ft": _v(x.get("avgDistanceToPin"))}
                     for x in sh.get("chippingAccuracy", [])],
        "putting_by_length_ft": {_v(x["slab"]): x["sga"] for x in pu.get("puttingByLength", [])},
        "putts_per_round": (putts.get("perRound") or {}).get("actual"),
        "three_putt_pct": _v((putts.get("threePutt") or {}).get("actual")),
        "one_putt_pct": _v((putts.get("onePutt") or {}).get("actual")),
        "double_bogey_plus_pct": _v((score.get("doubleplus") or {}).get("actual")),
        "avg_score_by_par": {k: v.get("score") for k, v in (score.get("parsData") or {}).items()},
        "trend_oldest_to_newest": [{"date": t["date"][:10], "course": t.get("courseName"), "holes": t.get("noOfHoles"),
                                    "to_par": t.get("scoreToPar"), "sg_total": t.get("overallSga")}
                                   for t in sorted(o.get("trendAnalysis") or [], key=lambda t: t["date"])],
    }


def main():
    pp = load("player_profile")
    hc = load("handicap_current")
    hist = load("handicap_history")
    dists = {d["clubId"]: d for d in load("smart_distances")}
    disp = {d["clubId"]: d for d in load("shot_dispersion")["clubs"]}

    # ---- Category ranking (weakest first = most negative) ----
    cats = {k.replace("Hcp", ""): v for k, v in hc.items() if k.endswith("Hcp") and k != "userHcp"}
    ranked = sorted(cats.items(), key=lambda kv: kv[1])  # most negative (weakest) first
    weaknesses = [name for name, _ in ranked if _ < hc["userHcp"]]  # worse than overall
    strengths = [name for name, _ in ranked if _ >= hc["userHcp"]][::-1]

    # ---- Clubs: distance + miss bias, sorted long -> short ----
    clubs = []
    for cid, d in dists.items():
        dist = (d.get("smartDistance") or {}).get("distance")
        dp = disp.get(cid, {})
        clubs.append({
            "clubId": cid,
            "label": infer_club(dist),
            "carry_yd": round(dist) if dist else None,
            "range_yd": [round((d.get("range") or {}).get("low", 0)) or None,
                         round((d.get("range") or {}).get("high", 0)) or None],
            "miss": bias_word(dp["xMean"]) if "xMean" in dp else None,
            "lateral_bias": round(dp["xMean"], 1) if "xMean" in dp else None,
            "usage": (d.get("usage") or {}).get("count"),
        })
    clubs = [c for c in clubs if c["carry_yd"]]
    clubs.sort(key=lambda c: -c["carry_yd"])

    # ---- Handicap trend (chronological: history is newest-first) ----
    trend = [round(h["userHcp"], 2) for h in hist][::-1]

    avg_score = round(pp["shotsPlayed"] / pp["holesPlayed"] * 18, 1) if pp.get("holesPlayed") else None

    profile = {
        "overall": {
            "handicap": _real_handicap(),  # your real index from .env (Arccos doesn't expose it)
            "total_rounds": pp.get("totalRounds"),
            "holes_played": pp.get("holesPlayed"),
            "avg_18_score_est": avg_score,
        },
        "category_ranking_weak_to_strong": [{"category": n, "value": round(v, 1)} for n, v in ranked],
        "biggest_leaks": weaknesses,
        "strengths": strengths,
        "clubs": clubs,
        "handicap_trend_userHcp": trend,
        "strokes_gained": sg_digest(load_opt("strokes_gained")),
    }
    json.dump(profile, open(os.path.join(DATA, "profile.json"), "w"), indent=2)

    # ---- Human-readable markdown ----
    lines = [
        "# Player profile (from Arccos)", "",
        f"- **Handicap:** {_real_handicap()}  ·  **rounds:** {pp.get('totalRounds')}  ·  **est. 18-hole avg:** {avg_score}",
        "",
        "## Where you gain/lose strokes (weakest first)",
    ]
    for n, v in ranked:
        tag = "  ← biggest leak" if n == ranked[0][0] else ("  ← strength" if n == ranked[-1][0] else "")
        lines.append(f"- **{n}**: {round(v,1)}{tag}")
    lines += ["", "## Clubs (real carry + miss tendency)", "", "| Club (inferred) | Carry | Miss tendency |", "|---|---|---|"]
    for c in clubs:
        lines.append(f"| {c['label']} | {c['carry_yd']} yd | {c['miss'] or '-'} |")
    sgd = profile["strokes_gained"]
    if sgd:
        pr = sgd["per_round"]
        lines += ["", f"## Strokes gained per round vs a {sgd['goal_handicap']:g} handicap (last {sgd['rounds_covered']} rounds)", ""]
        lines += [f"- **{k.replace('_', ' ')}**: {v:+}" for k, v in pr.items() if v is not None]
        lines += ["", "Hurting most: " + "; ".join(f"{i['what']} ({i['sg']:+})" for i in sgd["hurting"]),
                  "", "Approach misses: " + ", ".join(f"{k} {v}%" for k, v in sgd["approach_misses_pct"].items() if v is not None)]
    lines += ["", "## Handicap trend (userHcp, oldest→newest)", "", "`" + " ".join(str(t) for t in trend) + "`", ""]
    open(os.path.join(PROFILE, "player-profile.md"), "w").write("\n".join(lines))

    print("Wrote data/profile.json and profile/player-profile.md")
    print(f"  biggest leaks: {weaknesses}")
    print(f"  strengths: {strengths}")


if __name__ == "__main__":
    main()
