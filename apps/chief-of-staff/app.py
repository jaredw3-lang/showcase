"""Chief of Staff — the admin half of running your life, in one page.

  python3 app.py            # http://localhost:5010

Today's calendar, what's due, what you're avoiding, and the things a machine
noticed in your email but has NOT put on your list without asking.

Set NTFY_TOPIC for push, ICLOUD_APP_PASSWORD for calendar, GMAIL_APP_PASSWORD +
ANTHROPIC_API_KEY for the email scan. Everything degrades to a plain to-do list
if none of those are set.
"""
import datetime
import hmac
import os
import secrets
import subprocess

from dotenv import load_dotenv
from flask import (Flask, flash, g, jsonify, redirect, render_template, request,
                   session, url_for)

import assistant
import calview
import capture
import db
import projects
import recur
import social
import travel
import work

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

app = Flask(__name__)

# Public demo (DEMO_MODE=1): banner, no AI key, and the parts that reach real
# accounts or start programs on the server switched off. Inert otherwise.
import demo  # noqa: E402
demo.install(app, blocked=[
    r"/login", r"/assistant/ask", r"/inbox/scan", r"/travel/scan", r"/social/scan",
    r"/sync/calendar", r"/projects/\d+/(work|stop)", r"/api/.*",
], blocked_message="It reads a real mailbox or calendar, or starts a Claude session on the "
   "computer it runs on, so it's switched off here.",
   home_url=os.environ.get("DEMO_HOME_URL"), setup_url=os.environ.get("DEMO_SETUP_URL"))
if demo.ENABLED:
    import demo_calendar  # noqa: E402
    demo_calendar.install()
# Must be set and stable in production — a random key regenerates on every
# restart and silently logs you out on each redeploy.
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24)
app.permanent_session_lifetime = datetime.timedelta(days=365)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("LIFE_PASSWORD")),
)

OPEN_ENDPOINTS = {"login", "static", "manifest", "api_task_done",
                  "api_booking_claim", "api_booking_result", "api_capture",
                  "api_voice", "api_voice_sam"}


@app.before_request
def _require_auth():
    """A session cookie, not Basic auth — iOS drops Basic credentials for
    home-screen apps in standalone mode. Inert until LIFE_PASSWORD is set."""
    password = os.environ.get("LIFE_PASSWORD")
    if not password or request.endpoint in OPEN_ENDPOINTS or session.get("in"):
        return None
    return redirect(url_for("login", next=request.full_path.rstrip("?")))


# Sam's version (2026-10-19): Travel, Social and the shared calendar only,
# with a Tell Claude box answered in the app (assistant.py), as Alex's is,
# never by his Telegram bot. She signs in with PARTNER_PASSWORD (session user
# "sam"); Alex can look at her view with /view-as/sam.
PARTNER_ENDPOINTS = {"travel_page", "trip_detail", "trip_add", "trip_save", "trip_need",
                    "trip_item_add", "trip_item_save", "trip_item_status",
                    "social_page", "social_add", "social_who", "social_counts",
                    "social_status", "social_save", "social_push", "social_delete",
                    "calendar_page", "calendar_add", "calendar_save", "assistant_ask",
                    "phone_setup", "logout", "login", "static", "manifest"}


def viewer():
    """Whose view this is: Sam when she signed in, or when Alex is
    previewing hers; otherwise Alex."""
    if session.get("user") == "sam":
        return "sam"
    return session.get("preview") or "alex"


@app.before_request
def _sam_only_her_tabs():
    if session.get("user") == "sam" and request.endpoint not in PARTNER_ENDPOINTS:
        return redirect(url_for("calendar_page"))
    return None


@app.before_request
def _open_db():
    g.db = db.connect()


@app.teardown_request
def _close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@app.route("/login", methods=["GET", "POST"])
def login():
    password = os.environ.get("LIFE_PASSWORD")
    if not password or session.get("in"):
        return redirect(url_for("today"))
    error = None
    if request.method == "POST":
        given = request.form.get("password", "")
        if hmac.compare_digest(given, password):
            session.permanent = True
            session["in"] = True
            session.pop("user", None)
            return redirect(request.args.get("next") or url_for("today"))
        sam = os.environ.get("PARTNER_PASSWORD")
        if sam and hmac.compare_digest(given, sam):
            session.permanent = True
            session["in"] = True
            session["user"] = "sam"
            return redirect(url_for("calendar_page"))
        error = "Nope."
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/view-as/<who>")
def view_as(who):
    """Alex looking at Sam's version (/view-as/sam), and back."""
    if session.get("user") != "sam":
        if who == "sam":
            session["preview"] = "sam"
        else:
            session.pop("preview", None)
    return redirect(url_for("calendar_page"))


@app.route("/assistant/ask", methods=["POST"])
def assistant_ask():
    """The Tell Claude box (both views). JSON in, JSON out; the page shows the reply."""
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"reply": "Type what you'd like changed.", "changed": False})
    try:
        # Sam's own bot (~/code/sam-bot, bin/shared) signs in as her and
        # asks here too; Alex's Telegram line then says "via her bot".
        via = "via her bot" if data.get("via") == "her bot" else "in the app"
        out = assistant.ask(g.db, viewer(), text[:2000], context=(data.get("context") or "")[:500],
                            chat_id=data.get("chat_id"), via=via)
    except Exception as exc:                    # noqa: BLE001 - shown in the box
        return jsonify({"reply": f"Sorry, that didn't work ({exc}). Nothing was changed.",
                        "changed": False, "error": True})
    return jsonify(out)


# ------------------------------------------------------------------ helpers

def _today():
    return datetime.date.today()


@app.context_processor
def _globals():
    """Counts for the nav badges, on every page."""
    return {
        "viewer": viewer(),
        "A": assistant,
        "previewing": session.get("user") != "sam" and bool(session.get("preview")),
        "counts": db.counts(g.db),
        "today_iso": db.today(),
        "AREAS": db.AREAS,
    }


@app.template_filter("nice_date")
def nice_date(iso):
    if not iso:
        return ""
    try:
        date = datetime.date.fromisoformat(iso[:10])
    except ValueError:
        return iso
    days = (date - _today()).days
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days == -1:
        return "yesterday"
    if 0 < days < 7:
        return date.strftime("%A")
    if -7 < days < 0:
        return f"{-days} days ago"
    return date.strftime("%-d %b")


@app.template_filter("nice_time")
def nice_time(stamp):
    if not stamp or "T" not in stamp:
        return ""
    hhmm = stamp[11:16]
    hour, _, minute = hhmm.partition(":")
    hour = int(hour)
    return f"{hour % 12 or 12}:{minute}{'am' if hour < 12 else 'pm'}"


@app.template_filter("lateness")
def lateness(iso):
    if not iso:
        return 0
    return (_today() - datetime.date.fromisoformat(iso[:10])).days


# ------------------------------------------------------------------- views

@app.route("/")
def today():
    """The one screen. Everything due, everything happening, everything slipping.

    recur.spawn_due runs on every view rather than only from cron — the same
    convergence idea recipe-book uses: opening the app can never show you a
    stale list because a scheduled job didn't run."""
    recur.spawn_due(g.db)

    now = _today()
    iso = now.isoformat()
    week = (now + datetime.timedelta(days=7)).isoformat()

    tomorrow = (now + datetime.timedelta(days=1)).isoformat()

    return render_template(
        "today.html",
        # A hard deadline that has passed, then today. Each task appears in
        # exactly one of these; see the queries in db.py.
        overdue=db.overdue_tasks(g.db),
        due_today=db.planned_for(g.db),
        soon=db.planned_between(g.db, tomorrow, week),
        someday=db.unscheduled(g.db),
        events_today=db.events_between(g.db, iso, iso),
        events_soon=db.events_between(g.db, tomorrow, week),
        stale=db.stale_tasks(g.db),
        done_today=db.completed_since(g.db, iso),
        snoozed=db.snoozed_tasks(g.db),
        calendar_synced=db.get_kv(g.db, "calendar_synced_at"),
        heading=now.strftime("%A %-d %B"),
    )


@app.route("/capture", methods=["GET", "POST"])
def brain_dump():
    """One box you talk into. Say everything; it comes back as separate tasks.

    There is no speech service behind this and there does not need to be: the
    box is a plain textarea, and the microphone on the iOS keyboard does the
    transcription on the phone, for free, without a key or a provider. What the
    model does here is only CUT the text into separate errands — the dates,
    areas and sizes in each one are read by the same parser as everything else.

    Results are shown, not held for approval. He said it, so it is his; the
    review step in the Inbox exists because a machine guessed, not because
    input is dangerous. What this screen owes him is a clear account of what it
    made, which is what `made` carries back.
    """
    if request.method == "GET":
        return render_template("capture.html", made=None, token=capture_token(),
                               voice_token=voice_token())

    text = (request.form.get("text") or "").strip()
    if not text:
        return render_template("capture.html", made=None, token=capture_token(),
                               voice_token=voice_token())

    results = capture.commit_many(g.db, text, source="dump", today=_today())
    db.write_log(g.db, "dump", f"{len(results)} from {len(text)} chars")
    return render_template(
        "capture.html",
        token=capture_token(),
        voice_token=voice_token(),
        made=[{"id": task_id, "cap": cap, "note": note}
              for task_id, cap, note in results])


@app.route("/tasks")
def tasks():
    status = request.args.get("status", "open")
    area = request.args.get("area") or None
    # The one page that shows projects whole: everywhere else a parent with
    # open steps is represented by the step, so a project cannot nag twice.
    rows = db.list_tasks(g.db, status=status, area=area, include_snoozed=True,
                         include_parents=True)
    return render_template(
        "tasks.html", groups=_nest(rows), progress=db.child_progress(g.db),
        status=status, area=area,
    )


def _nest(rows):
    """[(task, [its steps])] — steps are pulled up under their parent rather
    than sorted in by date, so a project reads as one block."""
    steps = {}
    for row in rows:
        if row["parent_id"]:
            steps.setdefault(row["parent_id"], []).append(row)
    shown = {r["id"] for r in rows}
    return [(row, steps.get(row["id"], []))
            for row in rows
            if not (row["parent_id"] and row["parent_id"] in shown)]


@app.route("/task/<int:task_id>")
def task_detail(task_id):
    task = db.get_task(g.db, task_id)
    if not task:
        return redirect(url_for("today"))
    template = db.get_template(g.db, task["template_id"]) if task["template_id"] else None
    steps = db.children(g.db, task_id)
    return render_template(
        "task.html", task=task, template=template, steps=steps,
        parent=db.get_task(g.db, task["parent_id"]) if task["parent_id"] else None,
        done_steps=sum(1 for row in steps if row["status"] != "open"),
        rule=recur.describe(template) if template else None)


@app.route("/task/add", methods=["POST"])
def task_add():
    """One line in, one task out, and it always says what it understood.

    The parsing lives in capture.py and is shared with the Shortcut endpoint
    and the Telegram agent, so the three cannot read "friday" differently. The
    flash is not decoration: adding is the only moment a misread date is cheap
    to fix, and the box this replaced dropped anything it did not recognise
    without a word.
    """
    text = request.form.get("title", "").strip()
    if not text:
        return redirect(request.referrer or url_for("today"))

    # A quick-date button beats anything the text says: tapping "Tomorrow" is
    # an explicit instruction, not a hint. It sets a soft date -- "Tomorrow"
    # was never a claim about when a bill is due.
    button = capture.parse_date(request.form.get("day"), today=_today())

    task_id, cap, note = capture.commit(
        g.db, text, source="manual", today=_today(),
        # A tapped button already settles the date, so there is nothing for the
        # model to resolve and no reason to spend a call finding that out.
        use_model=not button,
        parent_id=request.form.get("step_for", type=int))
    if cap.duplicate_of:
        # Nothing was written, so nothing parsed out of the text applies. Saying
        # "no date found" about a task that was not created is just confusing.
        flash(note)
        return redirect(request.referrer or url_for("today"))

    if button and button != cap.due_date:
        db.update_task(g.db, task_id, due_date=button, hard=False)
        note = f"Added “{cap.title}” — {capture.pretty_date(button)}, as you tapped."
    flash(note)
    for guess in cap.guessed:
        flash(f"Guessed: {guess}")
    if cap.unresolved and not cap.due_date and not button:
        flash("Couldn't read a day out of "
              + ", ".join(f"“{w}”" for w in cap.unresolved)
              + " — it's on the list with no date.")

    target = request.referrer or url_for("today")
    if cap.project_hint and not request.form.get("step_for"):
        flash(f"{cap.project_hint}. What's the first actual step?")
        target = f"{url_for('task_detail', task_id=task_id)}#steps"
    return redirect(target)


@app.route("/task/<int:task_id>/<action>", methods=["POST"])
def task_action(task_id, action):
    task = db.get_task(g.db, task_id)
    if not task:
        return redirect(url_for("today"))

    if action == "done":
        db.complete_task(g.db, task_id)
    elif action == "reopen":
        db.reopen_task(g.db, task_id)
    elif action == "drop":
        db.drop_task(g.db, task_id)
    elif action == "delete":
        steps = db.delete_task(g.db, task_id)
        flash(f"Deleted “{task['title']}”"
              + (f" and its {steps} step(s)" if steps else ""))
        return redirect(url_for("tasks"))
    elif action == "defer":
        new = capture.parse_date(request.form.get("to", "tomorrow"), today=_today())
        if new:
            db.defer_task(g.db, task_id, new)
            if task["defer_count"] + 1 >= 3:
                flash(f"That's {task['defer_count'] + 1} times you've moved "
                      f"“{task['title']}”. "
                      "Worth deciding whether you're actually going to do it.")
    elif action == "snooze":
        until = capture.parse_date(request.form.get("to", "week"), today=_today())
        if until:
            db.snooze_task(g.db, task_id, until)
    elif action == "edit":
        db.update_task(
            g.db, task_id,
            title=request.form.get("title", task["title"]).strip() or task["title"],
            notes=request.form.get("notes"),
            area=request.form.get("area"),
            due_date=capture.parse_date(request.form.get("due_date"), today=_today()),
            hard=bool(request.form.get("hard")),
            due_time=request.form.get("due_time"),
            est_minutes=request.form.get("est_minutes", type=int),
            priority=1 if request.form.get("priority") else 0,
        )
        return redirect(url_for("task_detail", task_id=task_id))

    return redirect(request.referrer or url_for("today"))


# ------------------------------------------------------------------- inbox

@app.route("/inbox")
def inbox():
    return render_template(
        "inbox.html",
        # Two questions email can raise, kept apart on the page because they are
        # answered with different buttons: "should this go on?" and "can this
        # come off?".
        pending=db.list_suggestions(g.db, "pending", kind="task"),
        finished=db.list_suggestions(g.db, "pending", kind="done"),
        recent=db.list_suggestions(g.db, "accepted")[:10],
        dismissed=db.list_suggestions(g.db, "dismissed")[:10],
        email_on=bool(os.environ.get("GMAIL_APP_PASSWORD")
                      and os.environ.get("ANTHROPIC_API_KEY")),
    )


@app.route("/inbox/<int:sugg_id>/<action>", methods=["POST"])
def inbox_action(sugg_id, action):
    sugg = db.get_suggestion(g.db, sugg_id)
    if action == "accept":
        task_id = db.accept_suggestion(
            g.db, sugg_id,
            title=request.form.get("title") or None,
            due_date=capture.parse_date(request.form.get("due_date"), today=_today()),
            hard=bool(request.form.get("hard")),
            area=request.form.get("area") or None,
        )
        if sugg and sugg["kind"] == "done":
            task = db.get_task(g.db, task_id) if task_id else None
            flash(f"Ticked off “{task['title']}”." if task
                  else "That task is no longer there.")
        else:
            # Accepting is an explicit click, so it is never refused -- but the
            # same commitment can arrive by email and by his own thumbs, and
            # being told is better than finding two rows for it next week.
            twin = capture.duplicate_elsewhere(g.db, task_id)
            if twin:
                flash(f"Heads up: #{twin['id']} “{twin['title']}” was already on your "
                      "list and looks like the same thing.")
    elif action == "dismiss":
        db.dismiss_suggestion(g.db, sugg_id)
    return redirect(url_for("inbox"))


@app.route("/inbox/scan", methods=["POST"])
def inbox_scan():
    try:
        import email_scan
        written = email_scan.scan(g.db, days=int(request.form.get("days", 3)))
        flash(f"Scanned mail — {len(written)} new suggestion(s)."
              if written else "Scanned mail — nothing needed your attention.")
    except Exception as exc:                     # noqa: BLE001 - surfaced to the user
        flash(f"Email scan failed: {exc}")
    return redirect(url_for("inbox"))


# --------------------------------------------------------------- recurring

@app.route("/recurring")
def recurring():
    templates = [t for t in db.list_templates(g.db) if not t["agent"]]
    return render_template(
        "recurring.html",
        templates=[(t, recur.describe(t), recur.upcoming(t, 3)) for t in templates],
    )


@app.route("/recurring/add", methods=["POST"])
def recurring_add():
    title = request.form.get("title", "").strip()
    kind = request.form.get("rule_kind", "monthly")
    if not title:
        return redirect(url_for("recurring"))

    def as_int(field):
        value = request.form.get(field)
        return int(value) if value and value.isdigit() else None

    db.add_template(
        g.db, title, kind,
        notes=request.form.get("notes") or None,
        area=request.form.get("area") or None,
        # The form always posts rule_n (the hidden "every N days" box). Only a
        # days rule means it; for monthly it now means "every N months".
        rule_n=as_int("rule_n") if kind == "days" else None,
        rule_dow=as_int("rule_dow"),
        rule_day=as_int("rule_day"),
        rule_month=as_int("rule_month"),
        lead_days=as_int("lead_days") or 0,
    )
    recur.spawn_due(g.db)
    return redirect(url_for("recurring"))


@app.route("/recurring/<int:template_id>/<action>", methods=["POST"])
def recurring_action(template_id, action):
    if action == "pause":
        db.set_template_active(g.db, template_id, False)
    elif action == "resume":
        db.set_template_active(g.db, template_id, True)
        recur.spawn_due(g.db)
    elif action == "delete":
        db.delete_template(g.db, template_id)
        flash("Rule deleted. Tasks it already created were left alone.")
    return redirect(url_for("recurring"))


# --------------------------------------------------------------- scheduled

@app.route("/scheduled")
def scheduled():
    """Everything that runs on a schedule, in one list: bot jobs (editable
    here), recurring to-dos, and the Mac's background programs (shown only)."""
    import jobs
    templates = db.list_templates(g.db)
    bot = [(t, recur.describe(t), jobs.next_run(t) if t["active"] else None)
           for t in templates if t["agent"]]
    bot.sort(key=lambda r: (r[2] is None, r[2] or datetime.datetime.max))
    todos = [(t, recur.describe(t), recur.upcoming(t, 1)) for t in templates if not t["agent"]]
    background = jobs.background_jobs()
    return render_template(
        "scheduled.html", bot=bot, todos=todos, reminders=jobs.telegram_reminders(),
        routines=[r for r in background if r["group"] == "routine"],
        always=[r for r in background if r["group"] in ("always", "plumbing")],
        ago=projects.ago)


@app.route("/scheduled/<int:template_id>/<action>", methods=["POST"])
def scheduled_action(template_id, action):
    import jobs
    t = db.get_template(g.db, template_id)
    if t and t["agent"]:
        if action in ("pause", "resume"):
            db.set_template_active(g.db, template_id, action == "resume")
        elif action == "approve":
            # A job that has never run counts from now, so approving one that
            # waited a while doesn't fire a "missed" run at once.
            g.db.execute("UPDATE templates SET approved = 1, active = 1, "
                         "created_at = CASE WHEN last_due IS NULL THEN ? ELSE created_at END "
                         "WHERE id = ?", (db.now(), template_id))
            g.db.commit()
        elif action == "delete":
            db.delete_template(g.db, template_id)
            flash(f"Stopped: {t['title']}")
        elif action == "time":
            hhmm = jobs.valid_time(request.form.get("run_time", ""))
            if hhmm:
                g.db.execute("UPDATE templates SET run_time = ? WHERE id = ?", (hhmm, template_id))
                g.db.commit()
    return redirect(url_for("scheduled"))


# ------------------------------------------------------------------ travel

@app.route("/travel")
def travel_page():
    upcoming, past = travel.trips(g.db)
    packing = db.packing_sections(g.db) if viewer() != "sam" else []
    return render_template("travel.html", upcoming=upcoming, past=past[:10],
                           scanned_at=db.get_kv(g.db, "travel_scanned_at"),
                           T=travel, packing=packing)


# Packing list (2026-12-02): Alex's own, so not in PARTNER_ENDPOINTS. Ticking
# posts a form; app.js sends the same POST in the background so the page
# doesn't jump back to the top on every tap.
def _packing_done():
    if request.headers.get("X-Requested-With") == "fetch":
        return ("", 204)
    return redirect(url_for("travel_page") + "#packing")


@app.route("/travel/packing/<int:item_id>", methods=["POST"])
def packing_toggle(item_id):
    db.set_packed(g.db, item_id, request.form.get("packed") == "1")
    return _packing_done()


@app.route("/travel/packing/clear", methods=["POST"])
def packing_clear():
    n = db.clear_packing(g.db)
    flash(f"Packing list cleared ({n} unticked)." if n else "Packing list was already clear.")
    return redirect(url_for("travel_page") + "#packing")


@app.route("/travel/packing/add", methods=["POST"])
def packing_add():
    label = _form_text("label")
    if label:
        db.add_packing_item(g.db, _form_text("section"), label)
        flash(f"Added {label} to the packing list.")
    return redirect(url_for("travel_page") + "#packing")


@app.route("/travel/packing/<int:item_id>/delete", methods=["POST"])
def packing_delete(item_id):
    row = db.delete_packing_item(g.db, item_id)
    if row:
        flash(f"Removed {row['label']} from the packing list.")
    return redirect(url_for("travel_page") + "#packing")


@app.route("/travel/<int:trip_id>")
def trip_detail(trip_id):
    trip = db.get_trip(g.db, trip_id)
    if not trip:
        return redirect(url_for("travel_page"))
    return render_template("trip.html", v=travel.view(g.db, trip), T=travel,
                           kinds=db.ITEM_KINDS)


def _form_date(name):
    """Date inputs post ISO, but the shared parser reads them anyway: one
    date parser for every way in (README, "Things that will bite")."""
    text = (request.form.get(name) or "").strip()
    parsed = capture.parse_date(text, today=_today()) if text else None
    return parsed or None


def _form_text(name):
    return (request.form.get(name) or "").strip() or None


@app.route("/travel/add", methods=["POST"])
def trip_add():
    name = _form_text("name")
    if not name:
        return redirect(url_for("travel_page"))
    start = _form_date("start_date")
    trip_id = db.add_trip(g.db, name, start_date=start,
                          end_date=_form_date("end_date") or start)
    db.write_log(g.db, "travel", f"added trip {name}")
    travel.after_change(g.db)
    return redirect(url_for("trip_detail", trip_id=trip_id))


@app.route("/travel/<int:trip_id>/save", methods=["POST"])
def trip_save(trip_id):
    fields = {"name": _form_text("name"), "start_date": _form_date("start_date"),
              "end_date": _form_date("end_date"), "notes": _form_text("notes"),
              "no_flight": 1 if request.form.get("no_flight") else 0,
              "no_stay": 1 if request.form.get("no_stay") else 0}
    if not fields["name"]:
        fields.pop("name")                      # never blank out a name
    db.update_trip(g.db, trip_id, **fields)
    travel.after_change(g.db)
    flash("Saved.")
    return redirect(url_for("trip_detail", trip_id=trip_id))


@app.route("/travel/<int:trip_id>/delete", methods=["POST"])
def trip_delete(trip_id):
    trip = db.get_trip(g.db, trip_id)
    if trip:
        db.delete_trip(g.db, trip_id)
        db.write_log(g.db, "travel", f"deleted trip {trip['name']}")
        travel.after_change(g.db)
        flash(f"Deleted “{trip['name']}” and its bookings.")
    return redirect(url_for("travel_page"))


def _item_form():
    kind = request.form.get("kind")
    return {"kind": kind if kind in db.ITEM_KINDS else "other",
            "direction": (request.form.get("direction") or None) if kind == "flight" else None,
            "title": _form_text("title"), "confirmation": _form_text("confirmation"),
            "start_date": _form_date("start_date"), "start_time": _form_text("start_time"),
            "end_date": _form_date("end_date"), "end_time": _form_text("end_time"),
            "place": _form_text("place"), "details": _form_text("details"),
            "status": "cancelled" if request.form.get("cancelled") else "booked"}


@app.route("/travel/<int:trip_id>/item", methods=["POST"])
def trip_item_add(trip_id):
    fields = _item_form()
    if db.get_trip(g.db, trip_id) and fields["title"]:
        db.add_trip_item(g.db, trip_id=trip_id, source_desc="added by hand", **fields)
        travel.after_change(g.db)
        flash(f"Added {fields['title']}.")
    return redirect(url_for("trip_detail", trip_id=trip_id))


@app.route("/travel/item/<int:item_id>/save", methods=["POST"])
def trip_item_save(item_id):
    item = db.get_trip_item(g.db, item_id)
    if not item:
        return redirect(url_for("travel_page"))
    fields = _item_form()
    if not fields["title"]:
        fields.pop("title")
    moved_to = request.form.get("trip_id", type=int)
    if moved_to and db.get_trip(g.db, moved_to):
        fields["trip_id"] = moved_to
    db.update_trip_item(g.db, item_id, **fields)
    travel.after_change(g.db)
    flash("Saved.")
    return redirect(url_for("trip_detail", trip_id=fields.get("trip_id", item["trip_id"])))


@app.route("/travel/item/<int:item_id>/delete", methods=["POST"])
def trip_item_delete(item_id):
    item = db.get_trip_item(g.db, item_id)
    if not item:
        return redirect(url_for("travel_page"))
    db.delete_trip_item(g.db, item_id)
    travel.after_change(g.db)
    flash(f"Removed {item['title']}.")
    return redirect(url_for("trip_detail", trip_id=item["trip_id"]))


@app.route("/travel/<int:trip_id>/need", methods=["POST"])
def trip_need(trip_id):
    """The one-tap "Not needed" / "Needed after all" on a checklist line."""
    what = request.form.get("what")
    if what in ("flight", "stay") and db.get_trip(g.db, trip_id):
        needed = request.form.get("needed") == "1"
        db.update_trip(g.db, trip_id, **{f"no_{what}": 0 if needed else 1})
        travel.after_change(g.db)
        noun = "flight" if what == "flight" else "place to stay"
        flash(f"Marked {noun} as {'needed' if needed else 'not needed'}.")
    return redirect(url_for("trip_detail", trip_id=trip_id))


@app.route("/travel/item/<int:item_id>/status", methods=["POST"])
def trip_item_status(item_id):
    """One tap to say "I cancelled this" (or undo it). A later copy of the
    confirmation email does not un-cancel it; only a change email does."""
    item = db.get_trip_item(g.db, item_id)
    if not item:
        return redirect(url_for("travel_page"))
    status = "cancelled" if request.form.get("status") == "cancelled" else "booked"
    db.update_trip_item(g.db, item_id, status=status,
                        change_note=f"Cancelled {_today():%-d %b} (marked by hand)"
                        if status == "cancelled" else None)
    travel.after_change(g.db)
    flash(f"{item['title']}: {'cancelled' if status == 'cancelled' else 'booked again'}.")
    return redirect(url_for("trip_detail", trip_id=item["trip_id"]))


@app.route("/travel/scan", methods=["POST"])
def travel_scan():
    try:
        news = travel.scan(g.db, days=request.form.get("days", 7, type=int))
        flash(" ".join(news) if news else "Checked email: no new or changed bookings.")
    except Exception as exc:                    # noqa: BLE001 - said, not swallowed
        flash(f"Couldn't check email: {exc}")
    return redirect(url_for("travel_page"))


# ------------------------------------------------------------------ social

@app.route("/social")
def social_page():
    problem = social.sync_if_stale(g.db)
    if problem:
        flash(problem)
    groups, not_social = social.upcoming(g.db)
    return render_template("social.html", groups=groups, not_social=not_social,
                           synced_at=db.get_kv(g.db, "social_synced_at"),
                           scanned_at=db.get_kv(g.db, "social_scanned_at"),
                           S=social, T=travel, who_label=social.WHO_LABEL,
                           calendar_name=social.SHARED_CALENDAR)


def _social_done(row, said):
    social.write_notes(g.db)
    flash(said)
    return redirect(url_for("social_page") + (f"#e{row['id']}" if row else ""))


@app.route("/social/add", methods=["POST"])
def social_add():
    title, when = _form_text("title"), _when_form()
    if not title or not when:
        flash("A social plan needs a name and a date.")
        return redirect(url_for("social_page"))
    who = request.form.get("who")
    who = who if who in db.WHO else "both"
    if request.form.get("on_calendar"):
        try:
            event_id = social.add_to_calendar(g.db, title, when, place=_form_text("place"),
                                              who=who, details=_form_text("details"),
                                              social=True)
            return _social_done(db.get_social(g.db, event_id),
                                f"Added {title} to Social and the shared calendar.")
        except Exception as exc:                # noqa: BLE001 - said, then kept locally
            flash(f"Couldn't put it on the calendar ({exc}); added it here only.")
    event_id = db.add_social(g.db, source="hand", title=title, place=_form_text("place"),
                             details=_form_text("details"), who=who, who_by_hand=1,
                             source_desc="added by hand", **when)
    return _social_done(db.get_social(g.db, event_id), f"Added {title}.")


@app.route("/social/<int:event_id>/who", methods=["POST"])
def social_who(event_id):
    row, who = db.get_social(g.db, event_id), request.form.get("who")
    if not row or who not in db.WHO:
        return redirect(url_for("social_page"))
    db.update_social(g.db, event_id, who=who, who_by_hand=1)
    return _social_done(row, f"{row['title']}: {social.WHO_LABEL[who]}.")


@app.route("/social/<int:event_id>/counts", methods=["POST"])
def social_counts(event_id):
    """"Not a social plan" (a doctor's visit the sort let through) or "It's
    social" (one it missed). Sticks: the sort never re-guesses it."""
    row = db.get_social(g.db, event_id)
    if not row:
        return redirect(url_for("social_page"))
    counts = request.form.get("social") == "1"
    db.update_social(g.db, event_id, social=1 if counts else 0, social_by_hand=1)
    return _social_done(row, f"{row['title']}: "
                        + ("added to Social." if counts else "hidden from Social."))


@app.route("/social/<int:event_id>/status", methods=["POST"])
def social_status(event_id):
    row = db.get_social(g.db, event_id)
    if not row:
        return redirect(url_for("social_page"))
    status = "cancelled" if request.form.get("status") == "cancelled" else "on"
    db.update_social(g.db, event_id, status=status,
                     change_note=f"Cancelled {_today():%-d %b} (marked by hand)"
                     if status == "cancelled" else None)
    return _social_done(row, f"{row['title']}: "
                        + ("cancelled." if status == "cancelled" else "back on."))


@app.route("/social/<int:event_id>/save", methods=["POST"])
def social_save(event_id):
    row = db.get_social(g.db, event_id)
    if not row:
        return redirect(url_for("social_page"))
    db.update_social(g.db, event_id, details=_form_text("details"))
    said = _save_event(row)
    return _social_done(row, said)


def _when_form():
    """The date/time fields shared by the Social and Calendar forms. "All
    day" (or no start time) makes an all-day event; an end date is only
    offered for those."""
    start = _form_date("start_date")
    if not start:
        return None
    all_day = request.form.get("all_day") or not _form_text("start_time")
    return social.when_fields(start, None if all_day else _form_text("start_time"),
                              _form_date("end_date") if all_day else start,
                              None if all_day else _form_text("end_time"))


def _save_event(row):
    """Apply an edit form to an event: on the shared calendar for a calendar
    entry (there and here at once), locally for the others. Returns what to
    say."""
    title = _form_text("title") or row["title"]
    when = _when_form()
    place = (request.form.get("place") or "").strip()
    if row["source"] != "calendar":
        db.update_social(g.db, row["id"], title=title, place=place or None,
                         **(when or {}))
        return "Saved."
    try:
        changed = social.edit_on_calendar(g.db, row, title=title, place=place, when=when)
    except Exception as exc:                    # noqa: BLE001 - said, not swallowed
        return f"Couldn't change it on the calendar: {exc}"
    return "Saved, and changed on the shared calendar." if changed else "Saved."


@app.route("/social/<int:event_id>/push", methods=["POST"])
def social_push(event_id):
    """Put an email or typed-in plan on the shared calendar."""
    row = db.get_social(g.db, event_id)
    if not row or row["source"] == "calendar":
        return redirect(url_for("social_page"))
    when = social.when_fields(row["start_date"], row["start_time"], row["end_date"],
                              row["end_time"])
    try:
        social.add_to_calendar(g.db, row["title"], when, place=row["place"], row=row)
        said = f"Put {row['title']} on the shared calendar."
    except Exception as exc:                    # noqa: BLE001
        said = f"Couldn't put it on the calendar: {exc}"
    return _back_to(row, said)


def _back_to(row, said):
    """Back to whichever tab the button was on."""
    flash(said)
    social.write_notes(g.db)
    if request.form.get("back") == "calendar" and row and row["start_date"]:
        return redirect(url_for("calendar_page", day=row["start_date"]))
    return redirect(url_for("social_page") + (f"#e{row['id']}" if row else ""))


@app.route("/social/<int:event_id>/delete", methods=["POST"])
def social_delete(event_id):
    """Remove a plan; a calendar entry is deleted from the shared calendar."""
    row = db.get_social(g.db, event_id)
    if not row:
        return redirect(url_for("social_page"))
    if row["source"] == "calendar":
        try:
            social.delete_from_calendar(g.db, row)
            said = f"Deleted {row['title']} from the shared calendar."
        except Exception as exc:                # noqa: BLE001
            said = f"Couldn't delete it from the calendar: {exc}"
    else:
        db.delete_social(g.db, event_id)
        said = f"Removed {row['title']}."
    return _back_to(row if request.form.get("back") == "calendar" else None, said)


@app.route("/calendar")
def calendar_page():
    problem = social.sync_if_stale(g.db)
    if problem:
        flash(problem)
    today = _today()
    day = _arg_date("day")
    if request.args.get("month"):
        try:
            first = datetime.date.fromisoformat(request.args["month"] + "-01")
        except ValueError:
            first = today.replace(day=1)
        if not day or (day.year, day.month) != (first.year, first.month):
            day = today if (today.year, today.month) == (first.year, first.month) else first
        m = calview.month(g.db, first.year, first.month, today, day)
    else:
        day = day or today
        start = _arg_date("start") or calview.start_for(day, today)
        m = calview.weeks(g.db, start, today, day, show_past=bool(request.args.get("past")))
    return render_template("calendar.html", m=m, day=day, today=today, chip_class=calview.chip_class,
                           S=social, who_label=social.WHO_LABEL,
                           calendar_name=social.SHARED_CALENDAR,
                           synced_at=db.get_kv(g.db, "social_synced_at"))


def _arg_date(name):
    try:
        return datetime.date.fromisoformat(request.args.get(name) or "")
    except ValueError:
        return None


@app.route("/calendar/add", methods=["POST"])
def calendar_add():
    title, when = _form_text("title"), _when_form()
    if not title or not when:
        flash("An event needs a name and a date.")
        return redirect(url_for("calendar_page"))
    try:
        social.add_to_calendar(g.db, title, when, place=_form_text("place"),
                               who=request.form.get("who") or "both")
        flash(f"Added {title} to the shared calendar.")
    except Exception as exc:                    # noqa: BLE001
        flash(f"Couldn't add it to the calendar: {exc}")
    return redirect(url_for("calendar_page", day=when["start_date"]))


@app.route("/calendar/<int:event_id>/save", methods=["POST"])
def calendar_save(event_id):
    row = db.get_social(g.db, event_id)
    if not row:
        return redirect(url_for("calendar_page"))
    who = request.form.get("who")
    if who in db.WHO and who != row["who"]:
        db.update_social(g.db, event_id, who=who, who_by_hand=1)
    said = _save_event(row)
    row = db.get_social(g.db, event_id) or row
    flash(said)
    return redirect(url_for("calendar_page", day=row["start_date"]))


@app.route("/social/scan", methods=["POST"])
def social_scan():
    news, problems = social.scan(g.db, days=request.form.get("days", 7, type=int))
    flash(" ".join(news + [f"Couldn't read the {p}" for p in problems])
          or "Up to date with the calendar and email.")
    return redirect(url_for("social_page"))


# ---------------------------------------------------------------- projects

@app.route("/projects")
def projects_page():
    rows = [(p, projects.git_facts(p["folder"])) for p in db.list_projects(g.db)]
    return render_template(
        "projects.html",
        active=[r for r in rows if r[0]["status"] == "active"],
        ideas=[r for r in rows if r[0]["status"] == "idea"],
        resting=[r for r in rows if r[0]["status"] in ("paused", "done")],
        working={p["id"]: st for p, _ in rows if (st := work.status(p))},
        ago=projects.ago,
    )


@app.route("/projects/<int:project_id>")
def project_detail(project_id):
    project = db.get_project(g.db, project_id)
    if not project:
        return redirect(url_for("projects_page"))
    return render_template("project.html", p=project,
                           git=projects.git_facts(project["folder"]),
                           session_state=work.status(project),
                           ago=projects.ago, statuses=db.PROJECT_STATUSES)


@app.route("/projects/new")
def project_new():
    return render_template("project.html", p=None, git=None, session_state=None,
                           ago=projects.ago, new_status=request.args.get("status"),
                           statuses=db.PROJECT_STATUSES)


def _project_form():
    return {k: (request.form.get(k) or "").strip() or None
            for k in db.PROJECT_FIELDS if k in request.form}


@app.route("/projects/add", methods=["POST"])
def project_add():
    fields = _project_form()
    name = fields.pop("name", None)
    if name:
        try:
            project_id = db.add_project(g.db, name, **fields)
            db.write_log(g.db, "project", f"added {name}")
            # Back to the Projects tab, where the new row shows up. (Landing on
            # the project's own page felt like being stuck somewhere else.)
            flash(f"Added “{name}”" + (" to Ideas." if fields.get("status") == "idea" else "."))
            return redirect(url_for("projects_page"))
        except db.sqlite3.IntegrityError:
            flash(f"There's already a project called “{name}”.")
    return redirect(url_for("projects_page"))


@app.route("/projects/<int:project_id>/save", methods=["POST"])
def project_update(project_id):
    fields = _project_form()
    if "name" in fields and not fields["name"]:
        fields.pop("name")                      # never blank out a name
    db.update_project(g.db, project_id, **fields)
    db.write_log(g.db, "project", f"p{project_id}: {', '.join(fields)}")
    flash("Saved.")
    return redirect(url_for("project_detail", project_id=project_id))


STATUS_SAID = {"idea": "Moved to Ideas.", "active": "Marked active.", "paused": "Paused.",
               "done": "Marked complete. It moves to the bottom of Projects."}


@app.route("/projects/<int:project_id>/status", methods=["POST"])
def project_status(project_id):
    """The one-tap buttons on a project's page, so changing status doesn't
    mean opening Edit, finding the dropdown, and saving the whole form."""
    status = request.form.get("status")
    project = db.get_project(g.db, project_id)
    if not project or status not in db.PROJECT_STATUSES:
        return redirect(url_for("projects_page"))
    if status != project["status"]:
        db.update_project(g.db, project_id, status=status)
        db.write_log(g.db, "project", f"{project['name']}: {status}")
    flash(STATUS_SAID[status])
    return redirect(url_for("project_detail", project_id=project_id))


@app.route("/projects/<int:project_id>/work", methods=["POST"])
def project_work(project_id):
    project = db.get_project(g.db, project_id)
    if not project:
        return redirect(url_for("projects_page"))
    note = (request.form.get("note") or "").strip() or None
    error = work.start(project, note)
    if error:
        flash(error)
    else:
        if project["status"] == "idea":
            # Started means it's no longer just an idea: it moves up to Active.
            db.update_project(g.db, project_id, status="active")
        db.write_log(g.db, "work", f"started a session on {project['name']}"
                     + (f": {note}" if note else ""))
        flash(f"Started. Open the Claude app and look for “{project['name']}”. "
              "It'll message you on Telegram when it's done.")
        return redirect(url_for("projects_page"))
    return redirect(url_for("project_detail", project_id=project_id))


@app.route("/projects/<int:project_id>/stop", methods=["POST"])
def project_stop(project_id):
    project = db.get_project(g.db, project_id)
    if project:
        work.stop(project)
        db.write_log(g.db, "work", f"closed the session on {project['name']}")
        flash("Session closed.")
    return redirect(url_for("project_detail", project_id=project_id))


# ------------------------------------------------------------------- other

@app.route("/sync/calendar", methods=["POST"])
def sync_calendar():
    try:
        import cal
        events = cal.sync(g.db)
        flash(f"Calendar synced — {len(events)} events in the next 30 days.")
    except Exception as exc:                     # noqa: BLE001 - surfaced to the user
        flash(f"Calendar sync failed: {exc}")
    return redirect(request.referrer or url_for("today"))


@app.route("/activity")
def activity():
    return render_template("activity.html", entries=db.recent_log(g.db, 100))


@app.route("/api/task/<int:task_id>/done", methods=["POST", "GET"])
def api_task_done(task_id):
    """The Done button inside an ntfy notification.

    Exempt from the login redirect by necessity — a push notification can't
    carry a session cookie — so it's gated on NUDGE_TOKEN instead, and does
    exactly one narrow, reversible thing (a task can be reopened)."""
    token = os.environ.get("NUDGE_TOKEN")
    if not token or not hmac.compare_digest(request.args.get("token", ""), token):
        return jsonify({"error": "bad token"}), 403
    task = db.get_task(g.db, task_id)
    if not task:
        return jsonify({"error": "no such task"}), 404
    db.complete_task(g.db, task_id)
    db.write_log(g.db, "done-from-push", task["title"])
    return jsonify({"ok": True, "title": task["title"]})


@app.route("/api/capture", methods=["POST"])
def api_capture():
    """One line of text becomes one task. This is what the iOS Shortcut calls.

    POST only, unlike the Done button in a notification: that one flips a flag
    on a task he already has and is reversible, while this creates rows, and a
    GET that writes gets prefetched by link previews and left in server logs
    with its token in the query string.

    Gated on CAPTURE_TOKEN rather than the session, because a Shortcut is not a
    browser and has no cookie. The token can only ADD, which is the point of
    keeping it a separate endpoint from everything else: someone holding it can
    put junk on the list, which is annoying and visible. It cannot read a task,
    a calendar or an email.
    """
    supplied = request.headers.get("X-Capture-Token", "")
    if not hmac.compare_digest(supplied, capture_token()):
        return jsonify({"error": "bad token"}), 403

    data = request.get_json(silent=True) or {}
    text = (data.get("text") or request.form.get("text") or "").strip()
    if not text:
        return jsonify({"error": "no text"}), 400

    results = capture.commit_many(g.db, text, source="shortcut", today=_today())
    if not results:
        return jsonify({"error": "nothing to add"}), 400
    db.write_log(g.db, "capture", f"{len(results)}: "
                 + "; ".join(cap.title for _, cap, _ in results))

    # `spoken` is what the Shortcut reads back out loud, and it is the only
    # confirmation he gets while the phone is in his pocket -- so it names every
    # task and its day, not just a count.
    spoken = " ".join(note for _, _, note in results)
    return jsonify({
        "ok": True,
        "count": len(results),
        "spoken": spoken,
        "tasks": [{
            "id": task_id, "title": cap.title,
            "due_date": cap.due_date, "hard": cap.hard,
            "due_time": cap.due_time, "area": cap.area,
            "est_minutes": cap.est_minutes, "priority": cap.priority,
            "guessed": cap.guessed, "unresolved": cap.unresolved,
            "project_hint": cap.project_hint,
            "already_on_list": bool(cap.duplicate_of),
        } for task_id, cap, _ in results],
    })


# The bot's half lives in the macmini-bot repo; it echoes the words to
# Telegram and types them into the bot's Claude session.
VOICE_SCRIPT = os.environ.get(
    "VOICE_SCRIPT", os.path.expanduser("~/code/macmini-bot/bin/voice"))


@app.route("/api/voice", methods=["POST"])
def api_voice():
    """What he says into the Action Button shortcut, handed to the Telegram bot.

    Not the same as /api/capture, which turns words into tasks. This one is a
    conversation: the words go to the bot's Claude session and the answer comes
    back in Telegram, as if he had typed them there.

    It has its own token, separate from the capture token, because it is a far
    bigger key: the capture token can only add a task, while this one talks to
    a Claude that runs commands on the Mac. Both live only on /capture, behind
    the login, and the app is reachable only on his tailnet.
    """
    return _relay_voice(voice_token(), VOICE_SCRIPT, "voice")


# Sam's Action Button (2026-11-21): the same thing for her own bot
# (~/code/sam-bot), with its own token, shown on her Phone tab.
PARTNER_VOICE_SCRIPT = os.environ.get(
    "PARTNER_VOICE_SCRIPT", os.path.expanduser("~/code/sam-bot/bin/voice"))


@app.route("/api/voice/sam", methods=["POST"])
def api_voice_sam():
    """Sam's Action Button shortcut, handed to HER bot. Separate token from
    Alex's, so neither phone's shortcut can reach the other's bot."""
    return _relay_voice(sam_voice_token(), PARTNER_VOICE_SCRIPT, "voice-sam")


def _relay_voice(token, script, log_kind):
    supplied = request.headers.get("X-Voice-Token", "")
    if not hmac.compare_digest(supplied, token):
        return jsonify({"error": "bad token"}), 403
    data = request.get_json(silent=True) or {}
    text = (data.get("text") or request.form.get("text") or "").strip()
    if not text:
        return jsonify({"error": "no text", "spoken": "I didn't hear anything."}), 400
    try:
        result = subprocess.run([script], input=text, capture_output=True,
                                text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return jsonify({"error": str(e), "spoken": "The Mac couldn't pass that on."}), 502
    said = result.stdout.strip() or result.stderr.strip()
    db.write_log(g.db, log_kind, f"{len(text)} chars, exit {result.returncode}")
    if result.returncode != 0:
        return jsonify({"error": said, "spoken": said}), 502
    # Nothing spoken on success: Alex found a voice saying "Sent." every time
    # annoying (2026-10-12), and the 🎤 echo in Telegram already confirms it.
    # Failures still say why, since that's the only way he'd know.
    return jsonify({"ok": True, "spoken": ""})


def sam_voice_token():
    """Her Action Button shortcut's key; generated and kept like voice_token."""
    from_env = os.environ.get("PARTNER_VOICE_TOKEN")
    if from_env:
        return from_env
    token = db.get_kv(g.db, "sam_voice_token")
    if not token:
        token = secrets.token_urlsafe(24)
        db.set_kv(g.db, "sam_voice_token", token)
        db.write_log(g.db, "voice-sam", "generated a token for Sam's voice shortcut")
    return token


@app.route("/phone")
def phone_setup():
    """Sam's Phone tab: how to set up her Action Button shortcut."""
    return render_template("phone.html", voice_token=sam_voice_token())


def voice_token():
    """The Action Button shortcut's key. Generated and kept like capture_token,
    see there for why it is generated in-app instead of required in .env."""
    from_env = os.environ.get("VOICE_TOKEN")
    if from_env:
        return from_env
    token = db.get_kv(g.db, "voice_token")
    if not token:
        token = secrets.token_urlsafe(24)
        db.set_kv(g.db, "voice_token", token)
        db.write_log(g.db, "voice", "generated a token for the voice shortcut")
    return token


def capture_token():
    """The secret the phone Shortcut sends, and where it comes from.

    `CAPTURE_TOKEN` in .env still wins if it is set. Otherwise one is generated
    on first use and kept in `kv`, and shown on /capture behind the login.

    It used to require the .env edit, and that was a real mistake: setting up a
    feature you use FROM YOUR PHONE, by voice, needed an SSH session to a
    droplet. So the wall stood exactly where the person was least able to climb
    it -- and because a missing token returns the same 403 as a wrong one, the
    Shortcut just went quiet and there was nothing to tell you why.

    Generated rather than blank-by-default on purpose: 24 bytes of urandom is
    not guessable, and an endpoint that can only ADD is a smaller thing to hold
    open than a setup step nobody can complete from the device they are on.
    """
    from_env = os.environ.get("CAPTURE_TOKEN")
    if from_env:
        return from_env
    token = db.get_kv(g.db, "capture_token")
    if not token:
        token = secrets.token_urlsafe(24)
        db.set_kv(g.db, "capture_token", token)
        db.write_log(g.db, "capture", "generated a token for the phone shortcut")
    return token


def _worker_ok():
    """The booking worker on his Mac authenticates with a shared token.

    Session cookies are no use here: the worker is a background process on
    another machine, not a browser. The token gates two narrow endpoints that
    can only move a job he himself queued through its own lifecycle.
    """
    token = os.environ.get("WORKER_TOKEN")
    supplied = request.headers.get("X-Worker-Token", "")
    return bool(token) and hmac.compare_digest(supplied, token)


@app.route("/api/booking/claim", methods=["POST"])
def api_booking_claim():
    """The Mac asks for work. It PULLS -- his laptop needs no open port."""
    if not _worker_ok():
        return jsonify({"error": "bad token"}), 403
    job = db.claim_booking_job(g.db)
    if not job:
        return jsonify({"job": None})
    return jsonify({"job": {k: job[k] for k in
                            ("id", "kind", "book_date", "start_time", "end_time")}})


@app.route("/api/booking/<int:job_id>/result", methods=["POST"])
def api_booking_result(job_id):
    """The Mac reports back. Never carries card details -- only which SOURCE
    paid, so he can be told when it fell back to the card."""
    if not _worker_ok():
        return jsonify({"error": "bad token"}), 403
    if not db.get_booking_job(g.db, job_id):
        return jsonify({"error": "no such job"}), 404
    data = request.get_json(silent=True) or {}
    db.finish_booking_job(
        g.db, job_id,
        ok=bool(data.get("booked")),
        paid_with=data.get("paid_with"),
        charged=data.get("charged"),
        note=(data.get("note") or "")[:400])
    return jsonify({"ok": True})


@app.route("/manifest.webmanifest")
def manifest():
    return app.send_static_file("manifest.webmanifest")


if __name__ == "__main__":
    db.init()
    # debug=True exposes the Werkzeug console, which is remote code execution to
    # anyone who reaches it. Opt in explicitly for local work; never in prod.
    # HOST=127.0.0.1 on the Mac mini, where Tailscale Serve is the only way in
    # (see README "Deployment"); 0.0.0.0 was for nginx on the droplet.
    app.run(host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("PORT", 5010)),
            debug=os.environ.get("LIFE_DEBUG") == "1")
