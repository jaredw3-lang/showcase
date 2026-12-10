"""Send one recipe to another person's instance.

The libraries are deliberately separate processes with separate SQLite files —
that is what makes recipes crossing between them physically impossible rather
than one missing `WHERE owner = ?` away. This module is the ONE sanctioned
crossing, and it is built to keep that property true:

  * one recipe, one direction, one human click — never a sync, never automatic
  * only recipe CONTENT travels. Cook history, ratings and adjustments stay put:
    they are the record of one person's cooking, not part of the dish.
  * the receiving copy is independent from the moment it lands. Editing it there
    changes nothing here, and vice versa.

TARGETS ARE DISCOVERED, NOT CONFIGURED PER-INSTANCE. A registry file lists every
instance by name and port; each instance works out which entry is itself from
its own PORT. Adding a person means appending one entry to one file, not
editing everyone's .env — the same reasoning as deploy-recipes.sh discovering
instances rather than listing them.

WHO MAY SHARE WITH WHOM IS AN EXPLICIT SET OF PAIRS, not a mesh. Everyone is
paired with the `"hub": true` entry automatically — that is the common case and
means a newly provisioned instance works without editing anything. Any other
pairing is one line in the registry's `sharing` list:

    "sharing": [["Rob", "Craig"]]

A pair is SYMMETRIC: one line grants both directions, so the two halves can't
drift apart the way two separate allow-lists would. The owner wanted their parents and
Jake connected only to him, but Rob and Craig connected to each other too.

Enforced on BOTH sides: an instance offers only its own pairs as targets, and
its receive endpoint refuses anything from outside them. Hiding it in the UI
alone would leave the path open to whatever asked.

Only a port is stored, never a URL, so a target can only ever be another process
on this machine's loopback interface. There is no configuration that makes this
reach the public internet.
"""
import hmac
import json
import os
import urllib.error
import urllib.request

import db

TIMEOUT = 10

# Read at CALL time, never at import time. app.py calls load_dotenv() after its
# imports, so a module-level os.environ.get here would capture an empty secret
# unless some earlier import happened to have loaded the .env first — which is
# exactly what ai.py does today, by luck rather than design. Reordering the
# imports would then disable sharing silently: no error, just a button that
# stops appearing. Reading lazily removes the ordering dependency entirely.
def _registry_path():
    return os.environ.get("SHARE_REGISTRY", os.path.expanduser("~/recipe-instances.json"))


def _secret():
    return os.environ.get("SHARE_SECRET", "")

# What crosses. Everything here is a property of the DISH; anything that is a
# property of a person's cooking (cooks, ratings, adjustments, media) is not.
FIELDS = ("title", "ingredients", "ingredients_structured", "steps", "servings",
          "total_time", "tags", "notes", "source_type", "source_name",
          "source_detail", "source_url", "meal_type", "occasion")


class ShareError(RuntimeError):
    """Something went wrong sharing. The message is safe to show the user."""


def enabled():
    return bool(_secret()) and os.path.exists(_registry_path())


def _document():
    """The whole registry file: instances plus any extra `sharing` pairs."""
    try:
        with open(_registry_path()) as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _registry():
    return _document().get("instances", [])


def _own_port():
    return str(os.environ.get("PORT", "5002"))


def me():
    """This instance's entry in the registry, or None if it isn't listed."""
    for entry in _registry():
        if str(entry.get("port")) == _own_port():
            return entry
    return None


def hub():
    """The entry marked `"hub": true`, or None. Everyone is paired with it."""
    for entry in _registry():
        if entry.get("hub"):
            return entry
    return None


def is_hub():
    me_ = me()
    return bool(me_ and me_.get("hub"))


def _pairs():
    """Every allowed pairing, as a set of frozensets of names.

    Stored as unordered pairs on purpose: sharing is mutually agreed, and two
    directional allow-lists are two things that can disagree.
    """
    reg = _document()
    names = {e.get("name") for e in reg.get("instances", [])}
    centre = hub()
    pairs = set()
    if centre:
        for entry in reg.get("instances", []):
            if entry.get("name") != centre.get("name"):
                pairs.add(frozenset({centre["name"], entry.get("name")}))
    for pair in reg.get("sharing") or []:
        if isinstance(pair, list) and len(pair) == 2 and set(pair) <= names:
            pairs.add(frozenset(pair))
    return pairs


def targets():
    """Who this instance may send to. Empty when sharing isn't configured, which
    keeps the button hidden on a laptop rather than erroring."""
    if not enabled():
        return []
    me_ = me()
    if not me_:
        return []
    allowed = _pairs()
    return [e for e in _registry()
            if str(e.get("port")) != _own_port()
            and frozenset({me_.get("name"), e.get("name")}) in allowed]


def may_accept_from(sender_name):
    """Whether an incoming recipe is allowed by the configured pairings.

    All instances are the same operator on the same machine, so `sender_name` is
    a claim rather than proof — this is who shares with whom, not a security
    boundary. The secret and the nginx rule are what keep strangers out.
    """
    me_ = me()
    if not me_ or not sender_name:
        return False
    return frozenset({me_.get("name"), sender_name}) in _pairs()


def _target(name):
    for entry in targets():
        if entry.get("name") == name:
            return entry
    raise ShareError("No such person to share with.")


def payload(recipe):
    """Recipe row -> the JSON body that travels."""
    body = {k: recipe.get(k) for k in FIELDS}
    # tags come back from db._recipe as a list; create_recipe wants the string.
    if isinstance(body.get("tags"), list):
        body["tags"] = ", ".join(body["tags"])
    if recipe.get("calories_per_serving"):
        body["calories_per_serving"] = recipe["calories_per_serving"]
        body["calories_source"] = recipe.get("calories_source")
    # Only a figure that is a fact travels; an estimate is redone on arrival.
    if recipe.get("satfat_per_serving") is not None and \
            recipe.get("satfat_source") in ("site", "manual"):
        body["satfat_per_serving"] = recipe["satfat_per_serving"]
        body["satfat_source"] = recipe["satfat_source"]
    sender = me()
    body["from"] = (sender or {}).get("name") or "Someone else"
    return body


def send(recipe, to_name):
    """POST the recipe to another instance. Returns the recipient's display name."""
    if not enabled():
        raise ShareError("Sharing isn't set up on this install.")
    entry = _target(to_name)
    data = json.dumps(payload(recipe)).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{entry['port']}/share/receive",
        data=data, method="POST",
        headers={"Content-Type": "application/json", "X-Share-Secret": _secret()},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise ShareError(
                f"{to_name}'s copy rejected the transfer — the two installs "
                "don't share the same SHARE_SECRET."
            ) from e
        raise ShareError(f"{to_name}'s copy returned {e.code}.") from e
    except Exception as e:
        raise ShareError(
            f"Couldn't reach {to_name}'s copy ({type(e).__name__}). It may be "
            "restarting — try again in a moment."
        ) from e
    return entry.get("name") or to_name


def authorised(supplied):
    """Constant-time secret check, so it can't be guessed a byte at a time."""
    secret = _secret()
    return bool(secret) and hmac.compare_digest(supplied or "", secret)


def receive(conn, body):
    """Create a recipe from an incoming payload. Returns the new recipe id.

    Everything is read through an explicit allowlist — the payload can only ever
    become recipe content, never anything else, even if the secret leaked.
    """
    if not isinstance(body, dict):
        raise ShareError("Malformed payload.")
    title = (body.get("title") or "").strip()
    if not title:
        raise ShareError("A shared recipe needs a name.")

    def text(key):
        value = body.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    def items(key):
        value = body.get(key)
        return [v for v in value if isinstance(v, str) and v.strip()] \
            if isinstance(value, list) else []

    ingredients = items("ingredients")
    structured = body.get("ingredients_structured")
    if not isinstance(structured, list) or len(structured) != len(ingredients):
        structured = []          # index-aligned or absent, never mismatched

    source_type = body.get("source_type")
    if source_type not in db.SOURCE_TYPES:
        source_type = "original"

    recipe_id = db.create_recipe(
        conn, title=title,
        ingredients=ingredients,
        ingredients_structured=structured,
        steps=items("steps"),
        servings=text("servings"), total_time=text("total_time"),
        source_type=source_type, source_name=text("source_name"),
        source_detail=text("source_detail"), source_url=text("source_url"),
        tags=(body.get("tags") if isinstance(body.get("tags"), str) else ""),
        notes=text("notes"),
        meal_type=text("meal_type"), occasion=text("occasion"),
        want_to_make=1,          # someone sent it to you; you haven't made it yet
    )
    db.update_recipe(conn, recipe_id, shared_from=text("from") or "Someone else")

    calories = body.get("calories_per_serving")
    if isinstance(calories, int) and 0 < calories < 10000:
        db.set_calories(conn, recipe_id, per_serving=calories,
                        source=body.get("calories_source") or "site")
    sf = body.get("satfat_per_serving")
    if isinstance(sf, (int, float)) and 0 <= sf <= 150:
        db.set_satfat(conn, recipe_id, per_serving=sf,
                      source=body.get("satfat_source") or "site")
    return recipe_id
