"""Find recipes by what you feel like eating.

The search box used to be a LIKE over title, source, tags and ingredients. That
answers "chicken" and fails on everything worth typing: "something light with
chicken for a weeknight", "a cozy soup", "vegetarian but not pasta". Those words
appear in no recipe, so the old search returned nothing.

This module ranks the WHOLE library against the query with TypeSafe's System One
model (Jev) — one yes/no judgment per recipe, "would this recipe satisfy the cook
who typed that?", answered as a probability. Code sorts on it. There is no
keyword shortlist first, on purpose: with ~160 recipes the whole library costs a
quarter of a cent and a third of a second, and a shortlist would drop exactly the
vague queries this exists for. Revisit when a library passes ~2,000 recipes.

Measured 2026-09-20 on 138 recipes with ingredients: batches of 8 recipes per
request → 18 requests, ~62k input tokens, $0.0026, ~0.35s, and 8–9 of the top 10
identical to asking one recipe at a time (which cost 3x the time). Vague queries
("something for a potluck") score most of the library above 0.5, so callers get
an ORDER, not a filtered set — the cut-off belongs to the caller.

This is the only file that talks to TypeSafe. ai.py is the only file that talks
to Claude; the split is deliberate — Jev returns numbers, never text, and is the
wrong tool for anything generative.

Config (.env):
    TYPESAFE_API_KEY   from console.typesafe.ai. Unset → the box falls back to
                       the LIKE search, exactly as before.
    FIND_MODEL         default jev-latest; pin a versioned id (jev-1.13.0) if a
                       release ever shifts the scores.
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

MODEL = os.environ.get("FIND_MODEL", "jev-latest")

# Recipes per request. Jev reads the state once and answers every question in
# parallel, so batching is what buys the 3x; but the model's own docs warn that
# accuracy falls as unrelated state grows, and 8 was where the ranking still
# matched the one-at-a-time answers.
BATCH = 8
CONCURRENCY = 16

# A search normally answers in ~0.3s. If TypeSafe is slow or down, the box
# must drop back to the LIKE search in a few seconds, not the SDK's default
# 10s timeout × 3 attempts. One retry, short deadline: worst case ~7s.
TIMEOUT = 3.0
RETRY_DEADLINE = 7.0

# ONE client for the life of the process, so the 18 requests of a search reuse
# open connections instead of each paying a TLS handshake. Measured on the
# droplet 2026-09-20: cold 0.75–1.2s, warm 0.25–0.33s — the handshakes were
# two-thirds of the time. TypeSafe's server drops an idle connection somewhere
# between 60s and 180s, so the pool is warm for a refined search but not for
# the first one after dinner; warm() below covers that case.
KEEPALIVE = 90.0
WARM_AFTER = 45.0   # pool is presumed cold this long after its last use
_client = None
_client_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=CONCURRENCY, thread_name_prefix="find")
_last_used = 0.0

# Only what the fit judgment needs. Steps are the bulk of a recipe and irrelevant
# to "does this fit"; the first 25 ingredient lines say what a dish is.
MAX_INGREDIENTS = 25

# Human names for the category column — Jev judges natural language, and
# "component" means nothing to it while "sauce, dressing or extra" does.
CATEGORY = {
    "main": "Main", "salad": "Salad", "pasta": "Pasta or grains",
    "soup": "Soup or stew", "component": "Sauce, dressing or extra",
    "handheld": "Handheld (sandwich, taco, burger)", "side": "Side dish",
    "drink": "Drink", "breakfast": "Breakfast",
}

# Tapping between tabs re-issues the same search, so a search costs once and the
# tabs are free. Keyed on the query and a fingerprint of the library; an edit to
# a recipe's ingredients inside the TTL keeps the old score, which is fine —
# it's a ranking, not a fact.
_CACHE_TTL = 15 * 60
_CACHE_MAX = 64
_cache = {}
_cache_lock = threading.Lock()


class FindUnavailable(RuntimeError):
    """No TYPESAFE_API_KEY. Callers fall back to the LIKE search."""


def available():
    return bool(os.environ.get("TYPESAFE_API_KEY"))


def _state(r):
    return {
        "title": r["title"],
        # "Everything from Ottolenghi" is a real query; without the source the
        # model would rank it on how Middle Eastern the ingredients look.
        "source": r.get("source_name") or "not stated",
        "category": CATEGORY.get(r.get("meal_type") or "", "Unfiled"),
        "total_time": (f"about {r['time_minutes']} minutes"
                       if r.get("time_minutes") else "not stated"),
        "tags": ", ".join(r.get("tags") or []),
        "ingredients": (r.get("ingredients") or [])[:MAX_INGREDIENTS],
    }


def _question(path):
    # Jev answers the question as written, literally, so the instruction spells
    # out how a person would read the query rather than trusting intent.
    from typesafe_sdk import Noul, NoulCriteria
    return Noul(
        instructions={
            "question": f"Would the recipe at `{path}` satisfy the cook who typed `query`?",
            "how_to_judge": [
                "Read `query` as a home cook describing what they feel like eating "
                "or making tonight.",
                "Judge from the recipe's title, source (cookbook, site or person), "
                "category and ingredients. A recipe fits when a cook who wrote that "
                "query would be happy to see it suggested.",
                "Respect stated wants and stated exclusions literally "
                "(e.g. 'no pasta', 'with chicken').",
                "A drink, dressing, sauce or side does not fit a query asking for a "
                "meal unless the query asks for that kind of thing.",
            ],
        },
        criteria=NoulCriteria(
            true="This recipe is a good match for the query — the cook would likely pick it.",
            false="This recipe misses the query's wants, violates an exclusion, "
                  "or is the wrong kind of dish.",
        ),
    )


def _get_client():
    global _client
    with _client_lock:
        if _client is None:
            import httpx2
            from typesafe_sdk import RetryPolicy, TypeSafeClient
            http = httpx2.Client(
                timeout=TIMEOUT,
                limits=httpx2.Limits(max_connections=CONCURRENCY * 2,
                                     max_keepalive_connections=CONCURRENCY * 2,
                                     keepalive_expiry=KEEPALIVE),
            )
            _client = TypeSafeClient(
                model=MODEL, http_client=http,
                retry=RetryPolicy(max_retries=1, backoff_initial=0.3, timeout=RETRY_DEADLINE),
            )
        return _client


def _rank(query, recipes):
    global _last_used
    client = _get_client()
    chunks = [recipes[i:i + BATCH] for i in range(0, len(recipes), BATCH)]

    def one(chunk):
        resp = client.system_one(
            state={"query": query, "recipes": [_state(r) for r in chunk]},
            questions={f"fit_{i}": _question(f"recipes[{i}]") for i in range(len(chunk))},
        )
        return {chunk[i]["id"]: resp.nouls[f"fit_{i}"].noul for i in range(len(chunk))}

    scores = {}
    for part in _pool.map(one, chunks):
        scores.update(part)
    _last_used = time.time()
    return scores


def warm():
    """Open the pool's connections now, in the background, so a search typed in
    the next minute lands on warm ones. Called when the library page renders
    with no query — the moment someone is about to type one. A no-op while the
    pool was used recently, and never raises: warming is an optimisation, and a
    failure here just means the search itself pays the handshakes."""
    if not available() or time.time() - _last_used < WARM_AFTER:
        return

    def go():
        global _last_used
        try:
            client = _get_client()
            # The cheapest call there is — no tokens, just a connection each.
            # CONCURRENCY workers means at most that many connections in
            # flight, however big the library.
            list(_pool.map(lambda _: client.models.list(), range(CONCURRENCY)))
            _last_used = time.time()
        except Exception:  # noqa: BLE001 — see docstring
            pass

    threading.Thread(target=go, name="find-warm", daemon=True).start()


def rank(query, recipes):
    """{recipe_id: probability this recipe fits `query`} for every recipe given.

    `recipes` are db._recipe dicts. Recipes with no ingredients are skipped —
    a title alone isn't enough to judge, and a stub scored confidently would be
    invention — so they simply aren't in the result.

    Raises FindUnavailable without a key. Any other failure (network, 429, a
    changed API) propagates as-is; the caller decides whether to fall back."""
    if not available():
        raise FindUnavailable("TYPESAFE_API_KEY is not set")
    judgeable = [r for r in recipes if r.get("ingredients")]
    if not judgeable:
        return {}

    key = (query.strip().lower(), len(judgeable), max(r["id"] for r in judgeable))
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return dict(hit[1])

    scores = _rank(query, judgeable)

    with _cache_lock:
        if len(_cache) >= _CACHE_MAX:
            oldest = min(_cache, key=lambda k: _cache[k][0])
            del _cache[oldest]
        _cache[key] = (now, dict(scores))
    return scores
