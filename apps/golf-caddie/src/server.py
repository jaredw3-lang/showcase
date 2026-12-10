"""Caddie web server: serves the mobile voice UI and proxies chat to Claude.

  python src/server.py            # http://localhost:5001

Multi-user: login is a signed session cookie (a real login page), and the
*username* picks the user (see users.json / src/users.py). Each user has their
own tips and their own caddie; nobody's fixes mix. Everyone can browse everyone's
tips (read-only), but can only edit their own. Needs ANTHROPIC_API_KEY in .env.
"""
import datetime
import hmac
import os

from dotenv import load_dotenv
from flask import (Flask, request, jsonify, send_from_directory, g,
                   session, redirect, url_for, render_template)

import caddie
import live
import users as users_mod

ROOT = os.path.dirname(os.path.dirname(__file__))
WEB = os.path.join(ROOT, "web")
load_dotenv(os.path.join(ROOT, ".env"))


def _secret_key():
    """Signs the session cookie. It MUST be stable across restarts — a random key
    regenerates on every deploy and silently logs everyone out. Prefer
    CADDIE_SECRET_KEY from .env; otherwise persist one to a gitignored file so a
    forgotten env var can't quietly break "stay signed in"."""
    key = os.environ.get("CADDIE_SECRET_KEY")
    if key:
        return key
    path = os.path.join(ROOT, ".session_key")
    if os.path.exists(path):
        return open(path).read().strip()
    key = os.urandom(32).hex()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key)
    return key


app = Flask(__name__, template_folder=WEB)

# Public demo (DEMO_MODE=1): banner, no AI key, chat and login switched off. Inert otherwise.
import demo  # noqa: E402
demo.install(app, blocked=[r"/chat", r"/login", r"/logout", r"/api/live.*"],
             blocked_message="The caddie chat calls Claude with a paid API key, and live game "
             "sharing is shared between visitors, so both are switched off here.",
             home_url=os.environ.get("DEMO_HOME_URL"), setup_url=os.environ.get("DEMO_SETUP_URL"))
app.secret_key = _secret_key()
app.permanent_session_lifetime = datetime.timedelta(days=365)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Only send the cookie over HTTPS where the app is actually served over it
    # (the droplet, behind nginx). Localhost is plain HTTP, so leave it off there.
    SESSION_COOKIE_SECURE=bool(os.environ.get("CADDIE_HTTPS")),
)

# Pages a watcher opens from a shared live-game link, with no login.
OPEN_ENDPOINTS = {"login", "static", "watch_page", "watch_data", "game_rules"}


@app.before_request
def _require_auth():
    """A session cookie, not Basic auth.

    Basic auth worked in a browser tab but iOS forgets those credentials every
    time the app is relaunched from the Home Screen in standalone mode — which
    meant re-typing a password before every round. A signed session cookie lasts
    a year and survives relaunches (and redeploys, see _secret_key).

    If no users are configured at all, run open (dev) as 'alex'."""
    people = users_mod.load_users()
    if not people:
        g.user = "alex"
        return None

    # Still honour Basic auth when it's offered, so anything scripted against the
    # old scheme keeps working.
    auth = request.authorization
    if auth:
        name = (auth.username or "").strip().lower()
        record = people.get(name)
        if record and hmac.compare_digest(auth.password or "", record.get("password", "")):
            g.user = name
            return None

    name = (session.get("user") or "").lower()
    if name in people:
        g.user = name
        return None

    if request.endpoint in OPEN_ENDPOINTS:
        return None
    if request.path.startswith("/api/") or request.path == "/chat":
        return jsonify({"error": "signed out"}), 401
    return redirect(url_for("login", next=request.full_path.rstrip("?")))


@app.route("/login", methods=["GET", "POST"])
def login():
    people = users_mod.load_users()
    if not people or getattr(g, "user", None):
        return redirect(url_for("index"))

    error = None
    if request.method == "POST":
        name = (request.form.get("username") or "").strip().lower()
        record = people.get(name)
        # compare_digest so a wrong guess can't be timed character by character
        if record and hmac.compare_digest(request.form.get("password", ""),
                                          record.get("password", "")):
            session["user"] = name
            session.permanent = True
            nxt = request.args.get("next") or request.form.get("next") or ""
            return redirect(nxt if nxt.startswith("/") else url_for("index"))
        error = "That's not it."
    return render_template("login.html", error=error,
                           next=request.args.get("next", "")), (401 if error else 200)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.route("/tips")
def tips_page():
    return send_from_directory(WEB, "tips.html")


@app.route("/practice")
def practice_page():
    return send_from_directory(WEB, "practice.html")


@app.route("/games")
def games_page():
    return send_from_directory(WEB, "games.html")


@app.route("/wolf")
def wolf_page():
    return send_from_directory(WEB, "wolf.html")


@app.route("/vegas")
def vegas_page():
    return send_from_directory(WEB, "vegas.html")


@app.route("/<any(wolf, vegas):game>-rules.js")
def game_rules(game):
    return send_from_directory(WEB, f"{game}-rules.js")


@app.route("/live.js")
def live_js():
    return send_from_directory(WEB, "live.js")


# ---------- live game sharing (see src/live.py) ----------

@app.route("/api/live", methods=["POST"])
def publish_live():
    """The scorekeeper's phone pushes its game. No id: start sharing (returns
    one). With an id: update that game."""
    data = request.get_json(force=True, silent=True) or {}
    try:
        game_id = live.publish(g.user, data.get("kind"), data.get("game"), data.get("id"))
    except live.LiveError as e:
        return jsonify({"error": str(e)}), e.status
    return jsonify({"id": game_id})


@app.route("/api/live/stop", methods=["POST"])
def stop_live():
    data = request.get_json(force=True, silent=True) or {}
    if not live.stop(g.user, data.get("id") or ""):
        return jsonify({"error": "not your game"}), 403
    return jsonify({"ok": True})


@app.route("/watch/<game_id>")
def watch_page(game_id):
    return send_from_directory(WEB, "watch.html")


@app.route("/api/watch/<game_id>")
def watch_data(game_id):
    rec = live.load(game_id)
    if rec is None:
        return jsonify({"error": "over"}), 404
    # "mine": the scorekeeper opened their own link (signed in), so the page
    # offers a way back to scoring; there's no Back button in the Home Screen app.
    return jsonify({"kind": rec["kind"], "game": rec["game"], "updated": rec["updated"],
                    "mine": getattr(g, "user", None) == rec.get("owner")})


@app.route("/api/practice", methods=["GET"])
def get_practice():
    """The current user's weekly coaching notes, newest first (email body left out)."""
    recaps = caddie.load_recaps(g.user)
    keep = ("date", "subject", "headline", "takeaways", "drills", "on_course_thought", "rounds")
    return jsonify({"recaps": [{k: r.get(k) for k in keep} for r in recaps]})


@app.route("/api/tips", methods=["GET"])
def get_tips():
    """Everyone's tips. Current user first (editable), the rest read-only."""
    people = users_mod.load_users()
    names = list(people.keys()) or [g.user]
    ordered = [g.user] + [n for n in names if n != g.user]
    return jsonify({
        "me": g.user,
        "my_label": users_mod.label(g.user, people),
        "users": [
            {
                "name": n,
                "label": users_mod.label(n, people),
                "editable": n == g.user,
                "mine": users_mod.load_tips(n),
                "learned": users_mod.load_learned(n),
            }
            for n in ordered
        ],
    })


@app.route("/api/tips", methods=["POST"])
def add_tip():
    data = request.get_json(force=True) or {}
    cue = (data.get("cue") or "").strip()
    if not cue:
        return jsonify({"error": "cue is required"}), 400
    # writes ALWAYS go to the logged-in user
    tips = users_mod.append_tip(g.user, data.get("situation"), cue)
    return jsonify({"mine": tips})


@app.route("/api/tips/delete", methods=["POST"])
def delete_tip():
    data = request.get_json(force=True) or {}
    idx = data.get("index")
    tips = users_mod.load_tips(g.user)
    if not isinstance(idx, int) or not (0 <= idx < len(tips)):
        return jsonify({"error": "bad index"}), 400
    tips.pop(idx)
    users_mod.write_tips(g.user, tips)
    return jsonify({"mine": tips})


def _pop_learned(idx):
    """Pull entry `idx` out of the logged-in user's learned list. Returns
    (entry, remaining) or (None, None) if the index is stale."""
    entries = users_mod.load_learned(g.user)
    if not isinstance(idx, int) or not (0 <= idx < len(entries)):
        return None, None
    return entries[idx], [e for i, e in enumerate(entries) if i != idx]


@app.route("/api/learned/delete", methods=["POST"])
def delete_learned():
    """Forget a cue the caddie saved. It's told to err on the side of saving, so
    it will sometimes keep something wrong — this is how that gets undone."""
    entry, rest = _pop_learned((request.get_json(force=True) or {}).get("index"))
    if entry is None:
        return jsonify({"error": "bad index"}), 400
    users_mod.write_learned(g.user, rest)
    return jsonify({"learned": rest})


@app.route("/api/learned/promote", methods=["POST"])
def promote_learned():
    """Graduate a caddie-learned cue into the user's own tips, by hand. Same move
    auto-promotion makes at PROMOTE_AT confirmations, just triggered by them."""
    entry, rest = _pop_learned((request.get_json(force=True) or {}).get("index"))
    if entry is None:
        return jsonify({"error": "bad index"}), 400
    tips = users_mod.append_tip(g.user, entry["situation"], entry["cue"])
    users_mod.write_learned(g.user, rest)
    return jsonify({"mine": tips, "learned": rest})


@app.route("/chat", methods=["POST"])
def chat():
    data = request.get_json(force=True) or {}
    history = data.get("messages", [])
    # Keep only role/content and cap history length to stay snappy.
    history = [{"role": m["role"], "content": m["content"]} for m in history if m.get("content")][-20:]
    if not history:
        return jsonify({"error": "no messages"}), 400
    try:
        text = caddie.reply(history, g.user)
        return jsonify({"reply": text})
    except Exception as e:  # surface a clean message to the phone
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


if __name__ == "__main__":
    # Localhost only by default: on the droplet nginx is the front door, and
    # 0.0.0.0 let internet scanners hit the app directly on its port.
    # Set HOST=0.0.0.0 to reach it from your phone on the same Wi-Fi.
    app.run(host=os.environ.get("HOST", "127.0.0.1"),
            port=int(os.environ.get("PORT", "5001")), debug=False)
