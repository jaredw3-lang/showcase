"""Live game sharing: the scorekeeper's phone pushes the Wolf/Vegas game here,
and anyone with the link can watch it update (read-only, no login).

Each shared game is one file, data/live/<id>.json:
  {"kind": "wolf"|"vegas", "owner": user, "game": {...}, "updated": epoch}

The id is a random, unguessable token; it is the only thing protecting a game,
so it's long enough not to be stumbled on. A game nobody has touched for
EXPIRE_HOURS is treated as over and deleted, so old links stop working.
"""
import json
import os
import re
import secrets
import time

ROOT = os.path.dirname(os.path.dirname(__file__))
LIVE_DIR = os.path.join(os.environ.get("GOLF_DATA") or os.path.join(ROOT, "data"), "live")
KINDS = {"wolf", "vegas"}
EXPIRE_HOURS = 24
MAX_BYTES = 64 * 1024          # a full 18-hole game is a few KB
ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,40}$")


def _path(game_id):
    if not ID_RE.match(game_id or ""):
        return None
    return os.path.join(LIVE_DIR, game_id + ".json")


def _read(path):
    with open(path) as fh:
        return json.load(fh)


def _expired(rec, now=None):
    return (now or time.time()) - rec.get("updated", 0) > EXPIRE_HOURS * 3600


def load(game_id):
    """The shared game, or None if it doesn't exist or has expired."""
    path = _path(game_id)
    if not path or not os.path.exists(path):
        return None
    try:
        rec = _read(path)
    except (OSError, ValueError):
        return None
    if _expired(rec):
        _remove(path)
        return None
    return rec


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _write(path, rec):
    os.makedirs(LIVE_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(rec, fh)
    os.replace(tmp, path)   # atomic, so a watcher never reads half a file


def sweep():
    """Delete expired games."""
    if not os.path.isdir(LIVE_DIR):
        return
    now = time.time()
    for name in os.listdir(LIVE_DIR):
        if not name.endswith(".json"):
            continue
        path = os.path.join(LIVE_DIR, name)
        try:
            if _expired(_read(path), now):
                _remove(path)
        except (OSError, ValueError):
            _remove(path)


class LiveError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def publish(owner, kind, game, game_id=None):
    """Create (no id) or update a shared game. Only its owner may update it.
    Returns the id."""
    if kind not in KINDS:
        raise LiveError("unknown game")
    if not isinstance(game, dict) or not isinstance(game.get("players"), list):
        raise LiveError("bad game")
    if len(json.dumps(game)) > MAX_BYTES:
        raise LiveError("game too big", 413)

    if game_id:
        path = _path(game_id)
        if not path:
            raise LiveError("bad id")
        existing = load(game_id)
        if existing is None:
            # expired or never existed: start it again under the same id so the
            # link already sent keeps working
            pass
        elif existing.get("owner") != owner:
            raise LiveError("not your game", 403)
    else:
        sweep()
        game_id = secrets.token_urlsafe(12)
        path = _path(game_id)

    _write(path, {"kind": kind, "owner": owner, "game": game, "updated": time.time()})
    return game_id


def stop(owner, game_id):
    """Stop sharing: the link stops working. Returns False if it wasn't theirs."""
    rec = load(game_id)
    if rec is None:
        return True
    if rec.get("owner") != owner:
        return False
    _remove(_path(game_id))
    return True
