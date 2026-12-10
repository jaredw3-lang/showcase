"""Photograph a cookbook page, get a recipe.

The main way things get into the book, since most of what gets cooked here comes
off a shelf. Handles multi-page recipes: cookbook recipes routinely run across a
spread, so several photos are sent together and read as one continuous recipe.

The output always lands on a review screen before it touches the database.
Photos of pages are angled, glared and half in shadow, and a wrong quantity is
worse than no entry at all — so the model is told to leave a field empty rather
than guess it, and every field is editable before saving.
"""
import html
import json
import re
import urllib.error
import urllib.request
from html.parser import HTMLParser

import ai
import calories
import satfat
from convo import CATEGORIES

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "servings": {"type": "string"},
        "total_time": {"type": "string"},
        "source_name": {"type": "string"},
        "source_detail": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "ingredients": {"type": "array", "items": {"type": "string"}},
        "ingredients_structured": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "qty": {"type": "string"},
                    "unit": {"type": "string"},
                    "item": {"type": "string"},
                    "category": {"type": "string", "enum": CATEGORIES},
                },
                "required": ["qty", "unit", "item", "category"],
                "additionalProperties": False,
            },
        },
        "steps": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
        "unreadable": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "servings", "total_time", "source_name", "source_detail",
                 "tags", "ingredients", "ingredients_structured", "steps", "notes",
                 "unreadable"],
    "additionalProperties": False,
}

PROMPT = """These pages are of a recipe, usually a cookbook page — photographed, scanned
to PDF, or both. If there is more than one page they are consecutive pages of the
SAME recipe, in order — read them as one continuous recipe, not several.

Transcribe it faithfully. This is going into someone's permanent recipe book and
they may not have the book to hand next time, so accuracy matters more than
completeness.

- `title`: the recipe's name as printed.
- `ingredients`: one line each, exactly as written, in order. Keep the quantities
  and any preparation note ("2 cloves garlic, thinly sliced").
- `ingredients_structured`: index-aligned with the above — split each line into
  qty, unit, item and a shopping category. Use "" for qty/unit when there isn't
  one. `item` is what you'd look for in a shop: "yellow onion", not "onion,
  finely diced". Never merge, split or reorder lines relative to `ingredients`.
- `steps`: the method, one step per instruction, in order. Preserve specifics —
  temperatures, times, pan sizes, visual cues.
- `source_name` / `source_detail`: the cookbook or author and the page number IF
  they are visible in the photo. Empty strings if not — do not guess from the
  recipe's style or your own knowledge of cookbooks.
- `servings`, `total_time`, `notes`: only if printed. Headnotes, introductions
  and the author's commentary go in `notes`.
- `tags`: 2-4 short ones you'd use to find this later (cuisine, meal, method).

CRITICAL — do not invent. If a quantity is blurred, cut off at the spine, hidden
in a fold or lost to glare, put the line in `ingredients` as best you can read it
and add a short description of what's unclear to `unreadable`. An empty or
partial field the cook can fix is fine. A confidently wrong quantity is not — it
will be followed months from now with the book back on the shelf.

If the images plainly aren't a recipe, return an empty title and say so in
`unreadable`."""


def from_photos(attachments):
    """[(bytes, mime)] -> recipe dict. Raises ai.AIError on failure.

    The cap counts attachments, not pages: a PDF is one attachment however many
    pages it holds, and is bounded by its size limit instead (media.MAX_PDF_BYTES).
    """
    if not attachments:
        raise ai.AIError("No pages given.")
    if len(attachments) > 6:
        raise ai.AIError("Six pages is plenty for one recipe.")

    result = ai.extract_json(PROMPT, SCHEMA, attachments=attachments, max_tokens=16000)
    return _clean(result)


def _clean(result):
    for key in ("ingredients", "steps", "tags", "unreadable", "ingredients_structured"):
        result.setdefault(key, [])
    result["ingredients"] = [i for i in result["ingredients"] if i.strip()]
    result["steps"] = [s for s in result["steps"] if s.strip()]
    result["tags"] = [t for t in result["tags"] if t.strip()]
    result["unreadable"] = [u for u in result["unreadable"] if u.strip()]
    # The two ingredient lists are only useful paired. If they drifted, drop the
    # structure rather than pair the wrong quantity to the wrong item.
    if len(result["ingredients_structured"]) != len(result["ingredients"]):
        result["ingredients_structured"] = []
    return result


# ---------------------------------------------------------------- from a URL

# Pretending to be a browser: a lot of recipe sites reject urllib's default
# User-Agent outright, and this is a person fetching one page they chose.
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")


class _Text(HTMLParser):
    """Strip a page to readable text, dropping the furniture."""
    SKIP = {"script", "style", "nav", "header", "footer", "noscript", "svg", "form"}

    def __init__(self):
        super().__init__()
        self.parts, self.skipping = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping and data.strip():
            self.parts.append(data.strip())

    def text(self):
        return re.sub(r"\n{3,}", "\n\n", "\n".join(self.parts))


def fetch(url):
    url = (url or "").strip()
    if not url:
        raise ai.AIError("No link given.")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        })
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read(4_000_000)
            charset = resp.headers.get_content_charset() or "utf-8"
        return url, raw.decode(charset, errors="replace")
    except urllib.error.HTTPError as e:
        raise ai.AIError(f"That page returned {e.code}. Some sites block automated "
                         "fetches — paste the recipe text instead.")
    except Exception as e:
        raise ai.AIError(f"Couldn't fetch that page: {type(e).__name__}")


def _iso_duration(value):
    """'PT1H30M' -> '1 hr 30 min'. Returns the input unchanged if it isn't one."""
    if not isinstance(value, str):
        return ""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?", value.strip())
    if not m or not any(m.groups()):
        return value.strip()
    days, hours, mins = (int(g) if g else 0 for g in m.groups())
    hours += days * 24
    parts = ([f"{hours} hr"] if hours else []) + ([f"{mins} min"] if mins else [])
    return " ".join(parts)


def _flatten_instructions(value):
    """recipeInstructions is a string, a list of strings, a list of HowToStep,
    or HowToSection objects wrapping more steps. Handle all four."""
    steps = []
    if isinstance(value, str):
        text = html.unescape(re.sub(r"<[^>]+>", " ", value))
        steps = [s.strip() for s in re.split(r"(?:\r?\n)+|(?<=[.!?])\s{2,}", text) if s.strip()]
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                steps.extend(_flatten_instructions(item))
            elif isinstance(item, dict):
                if item.get("@type") == "HowToSection":
                    steps.extend(_flatten_instructions(item.get("itemListElement", [])))
                else:
                    text = item.get("text") or item.get("name") or ""
                    if text.strip():
                        steps.append(html.unescape(re.sub(r"<[^>]+>", " ", text)).strip())
    return [re.sub(r"\s+", " ", s) for s in steps if s.strip()]


def _walk(node):
    """Yield every dict in an arbitrarily nested JSON-LD blob."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def find_jsonld_recipe(page):
    """Pull a schema.org/Recipe out of the page, if it published one.

    This is the whole point of trying HTML before the model: NYT Cooking, Serious
    Eats, Bon Appétit and most others embed the recipe as structured data. Reading
    it is exact, instant, free, and skips the blog preamble entirely."""
    for block in re.findall(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        for node in _walk(data):
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if "Recipe" not in types:
                continue

            ingredients = [html.unescape(re.sub(r"\s+", " ", i)).strip()
                           for i in node.get("recipeIngredient")
                           or node.get("ingredients") or [] if isinstance(i, str)]
            steps = _flatten_instructions(node.get("recipeInstructions"))
            if not ingredients or not steps:
                continue          # a Recipe stub with no actual recipe in it

            author = node.get("author")
            if isinstance(author, list):
                author = author[0] if author else None
            if isinstance(author, dict):
                author = author.get("name")
            yield_ = node.get("recipeYield")
            if isinstance(yield_, list):
                yield_ = yield_[0] if yield_ else ""

            return {
                "title": html.unescape(str(node.get("name") or "")).strip(),
                "servings": str(yield_ or "").strip(),
                "total_time": _iso_duration(node.get("totalTime")
                                            or node.get("cookTime") or ""),
                "source_detail": str(author or "").strip(),
                "tags": [t.strip() for t in
                         (node.get("recipeCuisine", []) if isinstance(node.get("recipeCuisine"), list)
                          else [node.get("recipeCuisine")]) +
                         (node.get("recipeCategory", []) if isinstance(node.get("recipeCategory"), list)
                          else [node.get("recipeCategory")])
                         if isinstance(t, str) and t.strip()][:4],
                "ingredients": ingredients,
                "ingredients_structured": [],      # filled in below
                "steps": steps,
                "notes": html.unescape(str(node.get("description") or "")).strip(),
                # A figure the publisher printed, kept only when they printed one.
                # About half of these sites do, which beats estimating.
                "calories_per_serving": calories.from_jsonld(node),
                "satfat_per_serving": satfat.from_jsonld(node),
                "unreadable": [],
            }
    return None


def _site_name(url, page):
    m = re.search(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)',
                  page, re.I)
    if m:
        return html.unescape(m.group(1)).strip()
    host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
    return host


URL_PROMPT = """Below is the text of a web page containing a recipe. Pull the recipe out
of it and ignore everything else — the story about the author's holiday, the
comments, the ads, the "jump to recipe" navigation.

Same rules as a photographed page: transcribe faithfully, keep ingredient lines
as written and in order, `ingredients_structured` index-aligned with them, one
step per instruction. Leave a field as "" rather than inventing it, and note
anything that looks garbled in `unreadable`.

Set source_name to the site or publication if you can tell, source_detail to the
recipe's author.

PAGE:
{text}"""


def from_url(url):
    """Fetch a recipe page. Tries the site's own structured data first — free and
    exact — and falls back to reading the page with the model.

    Returns (recipe, how) where `how` is 'structured data' or 'read by Claude'."""
    url, page = fetch(url)

    found = find_jsonld_recipe(page)
    if found:
        found["source_name"] = found.get("source_name") or _site_name(url, page)
        found = _clean(found)
        # The site gives us exact ingredient lines but no parsed quantities, so a
        # recipe imported this way couldn't join a shopping list. One cheap call
        # fixes that; if it fails the recipe is still fine, just unaggregated.
        try:
            import convo
            found["ingredients_structured"] = convo.parse_ingredients(found["ingredients"])
        except ai.AIError:
            found["ingredients_structured"] = []
        return found, "structured data"

    text = _Text()
    text.feed(page)
    body = text.text()
    if len(body) < 200:
        raise ai.AIError("That page had almost no text — it may need JavaScript to load.")
    body = body[:120_000]

    result = ai.extract_json(URL_PROMPT.format(text=body), SCHEMA, max_tokens=16000)
    result = _clean(result)
    result["source_name"] = result.get("source_name") or _site_name(url, page)
    return result, "read by Claude"
