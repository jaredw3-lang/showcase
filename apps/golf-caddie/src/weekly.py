"""Weekly job (Sunday night, on the home Mac): refresh Arccos data + email a coaching recap.

Re-pulls Arccos, rebuilds the profile, and — if any rounds were played in the last
7 days — has Claude write a short recap (rounds played, how you're trending, lessons
for next week) and emails it. No rounds that week => no email.

Runs on the home Mac (launchd, see mac/), not the droplet: DigitalOcean blocks
outbound SMTP, which silently ate every recap from August to October 2026.

  python src/weekly.py              # the weekly run
  python src/weekly.py --days 75    # catch-up recap covering a longer stretch
  python src/weekly.py --dry-run    # print the recap instead of emailing it
  python src/weekly.py --no-email   # save + push the recap without emailing

Each recap (email, takeaways, drills, a stats snapshot) is saved to data/recaps/
and fed into the next one, so the coach follows up on last week's plan. The
recaps are rsynced to the droplet for the caddie app's Practice tab.

Env: ARCCOS_*, ANTHROPIC_API_KEY, EMAIL_FROM, EMAIL_APP_PASSWORD, EMAIL_TO (Gmail SMTP).
"""
import os
import sys
import json
import argparse
import ssl
import smtplib
import datetime
from email.message import EmailMessage

from dotenv import load_dotenv
import anthropic

ROOT = os.path.dirname(os.path.dirname(__file__))
load_dotenv(os.path.join(ROOT, ".env"))
DATA = os.environ.get("GOLF_DATA") or os.path.join(ROOT, "data")

import pull      # noqa: E402  (same src/ dir)
import profile   # noqa: E402


def _parse(ts):
    return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _to_par(n):
    return "E" if n == 0 else f"{n:+d}"


def rounds_last_week(days=7):
    """Rounds in the window, with score to par and the per-round stats Arccos keeps."""
    rounds = json.load(open(os.path.join(DATA, "rounds_recent.json")))
    stats = _load("round_stats") or {}
    trend = {str(t["roundId"]): t for t in
             ((_load("strokes_gained") or {}).get("overall", {}).get("trendAnalysis") or [])}
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    out = []
    for r in rounds:
        ts = r.get("startTime")
        if not ts:
            continue
        try:
            d = _parse(ts)
        except Exception:
            continue
        if d < cutoff:
            continue
        rid = str(r.get("roundId"))
        s, t = stats.get(rid, {}), trend.get(rid, {})
        score = r.get("noOfShots")
        to_par = t.get("scoreToPar")
        if to_par is None and s.get("par"):
            to_par = score - s["par"]
        rnd = {
            "date": d.strftime("%a %b %-d"),
            "course": t.get("courseName"),
            "holes": r.get("noOfHoles"),
            "to_par": _to_par(to_par) if to_par is not None else None,
            "score": score,
        }
        if t:
            rnd["strokes_gained"] = {"total": t.get("overallSga"), "driving": t.get("drivingSga"),
                                     "approach": t.get("approachSga"), "short_game": t.get("shortSga"),
                                     "putting": t.get("puttingSga")}
        if s:
            rnd.update({
                "fairways_hit": s.get("noOfFairWaysHit"), "fairways_missed_left": s.get("noOfFairWaysLeft"),
                "fairways_missed_right": s.get("noOfFairWaysRight"), "greens_in_regulation": s.get("noOfGirsHit"),
                "putts": s.get("noOfPutts"), "up_and_downs": f"{s.get('noOfUpDownSuccesses')}/{s.get('noOfUpDownChances')}",
                "penalties": sum(s.get(k) or 0 for k in s if k.endswith("PlusOnePenalties"))
                + 2 * sum(s.get(k) or 0 for k in s if k.endswith("PlusTwoPenalties")),
            })
        out.append((d, rnd))
    return [rnd for _, rnd in sorted(out, key=lambda x: x[0])]


def _load(name):
    path = os.path.join(DATA, name + ".json")
    return json.load(open(path)) if os.path.exists(path) else None


SYSTEM = """You are a golfer's personal coach writing their weekly email from their Arccos shot data. \
The player wants real analysis, not a recap of numbers: what actually cost them strokes, why, \
and what to do about it.

Format (plain text email; no markdown symbols like # or *; short section labels on their own line are fine):

1. Scoreboard: one line per round, e.g. "Sun Oct 4 - Harbor Links, 18 holes: +19". Always give scores \
relative to par (the to_par field), never the raw stroke count.

2. The analysis (this is the heart of the email, most of the words go here). Using strokes gained \
(negative = strokes lost to a player of the goal handicap), work out where this period's strokes went, \
by category, and compare with the player's normal pattern over their recent rounds. Be specific and \
connect the dots: e.g. if approaches are the leak, use the miss pattern (short/long/left/right), the \
distance bands and the lie to say what is likely going on (e.g. misjudging carry and coming up short \
means clubbing up), and how that feeds into other numbers (missed greens -> more chips -> fewer \
up-and-downs). Call out what went well with the same specificity. Note the direction of the trend \
over recent rounds. Every claim must come from the data; do not invent numbers or a handicap.

3. This week's practice: two or three concrete drills, each with a measurable target, aimed at the \
biggest leaks. And one simple on-course thought for the next round.

Follow-up: `previous_coaching` holds your last few weekly notes (newest first): the takeaways, the \
drills you set and a snapshot of their stats at the time. Open the analysis by following up on last \
time's focus: compare the snapshot with the current numbers and say plainly whether it moved. Build \
on the plan rather than restarting it; keep a drill if the leak is still there, change it if it's fixed \
or not working. If previous_coaching is empty, this is the first note.

Tone: a sharp, honest coach who knows this player. Direct, warm, no filler or pep-talk clichés, no \
apologies. Do not write a subject line. Sign off as 'Your caddie'."""


RECAPS = os.path.join(DATA, "recaps")

# The email plus the pieces the caddie app's Practice tab shows.
RECAP_SCHEMA = {
    "type": "object",
    "properties": {
        "email": {"type": "string", "description": "The full email body, plain text."},
        "headline": {"type": "string", "description": "One sentence: the main story of this period."},
        "takeaways": {"type": "array", "items": {"type": "string"},
                      "description": "3-5 short, specific takeaways from the analysis."},
        "drills": {"type": "array", "items": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "how": {"type": "string"}, "target": {"type": "string"}},
            "required": ["title", "how", "target"], "additionalProperties": False}},
        "on_course_thought": {"type": "string"},
    },
    "required": ["email", "headline", "takeaways", "drills", "on_course_thought"],
    "additionalProperties": False,
}


def stats_snapshot(prof):
    """The handful of numbers next week's note compares against."""
    sg = prof.get("strokes_gained") or {}
    return {
        "strokes_gained_per_round": sg.get("per_round"),
        "approach_misses_pct": sg.get("approach_misses_pct"),
        "approach_by_distance_yd": sg.get("approach_by_distance_yd"),
        "fairway_pct": (sg.get("driving") or {}).get("fairway_pct"),
        "chipping": sg.get("chipping"),
        "putting_by_length_ft": sg.get("putting_by_length_ft"),
        "putts_per_round": sg.get("putts_per_round"),
        "double_bogey_plus_pct": sg.get("double_bogey_plus_pct"),
    }


def previous_recaps(n=3):
    if not os.path.isdir(RECAPS):
        return []
    out = []
    for name in sorted(os.listdir(RECAPS), reverse=True)[:n]:
        r = json.load(open(os.path.join(RECAPS, name)))
        out.append({k: r.get(k) for k in ("date", "headline", "takeaways", "drills", "on_course_thought", "snapshot")})
    return out


def save_recap(recap, rounds, prof, subject):
    os.makedirs(RECAPS, exist_ok=True)
    today = datetime.date.today().isoformat()
    record = {"date": today, "subject": subject, "rounds": rounds, "snapshot": stats_snapshot(prof), **recap}
    path = os.path.join(RECAPS, today + ".json")
    json.dump(record, open(path, "w"), indent=2)
    return path


def push_recaps():
    """Copy the recaps to the server that runs the caddie app, if it's a different
    computer (RECAP_PUSH=user@host:/path/to/data/recaps/, RECAP_PUSH_KEY=~/.ssh/key).
    A failed push is logged, not fatal: the email is the main job."""
    dest = os.environ.get("RECAP_PUSH")
    if not dest:
        return
    key = os.path.expanduser(os.environ.get("RECAP_PUSH_KEY", "~/.ssh/id_ed25519"))
    ssh = f"ssh -i {key} -o BatchMode=yes -o ConnectTimeout=15"
    rc = os.system(f"rsync -a -e '{ssh}' '{RECAPS}/' '{dest}'")
    print("recaps pushed" if rc == 0 else f"recap push FAILED (rc={rc})")


def write_recap(rounds, prof, days=7):
    client = anthropic.Anthropic()
    period = "this week" if days <= 7 else f"the last {days} days (a catch-up covering several weeks)"
    packet = {
        "period": period,
        "rounds_this_period": rounds,
        "handicap_index": prof.get("overall", {}).get("handicap"),
        "recent_form_strokes_gained": prof.get("strokes_gained"),
        "category_strengths": prof.get("strengths"),
        "category_leaks": prof.get("biggest_leaks"),
        "club_carries_and_misses": [{k: c.get(k) for k in ("label", "carry_yd", "miss")} for c in prof.get("clubs", [])],
        "previous_coaching": previous_recaps(),
    }
    # Server-side fallback: if Opus declines, the API reruns the request on another model.
    resp = client.messages.create(
        model="claude-opus-5-5", max_tokens=16000,
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": RECAP_SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": "My golf data:\n" + json.dumps(packet, indent=1)}],
        extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"},
        extra_body={"fallbacks": "default"},
    )
    if resp.stop_reason == "refusal":
        raise SystemExit("recap writer refused")
    return json.loads(next(b.text for b in resp.content if b.type == "text"))


def send_email(subject, body):
    frm = os.environ.get("EMAIL_FROM")
    pw = os.environ.get("EMAIL_APP_PASSWORD")
    to = os.environ.get("EMAIL_TO") or frm
    if not frm or not pw:
        print("email not configured (EMAIL_FROM / EMAIL_APP_PASSWORD)")
        return False
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, to, subject
    m.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(frm, pw)
        s.send_message(m)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-email", action="store_true", help="save the recap (and push it) without emailing")
    args = ap.parse_args()

    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M} Refreshing Arccos data...")
    pull.main()
    profile.main()
    rounds = rounds_last_week(args.days)
    if not rounds:
        print(f"No rounds in the last {args.days} days — no email sent.")
        return
    prof = json.load(open(os.path.join(DATA, "profile.json")))
    recap = write_recap(rounds, prof, args.days)
    body = recap["email"].strip()
    what = "week" if args.days <= 7 else "catch-up"
    subject = f"⛳ Your golf {what} — {len(rounds)} round" + ("s" if len(rounds) != 1 else "")
    if args.dry_run:
        print(subject + "\n\n" + body + "\n\n" + json.dumps({k: v for k, v in recap.items() if k != "email"}, indent=1))
        return
    print("saved " + save_recap(recap, rounds, prof, subject))
    push_recaps()
    if args.no_email:
        print("--no-email: not emailed")
        return
    if not send_email(subject, body):
        sys.exit("email FAILED")
    print("email sent")


if __name__ == "__main__":
    main()
