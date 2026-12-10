r"""Demo mode for a Flask app: a banner on every page and a fence around the
parts that would reach real services.

    import demo
    demo.install(app, blocked=[r"/sync", r"/api/hunt/\d+/send"], setup_url="https://github.com/...")

`blocked` holds regular expressions matched against the whole path.

Does nothing unless the environment has DEMO_MODE=1, so the same code runs
as the real app. In demo mode:
  * every HTML page gets a slim banner saying it is a demo with made-up data;
  * a POST to a blocked path gets a friendly "not in the demo" page instead
    of running (GETs still show the screen);
  * ANTHROPIC_API_KEY is removed from the environment, so the app's own
    "AI is off" handling takes over and no visitor can spend real money.
The data itself resets nightly (see deploy/), so visitors can click freely.
"""
import os
import re

from flask import jsonify, request

ENABLED = os.environ.get("DEMO_MODE", "").lower() in ("1", "true", "yes")

BANNER = (
    '<div id="demo-banner" style="position:sticky;top:0;z-index:9999;'
    'background:#1f2937;color:#f9fafb;font:500 13px/1.4 -apple-system,system-ui,sans-serif;'
    'padding:7px 12px;text-align:center">'
    'Demo · made-up data, resets nightly · AI features are off'
    '{links}</div>'
)

NOT_IN_DEMO = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Not in the demo</title>
<body style="font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1.25rem">
<h1 style="font-size:1.3rem">That part isn't in the demo</h1>
<p>{what}</p>
<p><a href="javascript:history.back()">← Back</a>{setup}</p>
</body>"""


def install(app, blocked=(), blocked_message="It connects to a real account or service, "
            "so it's switched off here.", home_url=None, setup_url=None):
    if not ENABLED:
        return
    os.environ.pop("ANTHROPIC_API_KEY", None)
    # Never serve a public demo with Flask's debugger: it runs code for anyone.
    _run = app.run
    app.run = lambda *a, **k: _run(*a, **{**k, "debug": False})

    links = ""
    if home_url:
        links += f' · <a href="{home_url}" style="color:#93c5fd">All apps</a>'
    if setup_url:
        links += f' · <a href="{setup_url}" style="color:#93c5fd">Build your own</a>'
    banner = BANNER.format(links=links)
    setup = f' · <a href="{setup_url}">Build your own copy</a>' if setup_url else ""

    @app.before_request
    def _fence():
        if request.method != "GET" and any(re.fullmatch(p, request.path) for p in blocked):
            if request.path.startswith("/api/") or request.is_json:
                msg = "Not in the demo: " + blocked_message
                return jsonify(ok=False, message=msg, error=msg), 403
            return NOT_IN_DEMO.format(what=blocked_message, setup=setup), 403

    @app.after_request
    def _banner(resp):
        if resp.mimetype == "text/html" and resp.status_code < 400:
            # Pages sent straight from a file (send_from_directory) stream by
            # default; read them in so the banner can go in too.
            resp.direct_passthrough = False
            body = resp.get_data(as_text=True)
            i = body.find("<body")
            if i != -1:
                j = body.find(">", i) + 1
                resp.set_data(body[:j] + banner + body[j:])
        return resp

    app.config["DEMO_MODE"] = True
