"""Recipe Book — a personal repository of everything I cook.

  python3 app.py            # http://localhost:5002

Every dish gets an entry with a name and a source. Each time you make it you add a
dated cook session; the questions you ask mid-cook and the adjustments you land on
attach to that recipe, so the fifth attempt starts from what the first four taught you.

Set ANTHROPIC_API_KEY in .env for photo/link capture and mid-cook Q&A.
"""
import datetime
import json
import os

from dotenv import load_dotenv
from flask import (Flask, Response, flash, g, jsonify, redirect, render_template,
                   request, session, send_from_directory, stream_with_context,
                   url_for)

import ai
import calories
import satfat
import convo
import cook as cook_ai          # module; the route below is also called `cook`
import db
import extract
import find
import media as media_mod
import plan
import shopping
import share

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

app = Flask(__name__)
import demo  # showcase: banner + fence when DEMO_MODE=1, inert otherwise
demo.install(app, blocked=['/share/.*', '/recipe/\\d+/share', '/add/link', '/add/photo.*'],
             home_url=os.environ.get("DEMO_HOME_URL"), setup_url=os.environ.get("DEMO_SETUP_URL"))
# SECRET_KEY signs the session cookie. It MUST be set and stable in production —
# a random one regenerates on every restart, silently logging you out each time
# the app is redeployed.
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24)
app.permanent_session_lifetime = datetime.timedelta(days=365)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Only send the cookie over HTTPS in production; localhost is plain HTTP.
    SESSION_COOKIE_SECURE=bool(os.environ.get("RECIPE_PASSWORD")),
)


# share_receive authenticates with a shared secret instead of a session cookie,
# because a server-to-server POST has no browser session. It is the only entry
# here that accepts data — keep it that way, and see share_receive for its guards.
OPEN_ENDPOINTS = {"login", "static", "manifest", "share_receive"}


@app.before_request
def _require_auth():
    """A session cookie, not Basic auth.

    Basic auth was fine behind a Wi-Fi, but iOS routinely forgets those
    credentials when a page is launched from the home screen in standalone mode
    — which would mean typing a 24-character password one-handed at the stove
    every time. A signed session cookie lasts a year and survives relaunches.

    Inert until RECIPE_PASSWORD is set, so it stays open on localhost."""
    password = os.environ.get("RECIPE_PASSWORD")
    if not password:
        return None
    if request.endpoint in OPEN_ENDPOINTS:
        return None
    if session.get("in"):
        return None
    return redirect(url_for("login", next=request.full_path.rstrip("?")))


@app.route("/login", methods=["GET", "POST"])
def login():
    password = os.environ.get("RECIPE_PASSWORD")
    if not password or session.get("in"):
        return redirect(url_for("library"))

    error = None
    if request.method == "POST":
        # compare_digest so a wrong guess can't be timed character by character
        import hmac
        if hmac.compare_digest(request.form.get("password", ""), password):
            session["in"] = True
            session.permanent = True
            nxt = request.args.get("next") or request.form.get("next") or ""
            return redirect(nxt if nxt.startswith("/") else url_for("library"))
        error = "Not that one."
    return render_template("login.html", error=error,
                           next=request.args.get("next", "")), (401 if error else 200)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


def _sse(payload):
    """One server-sent event. The double newline is the frame terminator."""
    return f"data: {json.dumps(payload)}\n\n"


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


# The app name is per-instance: the same code runs one person's book and their
# parents', and theirs should not be called "Recipe Book". Set APP_NAME in .env.
APP_NAME = os.environ.get("APP_NAME", "Recipe Book")
# What iOS prints under the home-screen icon. It truncates around 12 characters,
# so a long instance name needs a short label or it reads "Barry & Eile…".
APP_SHORT_NAME = os.environ.get("APP_SHORT_NAME", APP_NAME)


def _wants_json():
    """Whether this POST came from the page's own fetch rather than a form.

    Set explicitly by the caller instead of sniffing Accept: a browser sends
    Accept: */* on a normal form post too, and answering that with JSON would
    strand anyone running without JS on a page of raw braces."""
    return request.headers.get("X-Requested-With") == "fetch"


@app.context_processor
def _brand():
    return {"app_name": APP_NAME, "find_available": find.available(),
            "satfat_daily": satfat.DAILY_TARGET_G,
            "satfat_high": satfat.HIGH_PER_SERVING_G}


@app.context_processor
def _assets():
    """Stamp CSS and JS URLs with the file's mtime.

    A deploy that changes only static files is invisible to the phone otherwise:
    Flask serves them with `Cache-Control: no-cache`, which asks the browser to
    revalidate, and an installed-to-the-home-screen PWA does not reliably obey
    that. The stamp changes the URL, so a changed file is a different resource
    and there is nothing to serve stale. It also makes "did my change actually
    ship?" answerable by looking at the page source.
    """
    def static_url(filename):
        try:
            stamp = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
        except OSError:
            stamp = 0          # missing file: let url_for 404 honestly, unstamped
        return url_for("static", filename=filename, v=stamp)
    return {"static_url": static_url}


@app.route("/static/manifest.webmanifest")
def manifest():
    """Generated rather than static, so the home-screen name follows APP_NAME.
    A hardcoded manifest would install on their phones under his name."""
    return Response(json.dumps({
        "name": APP_NAME, "short_name": APP_SHORT_NAME,
        "start_url": "/", "display": "standalone",
        "background_color": "#f7f5f2", "theme_color": "#f7f5f2",
        "icons": [
            {"src": url_for("static", filename="icon-192.png"),
             "sizes": "192x192", "type": "image/png"},
            {"src": url_for("static", filename="icon-512.png"),
             "sizes": "512x512", "type": "image/png"},
        ],
    }), mimetype="application/manifest+json")


@app.template_filter("source_line")
def _source_line(recipe):
    """One human-readable line of provenance, whatever the source type.

    Both the library card and the recipe page render this, so a recipe that
    arrived from someone else's instance says who sent it in both places from
    one edit. Who sent it leads — that is the first thing you want to know
    about a recipe you didn't add — and the original provenance follows, since
    "Shared by Sam" and "from Ottolenghi, p.114" are both true and the second
    is what you need when you go looking for the book.
    """
    kind = recipe.get("source_type") or "original"
    name = recipe.get("source_name")
    detail = recipe.get("source_detail")
    if kind == "original":
        line = "My own recipe" + (f" — {detail}" if detail else "")
    else:
        parts = [p for p in (name, detail) if p]
        line = " — ".join(parts) if parts else {
            "book": "From a book", "url": "From the web", "card": "Recipe card",
            "screenshot": "Screenshot"}.get(kind, "")

    sender = recipe.get("shared_from")
    if sender:
        # "My own recipe" is the sender's framing, not the recipient's — it
        # would read as though they wrote it themselves.
        if kind == "original":
            line = detail or ""
        return f"Shared by {sender}" + (f" · {line}" if line else "")
    return line


@app.template_filter("day")
def _day(value):
    """'2026-08-08 19:04:11' -> 'Aug 8, 2026'. Left alone if it doesn't parse."""
    import datetime
    if not value:
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(str(value)[:19], fmt).strftime("%b %-d, %Y")
        except ValueError:
            continue
    return value


# ---------------------------------------------------------------- library

def _names_a_source(search, sources):
    """"Come Hungry" is a cookbook, and the model reads it as an appetite — it
    returned 104 recipes where the word-match returned the 11 from that book.
    A query that appears in a source name is asking for that source, and the
    plain LIKE already answers it exactly."""
    q = search.lower()
    return any(q in (s["name"] or "").lower() for s in sources)


@app.route("/")
def library():
    search = (request.args.get("q") or "").strip()
    filt = request.args.get("filter") or None
    source = request.args.get("source") or None
    meal = request.args.get("meal") or None
    # Weeknight/weekend is gone from the UI along with the rest of the
    # sub-navigation; the column stays so no data was thrown away.
    occasion = None
    # A search is a question about the whole library — "something light with
    # chicken" — ranked by the model in find.py. Anything going wrong there
    # (no key, network, a 429) drops back to the plain LIKE search rather
    # than an error page; the search box must always work.
    sources = db.list_sources(g.db)
    ranked = None
    if not search:
        find.warm()   # about to type one; open the connections now, not then
    if search and find.available() and not _names_a_source(search, sources):
        try:
            ranked = find.rank(search, db.list_recipes(g.db))
        except Exception as e:  # noqa: BLE001 — any failure means "search the old way"
            app.logger.warning("find.rank failed, falling back to LIKE: %s", e)
    return render_template(
        "library.html",
        recipes=db.list_recipes(g.db, search or None, filt=filt, source_name=source,
                                meal=meal, occasion=occasion, ranked=ranked),
        search=search, filt=filt, source=source, meal=meal, occasion=occasion,
        ranked=ranked is not None,
        filters=db.FILTERS, counts=db.filter_counts(g.db), sources=sources,
        meals=db.MEAL_TYPES, occasions=db.OCCASIONS,
        meal_counts=db.meal_counts(g.db, search or None, filt=filt, source_name=source,
                                   ranked=ranked),
    )


@app.route("/media/<path:key>")
def media_file(key):
    # Storage keys are uuid4 and files are never rewritten under one, so a photo
    # fetched once never needs fetching again. Without this the phone re-pulled
    # every cookbook page on every visit to the recipe — the single most
    # expensive thing about having photos at all, on a 1 vCPU box over cellular.
    return send_from_directory(db.MEDIA, key, max_age=31536000)


@app.route("/recipe/<int:recipe_id>/want", methods=["POST"])
def toggle_want(recipe_id):
    db.toggle_want(g.db, recipe_id)
    return redirect(request.referrer or url_for("library"))


# ---------------------------------------------------------------- planning

@app.route("/plan")
def plan_page():
    p = db.latest_plan(g.db)
    return render_template("plan.html", plan=p,
                           messages=db.list_plan_messages(g.db, p["id"]),
                           ai_ready=ai.available(),
                           recipe_count=len(db.list_recipes(g.db)))


@app.route("/plan/ask", methods=["POST"])
def plan_ask():
    question = (request.form.get("text") or "").strip()
    if not question:
        return redirect(url_for("plan_page"))
    p = db.latest_plan(g.db)
    db.add_plan_message(g.db, p["id"], "user", question)
    g.db.commit()               # the question survives even if the call fails
    try:
        answer, actions = plan.ask(g.db, p["id"], question)
        if answer:
            db.add_plan_message(g.db, p["id"], "assistant", answer)
        for a in actions:
            flash(a)
    except ai.AIError as e:
        flash(str(e))
    return redirect(url_for("plan_page"))


@app.route("/plan/<int:plan_id>/clear", methods=["POST"])
def plan_clear(plan_id):
    db.clear_plan(g.db, plan_id)
    return redirect(url_for("plan_page"))


# ---------------------------------------------------------------- shopping

@app.route("/dinners")
def dinners():
    """What we had for dinner, a week at a time, with the saturated fat tally.
    Read-only: the Telegram bot does the logging (agent.py dinner ...)."""
    import datetime as dt
    try:
        anchor = dt.date.fromisoformat(request.args.get("week") or "")
        if not 2000 <= anchor.year <= 2100:
            raise ValueError
    except ValueError:
        anchor = dt.date.today()
    monday = anchor - dt.timedelta(days=anchor.weekday())
    sunday = monday + dt.timedelta(days=6)
    rows = db.list_dinners(g.db, monday.isoformat(), sunday.isoformat())
    days = []
    for i in range(7):
        d = monday + dt.timedelta(days=i)
        items = [r for r in rows if r["day"] == d.isoformat()]
        eaten = [r for r in items if r["source"] != "none"]
        known = [r["satfat_g"] for r in eaten if r["satfat_g"] is not None]
        days.append({"date": d, "items": items,
                     "satfat": round(sum(known), 1) if known else None,
                     # a dish with no figure means the total is a floor
                     "partial": len(known) < len(eaten),
                     "future": d > dt.date.today()})
    logged = [x for x in days if any(i["source"] != "none" for i in x["items"])]
    with_fat = [x["satfat"] for x in logged if x["satfat"] is not None]
    week = {
        "logged": len(logged),
        "avg": round(sum(with_fat) / len(with_fat), 1) if with_fat else None,
        "high": sum(1 for v in with_fat if v >= satfat.HIGH_PER_SERVING_G),
    }

    # The last eight weeks, one line each, and the dishes eaten most.
    start8 = monday - dt.timedelta(weeks=7)
    hist = db.list_dinners(g.db, start8.isoformat(), sunday.isoformat())
    weeks = []
    for w in range(8):
        ws = start8 + dt.timedelta(weeks=w)
        we = ws + dt.timedelta(days=6)
        wr = [r for r in hist if ws.isoformat() <= r["day"] <= we.isoformat()
              and r["source"] != "none"]
        if not wr:
            continue
        per_day = {}
        for r in wr:
            if r["satfat_g"] is not None:
                per_day[r["day"]] = per_day.get(r["day"], 0) + r["satfat_g"]
        weeks.append({"monday": ws, "nights": len({r["day"] for r in wr}),
                      "avg": round(sum(per_day.values()) / len(per_day), 1) if per_day else None})
    counts = {}
    for r in hist:
        if r["source"] == "none":
            continue
        name = r["recipe_title"] or r["text"] or "?"
        counts[(r["recipe_id"], name)] = counts.get((r["recipe_id"], name), 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:8]
    return render_template("dinners.html", days=days, week=week, monday=monday,
                           prev=monday - dt.timedelta(weeks=1),
                           next=monday + dt.timedelta(weeks=1),
                           is_current=monday + dt.timedelta(days=6) >= dt.date.today(),
                           weeks=list(reversed(weeks)), top=top)


@app.route("/shopping")
def shopping_history():
    """Every list you've made. The point of saving them is being able to walk to
    the library mid-shop and come back to the same ticks."""
    return render_template("shopping_history.html",
                           lists=db.list_shopping_lists(g.db),
                           want=db.list_recipes(g.db, filt="want"))


@app.route("/shopping/new", methods=["GET", "POST"])
def new_shopping_list():
    """Build a list from selected recipes and SAVE it, rather than recomputing a
    view each time. Items are snapshotted so a later recipe edit doesn't rewrite
    a shop you already did."""
    posted = [int(i) for i in
              (request.form.getlist("id") or request.args.getlist("id")) if str(i).isdigit()]
    # Selections now arrive from more than one place on the page (the boxes you can
    # see, plus hidden fields for what you ticked under an earlier search), so the
    # same recipe could be named twice — which would silently double its
    # ingredients on the list. Keep the first mention of each, in the order given.
    ids = list(dict.fromkeys(posted))
    recipes = [r for r in (db.get_recipe(g.db, i) for i in ids) if r]
    if not recipes:
        recipes = [db.get_recipe(g.db, r["id"]) for r in db.list_recipes(g.db, filt="want")]
    if not recipes:
        flash("Pick some recipes first, or star what you want to make.")
        return redirect(url_for("library"))

    built = shopping.build(recipes)
    items = [dict(i, category=aisle, source="recipe")
             for aisle, rows in built["aisles"].items() for i in rows]
    # Anything with no parsed quantities still belongs on the list, verbatim.
    items += [{"name": u["text"], "quantity": "", "category": "other",
               "recipes": [u["recipe"]], "source": "recipe"}
              for u in built["unparsed"]]

    list_id = db.create_shopping_list(g.db, [r["id"] for r in recipes], items)
    return redirect(url_for("shopping_list", list_id=list_id))


@app.route("/shopping/<int:list_id>")
def shopping_list(list_id):
    lst = db.get_shopping_list(g.db, list_id)
    if not lst:
        return redirect(url_for("shopping_history"))
    items = db.shopping_items(g.db, list_id)
    aisles = {}
    for item in items:
        aisles.setdefault(item["category"] or "other", []).append(item)
    ordered = {a: aisles[a] for a in shopping.AISLES if a in aisles}
    ordered.update({a: v for a, v in aisles.items() if a not in ordered})
    recipes = [db.get_recipe(g.db, i) for i in lst["recipe_ids"]]
    # One heading for the page and the export, so the pasted list carries the
    # same name as the screen it came off rather than drifting from it.
    heading = lst["name"] or f"Shopping list {_day(lst['created_at'])}"
    return render_template(
        "shopping.html", lst=lst, aisles=ordered, heading=heading,
        recipes=recipes,
        # Rendered with the page, not fetched on demand: copying has to work
        # standing in a shop, which is exactly where the signal isn't.
        text=shopping.as_text(heading, ordered, [r["title"] for r in recipes if r]),
        total=len(items), bought=sum(1 for i in items if i["done"]),
        ai_ready=ai.available(),
    )


@app.route("/shopping/<int:list_id>/add", methods=["POST"])
def add_to_list(list_id):
    """Anything else you think of, typed free-form. Split into separate items and
    filed by aisle so they sit beside the recipe ingredients, not in a lump."""
    text = (request.form.get("text") or "").strip()
    if text:
        try:
            parsed = convo.parse_extras(text)
        except ai.AIError:
            parsed = []
        if parsed:
            for i in parsed:
                qty = " ".join(p for p in (i.get("qty"), i.get("unit")) if p)
                db.add_shopping_item(g.db, list_id, i.get("item") or text,
                                     quantity=qty, category=i.get("category") or "other")
        else:
            # Parsing failed — never lose what was typed.
            db.add_shopping_item(g.db, list_id, text)
    return redirect(url_for("shopping_list", list_id=list_id))


@app.route("/shopping/item/<int:item_id>/toggle", methods=["POST"])
def toggle_item(item_id):
    """A tick mid-shop must not move the page.

    The redirect below reloads the list, which puts you back at the top -- and
    since items are ordered `done, id`, the thing you just ticked has also moved
    to the bottom of its aisle. Halfway down a long list that means finding your
    place again after every single item, one-handed, in a shop. So the page asks
    for JSON and updates the row where it stands; the redirect stays for a tick
    with JS off, where a whole-page reload is the only thing there is."""
    state = db.toggle_shopping_item(g.db, item_id)
    if _wants_json():
        if not state:
            return jsonify({"error": "gone"}), 404
        return jsonify(dict(done=bool(state["done"]),
                            **db.shopping_progress(g.db, state["list_id"])))
    return redirect(request.referrer or url_for("shopping_history"))


@app.route("/shopping/item/<int:item_id>/delete", methods=["POST"])
def delete_item(item_id):
    gone = db.delete_shopping_item(g.db, item_id)
    if _wants_json():
        if not gone:
            return jsonify({"error": "gone"}), 404
        return jsonify(db.shopping_progress(g.db, gone["list_id"]))
    return redirect(request.referrer or url_for("shopping_history"))


@app.route("/shopping/<int:list_id>/delete", methods=["POST"])
def delete_list(list_id):
    db.delete_shopping_list(g.db, list_id)
    return redirect(url_for("shopping_history"))


@app.route("/recipe/<int:recipe_id>/parse", methods=["POST"])
def parse_ingredients(recipe_id):
    """Structure a hand-typed ingredient list so it can join a shopping list."""
    r = db.get_recipe(g.db, recipe_id)
    if r and r["ingredients"]:
        try:
            db.update_recipe(g.db, recipe_id,
                             ingredients_structured=convo.parse_ingredients(r["ingredients"]))
        except ai.AIError as e:
            flash(f"{r['title']}: {e}")
    return redirect(request.referrer or url_for("shopping_list"))


# ---------------------------------------------------------------- capture

@app.route("/add")
def add():
    return render_template("add.html", source_types=db.SOURCE_TYPES,
                           meals=db.MEAL_TYPES, occasions=db.OCCASIONS)


@app.route("/add/photo", methods=["POST"])
def add_photo():
    """Photograph or scan a page (or a spread) -> extraction -> review screen.

    Photos are stored before the model runs, so a failed extraction doesn't cost
    you the shot — they stay attached to whatever gets saved, and the page photo
    remains a fallback when the transcription is imperfect.

    PDFs are the deliberate exception: read, sent, and dropped, never written to
    disk (see media.read_pdf for why). So a scan gets no such fallback — what the
    review screen shows is all there is."""
    files = [f for f in request.files.getlist("photos") if f and f.filename]
    if not files:
        return redirect(url_for("add"))

    attachments, media_ids = [], []
    for position, upload in enumerate(files):
        if media_mod.is_pdf(upload):
            try:
                attachments.append((media_mod.read_pdf(upload), "application/pdf"))
            except media_mod.UploadError as e:
                flash(str(e))
            continue

        raw = upload.read()
        upload.stream.seek(0)
        try:
            mid = media_mod.save(upload, kind="source_page", position=position, conn=g.db)
        except media_mod.UploadError as e:
            flash(str(e))
            continue
        media_ids.append(mid)
        attachments.append((raw, db.get_media(g.db, mid)["mime_type"]))

    if not attachments:
        return redirect(url_for("add"))
    g.db.commit()          # photos are safe, and the lock is released

    try:
        result = extract.from_photos(attachments)
    except ai.AIError as e:
        flash(str(e))
        return redirect(url_for("add"))

    return render_template("photo_review.html", result=result,
                           payload=json.dumps(result), media_ids=media_ids,
                           media=[db.get_media(g.db, m) for m in media_ids],
                           source_types=db.SOURCE_TYPES)


@app.route("/add/link", methods=["POST"])
def add_link():
    """Paste a recipe URL. Tries the site's own structured data first (free and
    exact) before spending anything on reading the page."""
    url = (request.form.get("url") or "").strip()
    if not url:
        return redirect(url_for("add"))
    try:
        result, how = extract.from_url(url)
    except ai.AIError as e:
        flash(str(e))
        return redirect(url_for("add"))

    result["source_url"] = url
    return render_template("photo_review.html", result=result,
                           payload=json.dumps(result), media_ids=[], media=[],
                           source_types=db.SOURCE_TYPES, how=how, from_url=url)


@app.route("/add/photo/save", methods=["POST"])
def add_photo_save():
    result = json.loads(request.form.get("payload") or "{}")
    form = request.form
    title = (form.get("title") or result.get("title") or "").strip()
    if not title:
        flash("A recipe needs a name.")
        return redirect(url_for("add"))

    recipe_id = db.create_recipe(
        g.db, title=title,
        ingredients=_lines(form.get("ingredients")),
        ingredients_structured=result.get("ingredients_structured", []),
        steps=_lines(form.get("steps")),
        source_type=form.get("source_type") or "book",
        source_name=(form.get("source_name") or "").strip() or None,
        source_detail=(form.get("source_detail") or "").strip() or None,
        source_url=(form.get("source_url") or "").strip() or None,
        servings=(form.get("servings") or "").strip() or None,
        total_time=(form.get("total_time") or "").strip() or None,
        tags=(form.get("tags") or "").strip(),
        notes=(form.get("notes") or "").strip() or None,
        meal_type=(form.get("meal_type") or "").strip() or None,
        occasion=(form.get("occasion") or "").strip() or None,
    )

    # A figure the site published travels with the extraction. Captured as
    # source='site' so the page can say it came from the publisher rather than
    # showing it next to an estimate as though they were the same thing.
    if result.get("calories_per_serving"):
        db.set_calories(g.db, recipe_id,
                        per_serving=result["calories_per_serving"], source="site")
    if result.get("satfat_per_serving") is not None:
        db.set_satfat(g.db, recipe_id,
                      per_serving=result["satfat_per_serving"], source="site")

    # Editing the lists by hand invalidates the parsed quantities, which are
    # index-aligned — better none than mismatched.
    saved = db.get_recipe(g.db, recipe_id)
    if len(saved["ingredients_structured"]) != len(saved["ingredients"]):
        db.update_recipe(g.db, recipe_id, ingredients_structured=[])

    for media_id in [int(i) for i in request.form.getlist("media_id") if i.isdigit()]:
        g.db.execute("UPDATE media SET recipe_id = ? WHERE id = ?", (recipe_id, media_id))

    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/add/manual", methods=["POST"])
def add_manual():
    form = request.form
    title = (form.get("title") or "").strip()
    if not title:
        return redirect(url_for("add"))
    recipe_id = db.create_recipe(
        g.db,
        title=title,
        ingredients=_lines(form.get("ingredients")),
        steps=_lines(form.get("steps")),
        source_type=form.get("source_type") or "original",
        source_name=(form.get("source_name") or "").strip() or None,
        source_detail=(form.get("source_detail") or "").strip() or None,
        source_url=(form.get("source_url") or "").strip() or None,
        servings=(form.get("servings") or "").strip() or None,
        total_time=(form.get("total_time") or "").strip() or None,
        tags=(form.get("tags") or "").strip(),
        meal_type=(form.get("meal_type") or "").strip() or None,
        occasion=(form.get("occasion") or "").strip() or None,
    )
    return redirect(url_for("recipe", recipe_id=recipe_id))


def _lines(text):
    """Textarea -> list, dropping blanks and any leading bullet/number the user typed."""
    import re
    out = []
    for line in (text or "").splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
        if line:
            out.append(line)
    return out


# ---------------------------------------------------------------- recipe

@app.route("/recipe/<int:recipe_id>")
def recipe(recipe_id):
    db.sync_recipe(g.db, recipe_id)      # catch up any confirmed-but-unapplied change
    r = db.get_recipe(g.db, recipe_id)
    if not r:
        return redirect(url_for("library"))
    return render_template(
        "recipe.html",
        recipe=r,
        amendments=db.amendments(g.db, recipe_id),
        suggested=db.list_adjustments(g.db, recipe_id, status="suggested"),
        cooks=db.list_cooks(g.db, recipe_id),
        media=db.list_media(g.db, recipe_id=recipe_id),
        open_cook=db.open_cook_for(g.db, recipe_id),
        parent=db.get_recipe(g.db, r["parent_recipe_id"]) if r["parent_recipe_id"] else None,
        variations=db.variations_of(g.db, recipe_id),
        kinds=db.ADJUSTMENT_KINDS,
        meals=db.MEAL_TYPES, occasions=db.OCCASIONS,
        share_targets=share.targets(),
    )


@app.route("/recipe/<int:recipe_id>/share", methods=["POST"])
def share_recipe(recipe_id):
    """Send one recipe to one other person's instance. Explicit, one direction."""
    r = db.get_recipe(g.db, recipe_id)
    if not r:
        return redirect(url_for("library"))
    try:
        who = share.send(r, (request.form.get("to") or "").strip())
        flash(f"Sent “{r['title']}” to {who}.")
    except share.ShareError as e:
        flash(str(e))
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/share/receive", methods=["POST"])
def share_receive():
    """Accept a recipe from another instance on this machine.

    THIS IS THE ONE ENDPOINT THAT BYPASSES THE SESSION COOKIE (it is in
    OPEN_ENDPOINTS), because a server-to-server POST has no browser session. It
    is therefore the app's most sensitive surface, and is guarded three ways:
    a constant-time shared-secret check, an nginx rule refusing /share/ from
    outside the machine, and share.receive() reading the payload through an
    explicit allowlist so it can only ever become recipe content.
    """
    if not share.authorised(request.headers.get("X-Share-Secret")):
        return jsonify({"error": "forbidden"}), 403
    body = request.get_json(silent=True) or {}
    if not share.may_accept_from(body.get("from")):
        # Hub and spokes, not a mesh: a spoke only accepts from the hub.
        return jsonify({"error": "not shared with this copy"}), 403
    try:
        recipe_id = share.receive(g.db, body)
        g.db.commit()
    except share.ShareError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"ok": True, "recipe_id": recipe_id})


@app.route("/recipe/<int:recipe_id>/edit", methods=["GET", "POST"])
def edit_recipe(recipe_id):
    """Fix the recipe by hand.

    Transcription is good, not perfect, and until now the review screen was the
    only chance to correct it — after saving, a misread quantity was permanent
    unless you forked. The lists are edited as plain text, one item per line,
    the same shape the review screen uses.

    `ingredients_structured` is the thing to be careful with: it is index-aligned
    with `ingredients`, so any hand edit invalidates it and a stale one would put
    the wrong quantity on a shopping list. Re-parsed below when the ingredients
    actually change, and dropped rather than left mismatched if that fails.
    """
    r = db.get_recipe(g.db, recipe_id)
    if not r:
        return redirect(url_for("library"))

    if request.method == "GET":
        return render_template("edit.html", recipe=r)

    form = request.form
    title = (form.get("title") or "").strip()
    if not title:
        flash("A recipe needs a name.")
        return render_template("edit.html", recipe=r)

    ingredients = _lines(form.get("ingredients"))
    changed = ingredients != list(r["ingredients"])

    db.update_recipe(
        g.db, recipe_id, title=title,
        ingredients=ingredients,
        steps=_lines(form.get("steps")),
        servings=(form.get("servings") or "").strip() or None,
        total_time=(form.get("total_time") or "").strip() or None,
        tags=(form.get("tags") or "").strip(),
        notes=(form.get("notes") or "").strip() or None,
    )

    # Only spend a model call when the ingredients actually moved — editing a
    # step or fixing a typo in the title shouldn't cost anything.
    if changed:
        structured = []
        if ingredients:
            try:
                structured = convo.parse_ingredients(ingredients)
            except ai.AIError:
                pass          # shopping aggregation waits for the Parse button
        if len(structured) != len(ingredients):
            structured = []
        db.update_recipe(g.db, recipe_id, ingredients_structured=structured)

    g.db.commit()
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/recipe/<int:recipe_id>/calories", methods=["POST"])
def estimate_calories(recipe_id):
    """Work out calories for one recipe and store them.

    Called by the page after it has rendered, never during — an estimate is a
    model call, and blocking the recipe view on one would undo the work that made
    these pages load in milliseconds. The page shows whatever it already has
    (marked stale if the ingredients moved on) and updates in place."""
    r = db.get_recipe(g.db, recipe_id)
    if not r:
        return Response(json.dumps({"error": "no such recipe"}),
                        status=404, mimetype="application/json")
    # A figure typed by hand outranks any estimate and is never replaced by one.
    # The template already withholds the estimate URL for these, but a page
    # rendered before that fix — or any stray POST — must not overwrite it
    # either: this is the guarantee, not the markup.
    if r.get("calories_source") == "manual":
        return Response(json.dumps({
            "per_serving": r.get("calories_per_serving"),
            "total": r.get("calories_total"), "source": "manual",
            "notes": "", "confident": True,
        }), mimetype="application/json")
    try:
        out = calories.estimate(r)
    except ai.AIError as e:
        return Response(json.dumps({"error": str(e)}), status=200,
                        mimetype="application/json")
    db.set_calories(g.db, recipe_id, total=out["total"],
                    per_serving=out["per_serving"], source="estimated")
    if out["servings"] and not r.get("servings_count"):
        # The estimate had to assume a yield; record it so the figure and the
        # serving count on the page can't disagree.
        db.update_recipe(g.db, recipe_id, servings=r.get("servings") or f"{out['servings']}")
        g.db.execute("UPDATE recipes SET servings_count = ? WHERE id = ?",
                     (out["servings"], recipe_id))
    g.db.commit()
    return Response(json.dumps({
        "per_serving": out["per_serving"], "total": out["total"],
        "servings": out["servings"], "source": "estimated",
        "notes": out["notes"], "confident": out["confident"],
    }), mimetype="application/json")


@app.route("/recipe/<int:recipe_id>/calories/set", methods=["POST"])
def set_calories_manual(recipe_id):
    """Type in the real number. Beats every estimate and never goes stale on its
    own — if he's weighed it or read it off a packet, that's the truth."""
    raw = (request.form.get("per_serving") or "").strip()
    if raw.isdigit() and 0 < int(raw) <= 5000:
        db.set_calories(g.db, recipe_id, per_serving=int(raw), source="manual")
    elif not raw:
        g.db.execute(
            """UPDATE recipes SET calories_total = NULL, calories_per_serving = NULL,
                                  calories_source = NULL, calories_stale = 0
               WHERE id = ?""", (recipe_id,))
    g.db.commit()
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/recipe/<int:recipe_id>/satfat", methods=["POST"])
def estimate_satfat(recipe_id):
    """Work out saturated fat for one recipe and store it. Called by the page
    after render, like the calorie estimate, and never replaces a figure typed
    by hand."""
    r = db.get_recipe(g.db, recipe_id)
    if not r:
        return Response(json.dumps({"error": "no such recipe"}),
                        status=404, mimetype="application/json")
    if r.get("satfat_source") == "manual":
        return Response(json.dumps({
            "per_serving": r.get("satfat_per_serving"), "source": "manual",
            "notes": "", "confident": True}), mimetype="application/json")
    try:
        out = satfat.estimate(r)
    except ai.AIError as e:
        return Response(json.dumps({"error": str(e)}), status=200,
                        mimetype="application/json")
    db.set_satfat(g.db, recipe_id, total=out["total"], servings=out["servings"],
                  source="estimated", notes=out["notes"])
    g.db.commit()
    per = db.get_recipe(g.db, recipe_id)["satfat_per_serving"]
    return Response(json.dumps({
        "per_serving": per, "source": "estimated", "notes": out["notes"],
        "confident": out["confident"],
        "high": per is not None and per >= satfat.HIGH_PER_SERVING_G,
        "share": round(100 * per / satfat.DAILY_TARGET_G) if per is not None else None,
        "daily": satfat.DAILY_TARGET_G,
    }), mimetype="application/json")


@app.route("/recipe/<int:recipe_id>/satfat/set", methods=["POST"])
def set_satfat_manual(recipe_id):
    """Type in the real number (grams per serving), e.g. read off a label.
    Beats every estimate. Empty clears it."""
    raw = (request.form.get("per_serving") or "").strip()
    try:
        value = float(raw) if raw else None
    except ValueError:
        value = -1
    if value is not None and 0 <= value <= 150:
        db.set_satfat(g.db, recipe_id, per_serving=value, source="manual")
    elif value is None:
        db.clear_satfat(g.db, recipe_id)
    g.db.commit()
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/recipe/<int:recipe_id>/categorize", methods=["POST"])
def categorize_recipe(recipe_id):
    """Re-file a dish under a different tab.

    The library is navigated by KIND OF DISH now, and the filing was a model's
    pass over 150 recipes — this is how a wrong guess gets corrected."""
    meal = request.form.get("meal_type") or None
    if meal and meal not in db.MEAL_LABELS:
        meal = None
    db.update_recipe(g.db, recipe_id, meal_type=meal,
                     veggie_meal=1 if request.form.get("veggie_meal") else 0)
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/recipe/<int:recipe_id>/fork", methods=["POST"])
def fork_recipe(recipe_id):
    """Branch a recipe into a variation — chicken soup becomes spicy chicken soup.

    The copy takes the ingredients and steps, and the CONFIRMED adjustments come
    across too (they're what you actually learned about making this thing). Cook
    history does not: those cooks happened to the original, and claiming them for
    the variation would be a lie the ratings then rest on."""
    original = db.get_recipe(g.db, recipe_id)
    if not original:
        return redirect(url_for("library"))

    title = (request.form.get("title") or "").strip() or f"{original['title']} (variation)"
    new_id = db.create_recipe(
        g.db, title=title,
        ingredients=original["ingredients"],
        ingredients_structured=original["ingredients_structured"],
        steps=original["steps"],
        source_type=original["source_type"], source_name=original["source_name"],
        source_detail=original["source_detail"], source_url=original["source_url"],
        servings=original["servings"], total_time=original["total_time"],
        tags=", ".join(original["tags"]), notes=original["notes"],
        parent_recipe_id=recipe_id, want_to_make=1,
    )
    for adj in db.list_adjustments(g.db, recipe_id, status="confirmed"):
        db.add_adjustment(g.db, new_id, adj["text"], kind=adj["kind"],
                          status="confirmed", source="manual")
    return redirect(url_for("recipe", recipe_id=new_id))


@app.route("/recipe/<int:recipe_id>/delete", methods=["POST"])
def delete_recipe(recipe_id):
    db.delete_recipe(g.db, recipe_id)
    return redirect(url_for("library"))


@app.route("/recipe/<int:recipe_id>/adjustment", methods=["POST"])
def add_adjustment(recipe_id):
    """Manual adjustment entry — the counterpart to Claude logging them for you."""
    step_index = media_mod.as_int(request.form.get("step_index"))
    revision = (request.form.get("step_revision") or "").strip()
    change = None
    removes = (request.form.get("removes") or "").strip()
    adds = (request.form.get("adds_item") or "").strip()
    if removes or adds:
        change = {}
        if removes:
            change["removes"] = removes
        if adds:
            change["adds"] = {"item": adds,
                              "qty": (request.form.get("adds_qty") or "").strip(),
                              "unit": (request.form.get("adds_unit") or "").strip(),
                              "category": (request.form.get("adds_category") or "other")}
    text = request.form.get("text", "")

    # Prose with none of the structured fields filled in is the common case —
    # people describe the change rather than decomposing it. apply_adjustment
    # needs structure and silently does nothing without it, so read the prose
    # into concrete edits first. One entry per ingredient, because a single
    # ingredient_change holds exactly one addition: "carrots and celery" is two.
    if not change and not revision and text.strip():
        recipe = db.get_recipe(g.db, recipe_id)
        try:
            read = convo.structure_adjustment(recipe, text)
        except ai.AIError:
            read = {"understood": False, "changes": []}
        changes = read["changes"]
        if changes or read["understood"]:
            applied = already = 0
            for c in changes:
                idx = c.get("step_index") or 0
                cid = db.add_adjustment(
                    g.db, recipe_id,
                    text=c.get("text") or text,
                    kind=c.get("kind") or "technique",
                    ingredient_change=cook_ai._ingredient_change(c),
                    step_index=idx or None,
                    step_revision=(c.get("step_revision") or "").strip() or None,
                    status="confirmed",
                )
                if not cid:
                    continue
                if db.apply_adjustment(g.db, cid):
                    applied += 1
                else:
                    # add_adjustment folds near-duplicates onto the existing row,
                    # so asking twice lands on one already applied. That is a
                    # no-op, not a failure — saying "couldn't work it out" here
                    # would be the same misleading message in a new disguise.
                    prior = g.db.execute(
                        "SELECT applied_at FROM adjustments WHERE id = ?", (cid,)).fetchone()
                    if prior and prior["applied_at"]:
                        already += 1
            g.db.commit()
            if applied:
                flash(f"Updated the recipe — {applied} change{'' if applied == 1 else 's'} applied.")
            elif already:
                flash("That change is already in the recipe.")
            else:
                flash("Nothing to change — the recipe already reads that way.")
            return redirect(url_for("recipe", recipe_id=recipe_id))

    adj_id = db.add_adjustment(
        g.db, recipe_id,
        text=text,
        kind=request.form.get("kind") or "technique",
        ingredient_change=change,
        step_index=step_index if revision else None,
        step_revision=revision or None,
    )
    # apply_adjustment returns False when the adjustment carried no structured
    # change. Its docstring is explicit that the caller must surface that —
    # ignoring it here is what let a confirmed change report success and leave
    # the recipe untouched.
    if adj_id and not db.apply_adjustment(g.db, adj_id):
        flash("Saved as a note — the recipe itself wasn't changed. "
              "Use the ingredient or step fields to amend it.")
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/adjustment/<int:adjustment_id>/delete", methods=["POST"])
def delete_adjustment(adjustment_id):
    recipe_id = request.form.get("recipe_id")
    db.revert_adjustment(g.db, adjustment_id)   # put the old text back first
    db.delete_adjustment(g.db, adjustment_id)
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/adjustment/<int:adjustment_id>/<any(confirm,reject):action>", methods=["POST"])
def judge_adjustment(adjustment_id, action):
    """Promote or discard a model-suggested adjustment. Nothing inferred reaches
    'how I make it now' without passing through here."""
    if action == "confirm":
        db.set_adjustment_status(g.db, adjustment_id, "confirmed")
        db.apply_adjustment(g.db, adjustment_id)      # rewrites the recipe text
    else:
        db.revert_adjustment(g.db, adjustment_id)     # no-op if never applied
        db.set_adjustment_status(g.db, adjustment_id, "rejected")
    return redirect(request.referrer or url_for("library"))


# ---------------------------------------------------------------- import

@app.route("/import")
def import_page():
    return render_template("import.html", ai_ready=ai.available(),
                           recipes=db.list_recipes(g.db))


@app.route("/import/extract", methods=["POST"])
def import_extract():
    """Paste -> structured result -> review screen. Nothing is saved yet; the
    raw text is archived immediately so a bad extraction can be redone later
    without needing the original conversation again."""
    raw = (request.form.get("raw") or "").strip()
    if not raw:
        return redirect(url_for("import_page"))

    import_id = db.add_import(g.db, raw)
    g.db.commit()          # let go of the write lock before a 30s model call
    try:
        result = convo.extract(raw)
    except ai.AIError as e:
        flash(str(e))
        return render_template("import.html", ai_ready=ai.available(),
                               recipes=db.list_recipes(g.db), raw=raw)

    return render_template(
        "import_review.html",
        result=result, raw=raw, import_id=import_id,
        payload=json.dumps(result),
        recipes=db.list_recipes(g.db),
    )


@app.route("/import/save", methods=["POST"])
def import_save():
    """Create whichever recipes were ticked, and file the lessons against them.

    Everything a model inferred lands as status='suggested' — including lessons
    attached to an existing recipe. Confirming happens on the recipe page or at
    the end of a cook, never here."""
    result = json.loads(request.form.get("payload") or "{}")
    keep_recipes = {int(i) for i in request.form.getlist("recipe")}
    keep_adj = {int(i) for i in request.form.getlist("adjustment")}
    attach_to = media_mod.as_int(request.form.get("attach_to"))

    created, by_title = [], {}
    for idx, r in enumerate(result.get("recipes", [])):
        if idx not in keep_recipes:
            continue
        title = (request.form.get(f"title_{idx}") or r.get("title") or "").strip()
        if not title:
            continue
        rid = db.create_recipe(
            g.db, title=title,
            ingredients=r.get("ingredients", []),
            ingredients_structured=r.get("ingredients_structured", []),
            steps=r.get("steps", []),
            servings=r.get("servings") or None,
            total_time=r.get("total_time") or None,
            tags=", ".join(r.get("tags", [])),
            notes=r.get("notes") or None,
            source_type="original",          # composed by you, with help
            source_name="Planned with Claude",
            want_to_make=1,                  # you just decided to make it
        )
        created.append(rid)
        by_title[title.lower()] = rid

    # File each kept lesson against the dish it names, the recipe just created,
    # or whatever the user picked to attach to.
    for idx, a in enumerate(result.get("adjustments", [])):
        if idx not in keep_adj:
            continue
        target = by_title.get((a.get("dish") or "").strip().lower())
        if target is None:
            target = created[0] if len(created) == 1 else attach_to
        if target is None:
            continue
        db.add_adjustment(g.db, target, a.get("text", ""),
                          kind=a.get("kind") or "technique",
                          status="suggested", source="conversation_import")

    # Point the archived transcript at a recipe so provenance is traceable. The id
    # rides along in the form rather than being guessed at with MAX(id), which
    # would attach the wrong transcript if you extracted twice before saving.
    import_id = media_mod.as_int(request.form.get("import_id"))
    target = created[0] if created else attach_to
    if import_id and target:
        g.db.execute("UPDATE imports SET recipe_id = ? WHERE id = ?", (target, import_id))

    if len(created) == 1:
        return redirect(url_for("recipe", recipe_id=created[0]))
    if attach_to and not created:
        return redirect(url_for("recipe", recipe_id=attach_to))
    flash(f"Added {len(created)} recipes from that conversation.")
    return redirect(url_for("library"))


# ---------------------------------------------------------------- cooking

@app.route("/recipe/<int:recipe_id>/cook", methods=["POST"])
def start_cook(recipe_id):
    """Resume an unfinished cook rather than starting a second one — putting the
    phone down mid-recipe shouldn't fork the record."""
    existing = db.open_cook_for(g.db, recipe_id)
    cook_id = existing["id"] if existing else db.start_cook(g.db, recipe_id)
    return redirect(url_for("cook", cook_id=cook_id))


@app.route("/cook/<int:cook_id>")
def cook(cook_id):
    c = db.get_cook(g.db, cook_id)
    if not c:
        return redirect(url_for("library"))
    db.sync_recipe(g.db, c["recipe_id"])   # the recipe you cook from is current
    return render_template(
        "cook.html",
        cook=c,
        recipe=db.get_recipe(g.db, c["recipe_id"]),
        adjustments=db.list_adjustments(g.db, c["recipe_id"], status="confirmed"),
        messages=db.list_messages(g.db, cook_id),
        media=db.list_media(g.db, cook_id=cook_id),
        kinds=db.ADJUSTMENT_KINDS,
        ai_ready=ai.available(),
    )


@app.route("/cook/<int:cook_id>/ask", methods=["POST"])
def cook_ask(cook_id):
    """One box for both asking and noting.

    Whatever you type is recorded against this cook no matter what. If a key is
    configured you also get an answer; if the call fails, or there's no key, the
    note still stands. That ordering is deliberate — losing a note because an API
    was down would be the worst failure this app could have."""
    c = db.get_cook(g.db, cook_id)
    if not c:
        return redirect(url_for("library"))

    text = (request.form.get("text") or "").strip()
    upload = request.files.get("photo")
    media_id = image_path = None

    if upload and upload.filename:
        try:
            media_id = media_mod.save(
                upload, kind="progress", recipe_id=c["recipe_id"], cook_id=cook_id,
                width=media_mod.as_int(request.form.get("width")),
                height=media_mod.as_int(request.form.get("height")),
                conn=g.db)
            image_path = os.path.join(db.MEDIA, db.get_media(g.db, media_id)["storage_key"])
        except media_mod.UploadError as e:
            flash(str(e))

    if not text and not media_id:
        return redirect(url_for("cook", cook_id=cook_id))

    if not text:
        text = "What do you make of this?"

    db.add_message(g.db, cook_id, "user", text, media_id=media_id)

    # An explicit tick means you decided — that goes straight in as confirmed.
    if request.form.get("as_adjustment"):
        db.add_adjustment(g.db, c["recipe_id"], text,
                          kind=request.form.get("kind") or "technique",
                          cook_id=cook_id, status="confirmed", source="manual")

    g.db.commit()          # the note is safe before anything can fail

    try:
        answer, _ = cook_ai.ask(g.db, cook_id, text, image_path=image_path)
        if answer:
            db.add_message(g.db, cook_id, "assistant", answer)
    except ai.AIError as e:
        flash(str(e))

    return redirect(url_for("cook", cook_id=cook_id))


@app.route("/cook/<int:cook_id>/discard", methods=["POST"])
def discard_cook(cook_id):
    """Walk away from a cook without rating it.

    Finishing used to be the only way off the cook screen, which meant a session
    started by mistake had to be given a verdict it never earned."""
    c = db.get_cook(g.db, cook_id)
    if not c:
        return redirect(url_for("library"))
    recipe_id = c["recipe_id"]
    outcome = db.discard_cook(g.db, cook_id)
    g.db.commit()
    if outcome == "abandoned":
        flash("Cook discarded. Your notes from it are kept in the history.")
    return redirect(url_for("recipe", recipe_id=recipe_id))


@app.route("/cook/<int:cook_id>/ask-stream", methods=["POST"])
def cook_ask_stream(cook_id):
    """The same turn as `cook_ask`, streamed.

    The chat used to be a form POST that re-rendered the whole cook page, so
    asking a question meant a dead screen for as long as the model took and a
    scroll position lost at the end of it — the worst possible shape for the one
    feature you use with your hands covered in oil. The work is identical; only
    the delivery changed. The plain form is still there and still correct, so
    this failing or JS being off costs nothing.
    """
    c = db.get_cook(g.db, cook_id)
    if not c:
        return Response("no such cook", status=404)

    text = (request.form.get("text") or "").strip()
    upload = request.files.get("photo")
    media_id = image_path = None

    if upload and upload.filename:
        try:
            media_id = media_mod.save(
                upload, kind="progress", recipe_id=c["recipe_id"], cook_id=cook_id,
                width=media_mod.as_int(request.form.get("width")),
                height=media_mod.as_int(request.form.get("height")),
                conn=g.db)
            image_path = os.path.join(db.MEDIA, db.get_media(g.db, media_id)["storage_key"])
        except media_mod.UploadError as e:
            return Response(_sse({"type": "error", "message": str(e)}),
                            mimetype="text/event-stream")

    if not text and not media_id:
        return Response(_sse({"type": "done", "saved": 0}), mimetype="text/event-stream")

    if not text:
        text = "What do you make of this?"

    db.add_message(g.db, cook_id, "user", text, media_id=media_id)
    if request.form.get("as_adjustment"):
        db.add_adjustment(g.db, c["recipe_id"], text,
                          kind=request.form.get("kind") or "technique",
                          cook_id=cook_id, status="confirmed", source="manual")
    g.db.commit()          # the note is safe before anything can fail

    def events():
        # A connection of its own, NOT g.db: teardown_request closes that one as
        # soon as the view returns the response, which is before a single token
        # of a streamed body has been generated.
        conn = db.connect()
        answer, saved = "", 0
        try:
            for kind, payload in cook_ai.ask_events(conn, cook_id, text,
                                                    image_path=image_path):
                if kind == "text":
                    answer += payload
                    yield _sse({"type": "text", "delta": payload})
                elif kind == "status":
                    yield _sse({"type": "status", "message": payload})
                elif kind == "done":
                    answer, saved = payload
            if answer:
                db.add_message(conn, cook_id, "assistant", answer)
            conn.commit()
            # An adjustment may have rewritten the ingredients behind the page,
            # so tell the client the panel it is showing is now stale.
            yield _sse({"type": "done", "saved": saved})
        except ai.AIError as e:
            conn.commit()          # whatever the tool loop already saved stands
            yield _sse({"type": "error", "message": str(e)})
        finally:
            conn.close()

    return Response(stream_with_context(events()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "X-Accel-Buffering": "no"})   # nginx must not buffer


@app.route("/cook/<int:cook_id>/photo", methods=["POST"])
def cook_photo(cook_id):
    c = db.get_cook(g.db, cook_id)
    if not c:
        return redirect(url_for("library"))
    try:
        media_mod.save(
            request.files.get("photo"),
            kind=request.form.get("kind") or "progress",
            recipe_id=c["recipe_id"], cook_id=cook_id,
            caption=(request.form.get("caption") or "").strip() or None,
            width=media_mod.as_int(request.form.get("width")),
            height=media_mod.as_int(request.form.get("height")),
            conn=g.db,
        )
    except media_mod.UploadError as e:
        flash(str(e))
    return redirect(url_for("cook", cook_id=cook_id))


@app.route("/cook/<int:cook_id>/finish", methods=["GET", "POST"])
def finish_cook(cook_id):
    c = db.get_cook(g.db, cook_id)
    if not c:
        return redirect(url_for("library"))

    if request.method == "GET":
        return render_template(
            "finish.html", cook=c,
            recipe=db.get_recipe(g.db, c["recipe_id"]),
            pending=db.pending_adjustments(g.db, cook_id),
            media=db.list_media(g.db, cook_id=cook_id),
        )

    # Judge any suggestions raised during the cook before closing it out. Nothing
    # a model inferred becomes "how I make it now" without passing through here.
    keep = set(request.form.getlist("keep"))
    for adj in db.pending_adjustments(g.db, cook_id):
        if str(adj["id"]) in keep:
            db.set_adjustment_status(g.db, adj["id"], "confirmed")
            db.apply_adjustment(g.db, adj["id"])     # confirming means applying
        else:
            db.set_adjustment_status(g.db, adj["id"], "rejected")

    db.finish_cook(
        g.db, cook_id,
        rating=media_mod.as_int(request.form.get("rating")),
        verdict=(request.form.get("verdict") or "").strip() or None,
        notes=(request.form.get("notes") or "").strip() or None,
    )
    # Cooking it is having it for dinner that night (see db.dinner_from_cook).
    db.dinner_from_cook(g.db, cook_id)
    return redirect(url_for("recipe", recipe_id=c["recipe_id"]))


@app.route("/media/<int:media_id>/delete", methods=["POST"])
def delete_media(media_id):
    media_mod.delete(g.db, media_id)
    return redirect(request.referrer or url_for("library"))


if __name__ == "__main__":
    db.init()
    # Locally, 0.0.0.0 so the phone can reach it over Wi-Fi while cooking.
    # Behind nginx, HOST=127.0.0.1 keeps the app off the public interface —
    # only the reverse proxy can reach it, and TLS terminates there.
    app.run(host=os.environ.get("HOST", "0.0.0.0"),
            port=int(os.environ.get("PORT", "5002")),
            debug=os.environ.get("DEBUG", "").lower() in ("1", "true"))
