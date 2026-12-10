"""Workouts — the A/B program as a living document, every set logged, and a
coach that knows both.

  python3 app.py            # http://localhost:5011

Same shape as Recipe Book: the program is the recipe (always the current best
version, every change an amendment you can revert), a session is a cook (a
frozen snapshot plus what actually happened), and the coach is the mid-cook
chat. Set ANTHROPIC_API_KEY in .env for the coach.
"""
import datetime
import hmac
import json
import os

from dotenv import load_dotenv
from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, session, stream_with_context, url_for)

import ai
import coach
import db
import importer
import md
import muscles
import seed

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

app = Flask(__name__)
import demo  # showcase: banner + fence when DEMO_MODE=1, inert otherwise
demo.install(app, blocked=['/import.*'],
             home_url=os.environ.get("DEMO_HOME_URL"), setup_url=os.environ.get("DEMO_SETUP_URL"))
# SECRET_KEY signs the session cookie and MUST stay stable in production — a
# random one regenerates on every restart and silently logs you out each deploy.
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24)
app.permanent_session_lifetime = datetime.timedelta(days=365)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("WORKOUTS_PASSWORD")),
)

APP_NAME = os.environ.get("APP_NAME", "Workouts")
OPEN_ENDPOINTS = {"login", "static", "manifest"}


# ---------------------------------------------------------------- plumbing

@app.before_request
def _require_auth():
    """A year-long session cookie, not Basic auth — iOS forgets Basic
    credentials for home-screen apps. Inert until WORKOUTS_PASSWORD is set."""
    password = os.environ.get("WORKOUTS_PASSWORD")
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
    pending = db.pending_counts(g.db) if "db" in g else {"total": 0}
    return {"app_name": APP_NAME, "static_url": static_url, "pending": pending,
            "coach_on": ai.available()}


@app.template_filter("md")
def _md(text):
    return md.render(text)


@app.template_filter("day")
def _day(iso):
    if not iso:
        return ""
    d = datetime.datetime.fromisoformat(iso)
    return d.strftime("%a %b %-d")


@app.template_filter("muscles")
def _muscles(name):
    return muscles.for_exercise(name)


@app.template_filter("setfmt")
def _setfmt(s):
    return coach.fmt_set(s)


def _wants_json():
    return request.headers.get("X-Requested-With") == "fetch"


def _num(v, cast=float):
    try:
        v = (v or "").strip() if isinstance(v, str) else v
        return cast(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _sse(payload):
    return f"data: {json.dumps(payload)}\n\n"


# ---------------------------------------------------------------- auth

@app.route("/login", methods=["GET", "POST"])
def login():
    password = os.environ.get("WORKOUTS_PASSWORD")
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


# ---------------------------------------------------------------- home & program

@app.route("/")
def home():
    conn = g.db
    return render_template(
        "home.html",
        open_session=db.open_session(conn),
        up_next=db.next_rotation_workout(conn),
        workouts=db.list_workouts(conn),
        recent=db.list_sessions(conn, limit=6, finished_only=True),
    )


@app.route("/program/<code>")
def program(code):
    conn = g.db
    db.sync_program(conn)
    w = db.get_workout(conn, code=code)
    if not w:
        abort(404)
    return render_template("program.html", w=db.workout_tree(conn, w["id"]),
                           workouts=db.list_workouts(conn))


@app.route("/program/<code>/start", methods=["POST"])
def start(code):
    conn = g.db
    db.sync_program(conn)
    w = db.get_workout(conn, code=code)
    if not w:
        abort(404)
    existing = db.open_session(conn)
    if existing and existing["workout_id"] == w["id"]:
        return redirect(url_for("session_view", session_id=existing["id"]))
    return redirect(url_for("session_view", session_id=db.start_session(conn, w["id"])))


@app.route("/exercise/<int:exercise_id>/edit", methods=["POST"])
def exercise_edit(exercise_id):
    """A manual edit is still a change row — so it shows in the history and can
    be reverted like anything the coach proposed."""
    conn = g.db
    ex = db.get_exercise(conn, exercise_id)
    if not ex:
        abort(404)
    payload = {"op": "edit", "exercise_id": exercise_id}
    for k in ("name", "dose", "note", "track"):
        v = (request.form.get(k) or "").strip()
        if k in request.form and v != (ex[k] or ""):
            payload[k] = v
    if len(payload) > 2:
        why = (request.form.get("why") or "").strip() or "Edited by hand"
        cid = db.add_change(conn, why, payload, status="confirmed", source="manual")
        db.apply_change(conn, cid)
        flash("Program updated.")
    code = conn.execute("SELECT w.code FROM workouts w JOIN blocks b ON b.workout_id = w.id "
                        "WHERE b.id = ?", (ex["block_id"],)).fetchone()["code"]
    return redirect(url_for("program", code=code) + f"#ex-{exercise_id}")


# ---------------------------------------------------------------- sessions

def _session_rows(conn, s):
    """Each tracked exercise with this session's sets, last time's sets, and a
    progression hint."""
    logged = {}
    for st in db.session_sets(conn, s["id"]):
        logged.setdefault(st["exercise_name"].lower(), []).append(st)
    blocks = []
    for b in s["snapshot"]["blocks"]:
        rows = []
        for e in b["exercises"]:
            row = dict(e)
            if e["track"] != "none":
                row["done"] = logged.get(e["name"].lower(), [])
                row["last"] = db.last_sets(conn, e["name"], before_session_id=s["id"])
                row["hint"] = _hint(e, row["last"])
                prev = row["done"][-1] if row["done"] else (row["last"][0] if row["last"] else None)
                row["prefill_weight"] = (prev or {}).get("weight")
                plan = e.get("plan")
                row["prefill_reps"] = (prev or {}).get("reps") or (plan[1] if plan else None)
            rows.append(row)
        blocks.append({**b, "exercises": rows,
                       "tracked": any(r["track"] != "none" for r in rows)})
    return blocks


def _hint(e, last):
    plan = e.get("plan")
    if not plan or not last or e["track"] != "load":
        return None
    sets, lo, hi = plan
    reps = [s["reps"] or 0 for s in last]
    if len(reps) >= sets and min(reps) >= hi:
        return "Hit the top of the range every set last time — go heavier, or slow the tempo."
    return None


@app.route("/session/<int:session_id>")
def session_view(session_id):
    conn = g.db
    s = db.get_session(conn, session_id)
    if not s:
        abort(404)
    return render_template("session.html", s=s, blocks=_session_rows(conn, s),
                           messages=db.list_messages(conn, session_id))


@app.route("/session/<int:session_id>/set", methods=["POST"])
def log_set(session_id):
    conn = g.db
    s = db.get_session(conn, session_id)
    if not s:
        abort(404)
    f = request.form
    name = (f.get("exercise_name") or "").strip()
    if not name:
        abort(400)
    sid = db.log_set(conn, session_id, name,
                     weight=_num(f.get("weight")), reps=_num(f.get("reps"), int),
                     seconds=_num(f.get("seconds"), int),
                     exercise_id=_num(f.get("exercise_id"), int))
    st = db.get_set(conn, sid)
    if _wants_json():
        return jsonify({"id": sid, "label": coach.fmt_set(st), "set_no": st["set_no"]})
    return redirect(url_for("session_view", session_id=session_id) + f"#ex-{f.get('exercise_id')}")


@app.route("/set/<int:set_id>/delete", methods=["POST"])
def delete_set(set_id):
    conn = g.db
    st = db.get_set(conn, set_id)
    if not st:
        abort(404)
    db.delete_set(conn, set_id)
    if _wants_json():
        return jsonify({"ok": True})
    return redirect(url_for("session_view", session_id=st["session_id"]))


@app.route("/session/<int:session_id>/finish", methods=["GET", "POST"])
def finish(session_id):
    conn = g.db
    s = db.get_session(conn, session_id)
    if not s:
        abort(404)
    if request.method == "POST":
        db.finish_session(conn, session_id, feel=_num(request.form.get("feel"), int),
                          notes=(request.form.get("notes") or "").strip())
        flash(f"{s['workout_name']} logged.")
        return redirect(url_for("home"))
    sets = db.session_sets(conn, session_id)
    by = {}
    for st in sets:
        by.setdefault(st["exercise_name"], []).append(st)
    changes = db.list_changes(conn, status="suggested")
    for c in changes:
        c["what"] = db.describe_change(conn, c)
    return render_template("finish.html", s=s, by=by, changes=changes,
                           learnings=db.list_learnings(conn, status="suggested"))


@app.route("/session/<int:session_id>/delete", methods=["POST"])
def delete_session(session_id):
    db.delete_session(g.db, session_id)
    flash("Session deleted.")
    return redirect(url_for("home"))


@app.route("/history")
def history():
    conn = g.db
    sessions = db.list_sessions(conn, limit=200)
    for s in sessions:
        by = {}
        for st in db.session_sets(conn, s["id"]):
            by.setdefault(st["exercise_name"], []).append(coach.fmt_set(st))
        s["summary"] = by
    return render_template("history.html", sessions=sessions,
                           names=db.logged_exercise_names(conn))


@app.route("/lift")
def lift():
    name = request.args.get("name", "")
    rows = db.exercise_history(g.db, name, limit=50)
    best = None
    for r in rows:
        for st in r["sets"]:
            if st["weight"] and (best is None or (st["weight"], st["reps"] or 0) > (best["weight"], best["reps"] or 0)):
                best = st
    return render_template("lift.html", name=name, rows=rows, best=best)


# ---------------------------------------------------------------- coach

def _ask_stream(session_id):
    conn = g.db
    question = (request.form.get("q") or "").strip()
    if not question:
        return Response(_sse({"type": "done", "saved": 0}), mimetype="text/event-stream")
    db.add_message(conn, session_id, "user", question)
    conn.commit()

    def events():
        # Its own connection: the request's g.db is torn down before a streamed
        # body finishes generating, and writing through it fails with "closed".
        conn = db.connect()
        answer, saved = None, 0
        try:
            for kind, payload in coach.ask_events(conn, session_id, question):
                if kind == "text":
                    yield _sse({"type": "text", "text": payload})
                elif kind == "status":
                    yield _sse({"type": "status", "text": payload})
                else:
                    answer, saved = payload
        except ai.AIError as e:
            yield _sse({"type": "error", "text": str(e)})
        if answer:
            db.add_message(conn, session_id, "assistant", answer)
        conn.commit()
        conn.close()
        yield _sse({"type": "done", "saved": saved, "noai": answer is None})

    return Response(stream_with_context(events()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/session/<int:session_id>/ask-stream", methods=["POST"])
def session_ask(session_id):
    if not db.get_session(g.db, session_id):
        abort(404)
    return _ask_stream(session_id)


@app.route("/coach")
def coach_view():
    return render_template("coach.html", messages=db.list_messages(g.db, None))


@app.route("/coach/ask-stream", methods=["POST"])
def coach_ask():
    return _ask_stream(None)


@app.route("/coach/clear", methods=["POST"])
def coach_clear():
    db.clear_coach_thread(g.db)
    return redirect(url_for("coach_view"))


# ---------------------------------------------------------------- review

@app.route("/changes")
def changes():
    conn = g.db
    db.sync_program(conn)
    items = db.list_changes(conn)
    for c in items:
        c["what"] = db.describe_change(conn, c)
    return render_template("changes.html",
                           suggested=[c for c in items if c["status"] == "suggested"],
                           done=[c for c in items if c["status"] in ("confirmed", "reverted")],
                           learnings=db.list_learnings(conn, status="suggested"))


@app.route("/change/<int:change_id>/<action>", methods=["POST"])
def change_action(change_id, action):
    conn = g.db
    if action == "keep":
        conn.execute("UPDATE changes SET status = 'confirmed' WHERE id = ?", (change_id,))
        if not db.apply_change(conn, change_id):
            flash("Couldn't apply that one — the exercise may have been removed.")
    elif action == "dismiss":
        conn.execute("UPDATE changes SET status = 'dismissed' WHERE id = ?", (change_id,))
    elif action == "revert":
        db.revert_change(conn, change_id)
    else:
        abort(404)
    return redirect(request.form.get("next") or url_for("changes"))


@app.route("/learning/<int:learning_id>/<action>", methods=["POST"])
def learning_action(learning_id, action):
    conn = g.db
    if action in ("keep", "dismiss"):
        db.set_learning_status(conn, learning_id, "confirmed" if action == "keep" else "dismissed")
    elif action == "edit":
        f = request.form
        db.update_learning(conn, learning_id, f.get("title", "").strip(),
                           f.get("body", "").strip(), f.get("tie", "").strip())
    else:
        abort(404)
    return redirect(request.form.get("next") or url_for("notes"))


@app.route("/learnings/add", methods=["POST"])
def learning_add():
    f = request.form
    if f.get("title", "").strip():
        db.add_learning(g.db, f["title"], f.get("body", ""), f.get("tie", ""))
    return redirect(url_for("notes") + "#learnings")


# ---------------------------------------------------------------- notes

@app.route("/notes")
def notes():
    return render_template("notes.html", pages=db.list_pages(g.db),
                           learnings=db.list_learnings(g.db))


@app.route("/notes/<slug>", methods=["GET", "POST"])
def page(slug):
    conn = g.db
    p = db.get_page(conn, slug)
    if not p:
        abort(404)
    if request.method == "POST":
        db.save_page(conn, slug, request.form.get("title") or p["title"], request.form.get("body", ""))
        flash("Saved.")
        return redirect(url_for("page", slug=slug))
    return render_template("page.html", p=p, editing=request.args.get("edit") == "1")


# ---------------------------------------------------------------- import

@app.route("/import", methods=["GET", "POST"])
def import_doc():
    """Paste or upload a doc (a Claude artifact, a Project .md). A model sorts it
    into pages / workouts / learnings; nothing is saved until the review screen."""
    conn = g.db
    if request.method == "POST":
        up = request.files.get("file")
        name, raw = "", (request.form.get("text") or "")
        if up and up.filename:
            name = up.filename
            raw = up.read().decode("utf-8", errors="replace")
        if not raw.strip():
            flash("Nothing to import — paste some text or choose a file.")
            return redirect(url_for("import_doc"))
        try:
            result = importer.extract(conn, raw, name)
        except ai.AIError as e:
            flash(f"Couldn't read that: {e}")
            return redirect(url_for("import_doc"))
        iid = conn.execute("INSERT INTO imports (created_at, source, result) VALUES (?, ?, ?)",
                           (db.now(), name, json.dumps(result))).lastrowid
        return redirect(url_for("import_review", import_id=iid))
    return render_template("import.html")


@app.route("/import/<int:import_id>", methods=["GET", "POST"])
def import_review(import_id):
    conn = g.db
    row = conn.execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone()
    if not row:
        abort(404)
    result = json.loads(row["result"])
    if request.method == "POST":
        if row["saved_at"]:
            flash("Already imported.")
            return redirect(url_for("notes"))
        made = importer.save(conn, result, pick=set(request.form.getlist("pick")), source=row["source"])
        conn.execute("UPDATE imports SET saved_at = ? WHERE id = ?", (db.now(), import_id))
        flash("Imported: " + ("; ".join(made) if made else "nothing selected"))
        return redirect(url_for("notes"))
    return render_template("import_review.html", r=result, row=row)


# ---------------------------------------------------------------- boot

def _boot():
    conn = db.connect()
    seed.seed(conn) or seed.add_later(conn)
    conn.close()


_boot()

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5011)),
            debug=not os.environ.get("WORKOUTS_PASSWORD"), threaded=True)
