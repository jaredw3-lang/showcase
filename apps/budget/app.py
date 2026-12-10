"""Budget — weekly and monthly spending from Chase downloads.

  python3 app.py            # http://localhost:5012

Download CSVs from chase.com, upload them on /import, and the home screen
shows what you spent this week or month, by category. Re-uploading the same
days is safe: rows already in are skipped.
"""
import datetime
import hmac
import json
import os
import re

from dotenv import load_dotenv
from flask import (Flask, Response, abort, flash, g, redirect, render_template, request,
                   session, stream_with_context, url_for)

import ai
import alerts
import chat
import db
import importer
import monarch_sync

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

app = Flask(__name__)
import demo  # showcase: banner + fence when DEMO_MODE=1, inert otherwise
demo.install(app, blocked=['/sync', '/import'],
             home_url=os.environ.get("DEMO_HOME_URL"), setup_url=os.environ.get("DEMO_SETUP_URL"))
# SECRET_KEY signs the session cookie and MUST stay stable in production — a
# random one regenerates on every restart and silently logs you out each deploy.
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24)
app.permanent_session_lifetime = datetime.timedelta(days=365)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("BUDGET_PASSWORD")),
    MAX_CONTENT_LENGTH=20 * 1024 * 1024,
)

APP_NAME = os.environ.get("APP_NAME", "Budget")
OPEN_ENDPOINTS = {"login", "static", "manifest"}


# ---------------------------------------------------------------- plumbing

@app.before_request
def _require_auth():
    """A year-long session cookie, not Basic auth — iOS forgets Basic
    credentials for home-screen apps. Inert until BUDGET_PASSWORD is set."""
    password = os.environ.get("BUDGET_PASSWORD")
    if not password or request.endpoint in OPEN_ENDPOINTS or session.get("in"):
        return None
    return redirect(url_for("login", next=request.full_path.rstrip("?")))


@app.before_request
def _open_db():
    g.db = db.connect()


@app.teardown_request
def _close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        if exc is None:
            conn.commit()
        conn.close()


@app.context_processor
def _globals():
    def static_url(filename):
        # mtime-stamped so a home-screen PWA can't serve a stale stylesheet
        try:
            stamp = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
        except OSError:
            stamp = 0
        return url_for("static", filename=filename, v=stamp)
    return {"app_name": APP_NAME, "static_url": static_url}


@app.template_filter("money")
def _money(v, cents=True):
    v = v or 0
    sign = "−" if v < 0 else ""
    return f"{sign}${abs(v):,.2f}" if cents else f"{sign}${abs(v):,.0f}"


@app.template_filter("day")
def _day(iso):
    return datetime.date.fromisoformat(iso).strftime("%a %b %-d") if iso else ""


def _view():
    v = request.args.get("view") or session.get("view") or "week"
    v = v if v in ("week", "month") else "week"
    session["view"] = v
    return v


def _anchor():
    try:
        return datetime.date.fromisoformat(request.args.get("d", ""))
    except ValueError:
        return datetime.date.today()


def suggest_pattern(description):
    """The stable part of a description, for a rule: drop store numbers, dates
    and reference IDs. 'HARVEST LANE MARKET #552 OAKDALE' -> 'HARVEST LANE MARKET'."""
    words = []
    for w in description.split():
        if re.search(r"[\d#]", w):
            break
        words.append(w)
    return " ".join(words[:4]) or description


# ---------------------------------------------------------------- auth

@app.route("/login", methods=["GET", "POST"])
def login():
    password = os.environ.get("BUDGET_PASSWORD")
    if not password or session.get("in"):
        return redirect(url_for("home"))
    error = None
    if request.method == "POST":
        if hmac.compare_digest(request.form.get("password", ""), password):
            session["in"] = True
            session.permanent = True
            nxt = request.form.get("next") or ""
            return redirect(nxt if nxt.startswith("/") else url_for("home"))
        error = "Not that one."
    return render_template("login.html", error=error,
                           next=request.args.get("next", "")), (401 if error else 200)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/static/manifest.webmanifest")
def manifest():
    return Response(json.dumps({
        "name": APP_NAME, "short_name": APP_NAME, "start_url": "/", "display": "standalone",
        "background_color": "#ECECE4", "theme_color": "#ECECE4",
        "icons": [{"src": url_for("static", filename="icon-192.png"), "sizes": "192x192", "type": "image/png"},
                  {"src": url_for("static", filename="icon-512.png"), "sizes": "512x512", "type": "image/png"}],
    }), mimetype="application/manifest+json")


# ---------------------------------------------------------------- screens

@app.route("/")
def home():
    view = _view()
    anchor = _anchor()
    start, end, label = db.period(view, anchor)
    hist = db.history(g.db, view, anchor, n=12 if view == "week" else 12)
    current = hist[-1]
    # Average of the earlier periods that had any spending at all, so months
    # before your first import don't drag the average toward zero.
    earlier = [h["spent"] for h in hist[:-1] if h["n"]]
    average = sum(earlier) / len(earlier) if earlier else None
    cats = db.by_category(g.db, start, end)
    top = sorted((t for t in db.transactions(g.db, start, end, kind="spend")),
                 key=lambda t: t["amount"])[:5]
    return render_template(
        "home.html", view=view, label=label, start=start, current=current,
        average=average, hist=hist, peak=max([h["spent"] for h in hist] + [1]),
        cats=cats, top=top, to_check=alerts.open_count(g.db),
        month=db.monthly(g.db, 1, start)[0] if view == "month" else None, cat=None, kind=None, has_data=db.latest_date(g.db) is not None,
        prev=db.step(view, start, -1), next=db.step(view, start, 1),
        is_current=start <= datetime.date.today() < end)


@app.route("/months")
def months():
    rows = db.monthly(g.db, 13)
    done = [m for m in rows[1:] if m["n"]][:12]
    avg = {k: sum(m[k] for m in done) / len(done) for k in ("spent", "without")} if done else None
    return render_template("months.html", rows=rows, avg=avg, done=len(done))


@app.route("/transactions")
def transactions():
    view = _view()
    start, end, label = db.period(view, _anchor())
    cat = request.args.get("cat") or None
    kind = request.args.get("kind") or None
    rows = db.transactions(g.db, start, end, category=cat, kind=kind)
    return render_template(
        "transactions.html", view=view, label=label, start=start, rows=rows, cat=cat,
        kind=kind, prev=db.step(view, start, -1), next=db.step(view, start, 1),
        total=-sum(r["amount"] for r in rows if r["kind"] == "spend"))


@app.route("/tx/<int:tx_id>", methods=["GET", "POST"])
def tx(tx_id):
    t = db.get_transaction(g.db, tx_id)
    if not t:
        abort(404)
    back = request.values.get("back") or url_for("transactions", d=t["date"])
    if request.method == "POST":
        category = request.form.get("category") or None
        kind = request.form.get("kind")
        if kind not in db.KINDS:
            abort(400)
        pattern = (request.form.get("pattern") or "").strip() if request.form.get("remember") else None
        others = db.update_transaction(g.db, tx_id, category, kind, pattern)
        msg = "Saved."
        if pattern:
            msg = f"Saved. Anything containing “{pattern}” will be filed the same way."
            if others:
                msg += f" {others} earlier transaction{'s' if others != 1 else ''} updated too."
        flash(msg)
        return redirect(back if back.startswith("/") else url_for("home"))
    return render_template("tx.html", t=t, categories=db.CATEGORIES, kinds=db.KINDS,
                           pattern=suggest_pattern(t["description"]), back=back)


@app.route("/sync", methods=["POST"])
def sync_now():
    try:
        s = monarch_sync.sync(conn=g.db)
    except monarch_sync.NotLoggedIn:
        flash("Not connected to Monarch yet.")
    except Exception as e:  # noqa: BLE001 — show any failure rather than a 500
        flash(f"Monarch sync failed: {e}")
    else:
        msg = f"Synced with Monarch: {s['added']} new, {s['updated']} changed"
        if s["removed"]:
            msg += f", {s['removed']} removed"
        flash(msg + ".")
        alerts.scan(g.db)  # onto the To check page now; Telegram hears on the next timed sync
    return redirect(url_for("import_view"))


@app.route("/import", methods=["GET", "POST"])
def import_view():
    if request.method == "POST":
        files = [f for f in request.files.getlist("files") if f and f.filename]
        if not files:
            flash("Pick at least one CSV file.")
            return redirect(url_for("import_view"))
        results, newest = [], None
        for f in files:
            try:
                text = f.read().decode("utf-8-sig", errors="replace")
                kind, rows = importer.parse(text, f.filename)
            except importer.ImportError_ as e:
                results.append({"file": f.filename, "error": str(e)})
                continue
            account_id = db.account_for(g.db, kind, importer.last_four(f.filename))
            added, skipped = db.add_transactions(g.db, account_id, rows)
            dates = [r["date"] for r in rows]
            if dates:
                newest = max(newest or dates[0], max(dates))
            results.append({"file": f.filename, "kind": kind, "added": added,
                            "skipped": skipped, "first": min(dates) if dates else None,
                            "last": max(dates) if dates else None})
        return render_template("import_done.html", results=results, newest=newest)
    last = db.get_meta(g.db, "monarch_last_sync")
    return render_template("import.html", accounts=db.accounts(g.db),
                           monarch=monarch_sync.logged_in(),
                           last_sync=datetime.datetime.fromisoformat(last) if last else None,
                           last_error=db.get_meta(g.db, "monarch_last_error"))


@app.route("/check", methods=["GET", "POST"])
def check():
    if request.method == "POST":
        if not alerts.answer(g.db, int(request.form["id"]), request.form.get("status", "")):
            abort(400)
        return redirect(url_for("check"))
    rows = alerts.flags(g.db)
    return render_template("check.html", split=[f for f in rows if f["type"] == "split"],
                           odd=[f for f in rows if f["type"] == "odd"])


# ---------------------------------------------------------------- chat

def _sse(obj):
    return f"data: {json.dumps(obj)}\n\n"


@app.route("/chat")
def chat_view():
    return render_template("chat.html", messages=db.list_messages(g.db), chat_on=ai.available())


@app.route("/chat/ask-stream", methods=["POST"])
def chat_ask():
    question = (request.form.get("q") or "").strip()
    if not question:
        return Response(_sse({"type": "done", "changed": 0}), mimetype="text/event-stream")
    db.add_message(g.db, "user", question)
    g.db.commit()

    def events():
        # Its own connection: the request's g.db is closed before a streamed
        # body finishes generating.
        conn = db.connect()
        answer, changed = None, 0
        try:
            for kind, payload in chat.ask_events(conn, question):
                if kind == "done":
                    answer, changed = payload
                else:
                    yield _sse({"type": kind, "text": payload})
        except ai.AIError as e:
            yield _sse({"type": "error", "text": str(e)})
        if answer:
            db.add_message(conn, "assistant", answer)
        conn.commit()
        conn.close()
        yield _sse({"type": "done", "changed": changed, "noai": answer is None})

    return Response(stream_with_context(events()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/chat/clear", methods=["POST"])
def chat_clear():
    db.clear_messages(g.db)
    return redirect(url_for("chat_view"))


@app.route("/rules", methods=["GET", "POST"])
def rules():
    if request.method == "POST":
        db.delete_rule(g.db, int(request.form["id"]))
        flash("Rule removed. Transactions it already filed keep their category.")
        return redirect(url_for("rules"))
    return render_template("rules.html", rules=db.rules(g.db))


if __name__ == "__main__":
    host, port = os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", 5012))
    if os.environ.get("BUDGET_DEBUG"):
        app.run(host=host, port=port, debug=True, threaded=True)
    else:
        # Not Flask's dev server: on this Mac its startup hangs in a reverse
        # DNS lookup of the machine's own name (socket.getfqdn).
        from waitress import serve
        serve(app, host=host, port=port)
