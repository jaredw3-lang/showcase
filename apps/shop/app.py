"""Shop: the bot's shopping research as a photo feed on your phone.

Runs at 127.0.0.1:5013 by default; put it behind HTTPS and a login (or a
private network such as Tailscale) before using it for real.
"""
import os
import subprocess

from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_from_directory

import db

app = Flask(__name__)
import demo  # showcase: banner + fence when DEMO_MODE=1, inert otherwise
demo.install(app, blocked=['/api/hunts', '/api/hunt/\\d+/(send|ask|done)', '/settings'],
             home_url=os.environ.get("DEMO_HOME_URL"), setup_url=os.environ.get("DEMO_SETUP_URL"))
BOT_SCRIPT = os.environ.get("SHOP_BOT_SCRIPT", os.path.expanduser("~/bin/shop-bot"))
CHAT_URL = os.environ.get("SHOP_CHAT_URL", "")


@app.template_filter("money")
def money(v):
    if v is None:
        return ""
    return f"${v:,.0f}" if float(v).is_integer() else f"${v:,.2f}"


SWATCH_WORDS = [  # for a color with no photo of its own
    ("navy", "#1f2a44"), ("black", "#151515"), ("charcoal", "#3a3c40"), ("white", "#f2f2f2"),
    ("silver", "#c0c3c7"), ("grey", "#8b8e93"), ("gray", "#8b8e93"), ("red", "#c0392b"),
    ("blue", "#2f5fb3"), ("indigo", "#34417a"), ("olive", "#6b6b3a"), ("green", "#2f6b3a"),
    ("sage", "#9caf88"), ("rye", "#b49a6a"), ("khaki", "#c3b091"), ("tan", "#c8a97e"),
    ("brown", "#6d4c33"), ("coyote", "#8a6f4d"), ("orange", "#e67e22"), ("yellow", "#f1c40f"),
    ("pink", "#e89bb5"), ("purple", "#6c4f9c"), ("ocean", "#2d6e8e"), ("eclipse", "#2b2d42"),
]


@app.template_filter("swatch")
def swatch(name):
    n = (name or "").lower()
    found = [hexv for word, hexv in SWATCH_WORDS if word in n]
    if len(found) >= 2:
        return f"linear-gradient(135deg, {found[0]} 50%, {found[1]} 50%)"
    return found[0] if found else "#d8d8d8"


@app.template_filter("short_date")
def short_date(iso):
    import datetime
    try:
        d = datetime.date.fromisoformat(iso[:10])
    except (TypeError, ValueError):
        return iso
    return d.strftime("%a %b ") + str(d.day)


def con():
    if "con" not in g:
        g.con = db.connect()
    return g.con


@app.teardown_appcontext
def close(_exc):
    c = g.pop("con", None)
    if c is not None:
        c.close()


@app.get("/")
def index():
    c = con()
    return render_template("index.html", hunts=db.hunts(c), pending=len(db.pending(c)))


def title_from(text):
    t = text.strip().rstrip(".?!")
    t = t[0].upper() + t[1:] if t else "New search"
    return t if len(t) <= 48 else t[:46].rsplit(" ", 1)[0] + "…"


def new_search_for(hunt_id, qid, text):
    base = request.host_url.rstrip("/")
    return (f'Question {qid} from the Shop app: NEW SHOPPING SEARCH. He wants: "{text}". '
            f"Hunt {hunt_id} is already made for it ({base}/h/{hunt_id}); fill it: run "
            f"`~/code/shop/shop profile` first (his sizes, what he owns), research, then one "
            f'`~/code/shop/shop add {hunt_id} "<section>" <product url>` per option (--pick on '
            f"your recommendation, --size, --color/--color-note, --why, --price/--was, "
            f"--deadline; the same section name = alternatives; 2-4 options per section; "
            f"everything starts in For review, never mark anything decided). Give it a short "
            f'title: `~/code/shop/shop hunt-set {hunt_id} --title "..." --note ""`. When done, '
            f"`~/code/shop/shop reply {qid}` with 2-3 lines: what you found and your picks.")


@app.post("/api/hunts")
def new_hunt():
    """Start a shopping search from the app: make the hunt, then hand the
    request to the bot, which fills it with `shop add` while he watches."""
    c = con()
    text = " ".join(str((request.get_json(force=True, silent=True) or {}).get("text") or "").split())
    if not text:
        return jsonify(ok=False, message="Say what you're looking for first."), 400
    hid = db.add_hunt(c, title_from(text), "The bot is searching…")
    qid = db.add_message(c, hid, "me", text)
    try:
        r = subprocess.run([BOT_SCRIPT, "--shop-ask", new_search_for(hid, qid, text)],
                           capture_output=True, text=True, timeout=60)
        ok, why = r.returncode == 0, (r.stdout or r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        ok, why = False, f"Couldn't reach the bot ({e.__class__.__name__})."
    if not ok:
        c.execute("DELETE FROM hunts WHERE id = ?", (hid,))
        c.commit()
        return jsonify(ok=False, message=why or "The bot didn't take it."), 502
    return jsonify(ok=True, url=f"/h/{hid}")


@app.get("/h/<int:hunt_id>")
def hunt(hunt_id):
    c = con()
    if not c.execute("SELECT 1 FROM hunts WHERE id = ?", (hunt_id,)).fetchone():
        abort(404)
    v = db.hunt_view(c, hunt_id)
    tabs = {key: state for key, state, _ in db.TABS}
    tab = request.args.get("tab")
    if tab not in tabs:  # open on what needs him: review, the buy list, then what he bought
        tab = next((k for k, st, _ in db.TABS[:3] if v["counts"][st]), "review")
    state = tabs[tab]
    # Only this list's items; a section with none of them isn't shown.
    v["slots"] = [dict(s, items=[it for it in s["items"] if it["state"] == state])
                  for s in v["slots"]]
    v["slots"] = [s for s in v["slots"] if s["items"]]
    msgs = db.messages(c, hunt_id)
    by_item = {}
    for m in msgs:
        by_item.setdefault(m["item_id"], []).append(m)
    return render_template("hunt.html", hunt=v, tab=tab, tab_state=state, tabs=db.TABS,
                           changed_at=db.changed_at(c, hunt_id), msgs=msgs, by_item=by_item,
                           searching=not any(v["counts"].values()),
                           request_text=next((m["text"] for m in msgs if m["author"] == "me"), ""),
                           waiting=db.unanswered(c, hunt_id),
                           pending=len(db.pending(c, hunt_id)), many=len(db.hunts(c)) > 1)


@app.get("/api/hunt/<int:hunt_id>/changed")
def changed(hunt_id):
    """The open page asks this every few seconds; a new value means the bot
    added or changed something since the page loaded."""
    resp = jsonify(at=db.changed_at(con(), hunt_id))
    resp.cache_control.no_store = True
    return resp


@app.get("/photos/<path:name>")
def photo(name):
    resp = send_from_directory(db.PHOTOS, name)
    resp.cache_control.max_age = 31536000  # a saved photo never changes
    resp.cache_control.public = True
    return resp


ACTIONS = {"keep": "kept", "skip": "skipped", "undo": "suggested"}


@app.post("/api/item/<int:item_id>")
def act(item_id):
    c = con()
    it = db.item(c, item_id)
    if not it:
        abort(404)
    body = request.get_json(force=True, silent=True) or {}
    action = body.get("action")
    if action in ACTIONS:
        if it["state"] == "bought":
            return jsonify(error="Already bought"), 400
        db.update_item(c, item_id, state=ACTIONS[action])
        db.log_event(c, item_id, action)
    elif action == "color":
        row = c.execute("SELECT * FROM colors WHERE id = ? AND item_id = ?",
                        (body.get("color_id"), item_id)).fetchone()
        if not row:
            abort(400)
        db.choose_color(c, item_id, row["id"])
        db.log_event(c, item_id, "color", row["name"])
    elif action in ("more", "buy"):
        db.log_event(c, item_id, action)
        if action == "buy" and it["state"] == "suggested":
            db.update_item(c, item_id, state="kept")
    else:
        abort(400)
    hunt_id = c.execute("SELECT s.hunt_id FROM items i JOIN slots s ON s.id = i.slot_id "
                        "WHERE i.id = ?", (item_id,)).fetchone()[0]
    v = db.hunt_view(c, hunt_id)
    return jsonify(state=db.item(c, item_id)["state"], total=v["total"], was_total=v["was_total"],
                   count=v["count"], counts=v["counts"], pending=len(db.pending(c, hunt_id)))


def message_for(hunt, lines):
    return (f"From the Shop app, hunt {hunt['id']} \"{hunt['title']}\" "
            f"(`~/code/shop/shop show {hunt['id']}`): " + "; ".join(lines))


@app.post("/api/hunt/<int:hunt_id>/send")
def send(hunt_id):
    """Hand the unsent taps to the Telegram bot as one message."""
    c = con()
    h = c.execute("SELECT * FROM hunts WHERE id = ?", (hunt_id,)).fetchone()
    if not h:
        abort(404)
    ev = db.pending(c, hunt_id)
    lines = db.summarize(ev)
    if not lines:
        db.mark_sent(c, [e["id"] for e in ev])
        return jsonify(ok=True, message="Nothing new to send.")
    try:
        r = subprocess.run([BOT_SCRIPT, "--shop", message_for(h, lines)],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return jsonify(ok=False, message=f"Couldn't reach the bot ({e.__class__.__name__})."), 502
    if r.returncode != 0:
        return jsonify(ok=False, message=(r.stdout or r.stderr).strip() or "The bot didn't take it."), 502
    db.mark_sent(c, [e["id"] for e in ev])
    return jsonify(ok=True, message="Sent. The bot will answer in Telegram.", chat=CHAT_URL)


def question_for(hunt, qid, text, it=None, slot=None, taps=()):
    about = (f'about item {it["id"]} "{it["title"]}" ({it["store"]}) in the "{slot}" section'
             if it else "about the whole list")
    msg = (f'Question {qid} from the Shop app, hunt {hunt["id"]} "{hunt["title"]}" '
           f'(`~/code/shop/shop show {hunt["id"]}`), {about}: {text}')
    if taps:
        msg += " [Also his taps since last time: " + "; ".join(taps) + "]"
    return msg


@app.post("/api/hunt/<int:hunt_id>/ask")
def ask(hunt_id):
    """A question typed in the app. Saved, then handed to the bot right away
    (with any taps not sent yet); the bot answers with `shop reply`, and the
    page shows it under the question."""
    c = con()
    h = c.execute("SELECT * FROM hunts WHERE id = ?", (hunt_id,)).fetchone()
    if not h:
        abort(404)
    body = request.get_json(force=True, silent=True) or {}
    text = " ".join(str(body.get("text") or "").split())
    if not text:
        return jsonify(ok=False, message="Type a question first."), 400
    it = slot = None
    if body.get("item_id"):
        it = db.item(c, body["item_id"])
        if not it or db.hunt_of_item(c, it["id"]) != hunt_id:
            abort(400)
        slot = c.execute("SELECT name FROM slots WHERE id = ?", (it["slot_id"],)).fetchone()[0]
    qid = db.add_message(c, hunt_id, "me", text, item_id=it["id"] if it else None)
    ev = db.pending(c, hunt_id)
    taps = db.summarize(ev)
    try:
        r = subprocess.run([BOT_SCRIPT, "--shop-ask", question_for(h, qid, text, it, slot, taps)],
                           capture_output=True, text=True, timeout=60)
        ok = r.returncode == 0
        why = (r.stdout or r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        ok, why = False, f"Couldn't reach the bot ({e.__class__.__name__})."
    if not ok:
        c.execute("DELETE FROM messages WHERE id = ?", (qid,))
        c.commit()
        return jsonify(ok=False, message=why or "The bot didn't take it."), 502
    db.mark_sent(c, [e["id"] for e in ev])
    return jsonify(ok=True, message=dict(db.message(c, qid)), pending=0)


@app.post("/api/hunt/<int:hunt_id>/done")
def mark_done(hunt_id):
    """Mark a search done (it moves to Done on the home page), or reopen it."""
    c = con()
    if not c.execute("SELECT 1 FROM hunts WHERE id = ?", (hunt_id,)).fetchone():
        abort(404)
    done = bool((request.get_json(force=True, silent=True) or {}).get("done", True))
    db.set_done(c, hunt_id, done)
    return jsonify(ok=True, done=done)


@app.get("/api/hunt/<int:hunt_id>/messages")
def get_messages(hunt_id):
    c = con()
    resp = jsonify(messages=db.messages(c, hunt_id, int(request.args.get("after", 0))),
                   waiting=db.unanswered(c, hunt_id))
    resp.cache_control.no_store = True
    return resp


@app.get("/settings")
def settings():
    c = con()
    return render_template("settings.html", profile=db.profile(c), storage=db.storage(c),
                           days=db.CLEANUP_DAYS, would=db.cleanup(c, dry_run=True))


@app.post("/settings")
def save_settings():
    c = con()
    keys = request.form.getlist("key")
    values = request.form.getlist("value")
    old = {p["key"] for p in db.profile(c)}
    new = {}
    for k, v in zip(keys, values):
        if k.strip():
            new[k.strip()] = v.strip()
    for k in old - set(new):
        db.set_profile(c, k, "")
    for k, v in new.items():
        db.set_profile(c, k, v)
    return redirect("/settings")


if __name__ == "__main__":
    from waitress import serve
    serve(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5013)))
