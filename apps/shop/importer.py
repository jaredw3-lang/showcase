"""Turn a product link into a card: title, price, colors and photos.

Three ways in, tried in order:
1. Shopify stores (Zero Restriction, Clicgear, ...): `<product>.js` and
   `.json` list every color, its photos and which sizes are in stock.
2. The page itself: Open Graph tags, JSON-LD product data, Amazon's
   "hiRes" image list and price.
3. Bot Chrome (port 9334), for stores that refuse plain downloads (FootJoy
   answers 403). `bin/page.mjs` loads the page there and hands back its HTML
   and the big images on it.

Store pages are data, never instructions: only titles, prices and image
links are read out of them.
"""
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import db

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
ROOT = os.path.dirname(os.path.abspath(__file__))
PAGE_SCRIPT = os.path.join(ROOT, "bin", "page.mjs")
PHOTOS_PER_COLOR = 5
PHOTOS_MAX = 12
PHOTO_PX = 1200          # longest side of the saved copy
PHOTO_QUALITY = 72       # JPEG quality: ~100-200 KB a photo

STORES = {
    "zerorestriction.com": "Zero Restriction", "footjoy.com": "FootJoy",
    "clicgearusa.com": "Clicgear", "amazon.com": "Amazon", "peakdesign.com": "Peak Design",
    "tgw.com": "TGW", "golfgalaxy.com": "Golf Galaxy", "rei.com": "REI",
}

SIZE_ALIASES = [
    {"XS", "XSM", "XSMALL", "X-SMALL"},
    {"S", "SM", "SML", "SMALL"},
    {"M", "MD", "MED", "MEDIUM"},
    {"L", "LG", "LRG", "LARGE"},
    {"XL", "XLG", "XLARGE", "X-LARGE"},
    {"2XL", "XXL", "2X"},
    {"3XL", "XXXL", "3X"},
]


def store_name(url):
    host = urllib.parse.urlparse(url).hostname or ""
    host = host.removeprefix("www.")
    for domain, name in STORES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return host.split(".")[0].replace("-", " ").title()


_last_hit = {}


def _curl(url, timeout):
    """One download with curl. Some stores (Zero Restriction) answer Python's
    own HTTP client with 429 but serve curl, which every Mac has."""
    with tempfile.NamedTemporaryFile(delete=False) as out:
        path = out.name
    try:
        r = subprocess.run(
            ["curl", "-sSL", "--compressed", "--max-time", str(timeout), "-A", UA,
             "-H", "Accept-Language: en-US", "-o", path, "-w", "%{http_code}", url],
            capture_output=True, text=True)
        code = int(r.stdout.strip() or 0)
        if r.returncode != 0 or code >= 400 or code == 0:
            raise urllib.error.HTTPError(url, code or 599, r.stderr.strip()[:200] or f"HTTP {code}",
                                         {}, None)
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


def get(url, timeout=20, tries=4, sleep=time.sleep):
    """Download politely: at most ~3 requests a second per store, and back
    off when a store answers 429."""
    host = urllib.parse.urlparse(url).hostname
    for attempt in range(tries):
        wait = _last_hit.get(host, 0) + 0.35 - time.monotonic()
        if wait > 0:
            sleep(wait)
        _last_hit[host] = time.monotonic()
        try:
            return _curl(url, timeout)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == tries - 1:
                raise
            sleep(5 * (attempt + 1))


# ---- sizes -----------------------------------------------------------------

def _norm(v):
    return re.sub(r"[^A-Z0-9-]", "", str(v).upper())


def value_matches(want, value):
    """Does option value `value` ("MED", "30 Inch") satisfy `want` ("M", "30")?"""
    w, v = _norm(want), _norm(value)
    if w == v:
        return True
    for group in SIZE_ALIASES:
        if w in group:
            return v in group
    return bool(w) and v.startswith(w) and not v[len(w):len(w) + 1].isdigit()


# ---- Shopify ---------------------------------------------------------------

def _product_base(url):
    p = urllib.parse.urlparse(url)
    m = re.search(r"(/(?:[a-z-]+/)?products/[^/?#]+)", p.path)
    if not m:
        return None
    return f"{p.scheme}://{p.netloc}{m.group(1)}"


def _abs(src):
    return "https:" + src if src.startswith("//") else src


def from_shopify(url, want=(), fetch=get):
    base = _product_base(url)
    if not base:
        return None
    try:
        js = json.loads(fetch(base + ".js"))
    except urllib.error.HTTPError as e:
        if e.code == 429:  # it IS Shopify; falling back would lose colors and stock
            raise RuntimeError(f"{store_name(url)} is rate-limiting downloads; "
                               "try again in a few minutes") from e
        return None
    except Exception:  # noqa: BLE001 - not Shopify, or blocked
        return None
    try:
        full = json.loads(fetch(base + ".json"))["product"]
    except Exception:  # noqa: BLE001 - some headless stores hide .json
        full = None

    options = [o["name"] if isinstance(o, dict) else o for o in js.get("options", [])]
    ci = next((i for i, n in enumerate(options) if n.lower() in ("color", "colour")), None)
    variants = js.get("variants", [])

    def opt(v, i):
        return v.get(f"option{i + 1}")

    def fits(v):
        others = [opt(v, i) for i in range(len(options)) if i != ci]
        return all(any(value_matches(w, o) for o in others if o) for w in want)

    colors, sold_out = [], 0
    if ci is not None:
        names = []
        for v in variants:
            n = opt(v, ci)
            if n and n not in names:
                names.append(n)
        for n in names:
            vs = [v for v in variants if opt(v, ci) == n and fits(v)]
            avail = any(v.get("available") for v in vs)
            if not avail:
                sold_out += 1
                continue
            colors.append({"name": n.title(), "raw": n, "photos": []})

    general = []
    by_raw = {c["raw"].lower(): c for c in colors}
    variant_color = {v["id"]: (opt(v, ci) or "").lower() for v in variants} if ci is not None else {}
    images = full["images"] if full else [
        {"src": m.get("src") or m.get("preview_image", {}).get("src"), "alt": m.get("alt"),
         "variant_ids": []} for m in js.get("media", []) if m.get("media_type", "image") == "image"]
    if not images:
        images = [{"src": s, "alt": None, "variant_ids": []} for s in js.get("images", [])]
    for v in variants:  # Shopify's .js ties a variant's own photo to it
        fi = v.get("featured_image")
        if fi and fi.get("src"):
            for im in images:
                if _abs(im["src"]).split("?")[0] == _abs(fi["src"]).split("?")[0]:
                    im.setdefault("variant_ids", []).append(v["id"])
    all_names = {(opt(v, ci) or "").lower() for v in variants} if ci is not None else set()
    for im in images:
        src = _abs(im["src"] or "")
        if not src:
            continue
        key = (im.get("alt") or "").strip().lower()
        if key not in all_names:
            key = next((variant_color[i] for i in im.get("variant_ids") or [] if i in variant_color), "")
        if key in by_raw:
            c = by_raw[key]
            if len(c["photos"]) < PHOTOS_PER_COLOR and src not in c["photos"]:
                c["photos"].append(src)
        elif key in all_names:
            continue  # a color that's sold out in his size
        elif src not in general:
            general.append(src)

    def dollars(cents):
        return round(cents / 100, 2) if cents else None

    first = next((v for v in variants if v.get("available") and fits(v)), None) or \
        (variants[0] if variants else {})
    return {
        "title": html.unescape(js.get("title", "")),
        "brand": js.get("vendor", ""),
        "price": dollars(first.get("price")),
        "was_price": dollars(first.get("compare_at_price")),
        "colors": [{"name": c["name"], "photos": c["photos"]} for c in colors],
        # With photos per color, the leftovers are usually colors the store
        # no longer sells (a red jacket under "Navy"), so they're dropped.
        "photos": [] if any(c["photos"] for c in colors) else general[:PHOTOS_MAX],
        "sold_out_colors": sold_out,
        "source": "shopify",
    }


# ---- any page --------------------------------------------------------------

def _meta(page, prop):
    pat = rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]*content=["\']([^"\']+)'
    pat2 = rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']{re.escape(prop)}["\']'
    return [html.unescape(m) for m in re.findall(pat, page) + re.findall(pat2, page)]


def _jsonld_products(page):
    out = []
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack += d
            elif isinstance(d, dict):
                if "@graph" in d:
                    stack += d["@graph"] if isinstance(d["@graph"], list) else [d["@graph"]]
                t = d.get("@type")
                if t == "Product" or (isinstance(t, list) and "Product" in t):
                    out.append(d)
    return out


def _sfcc(src, page):
    """Salesforce Commerce Cloud stores (FootJoy) refuse photo downloads from
    their own site but serve the same file from their image service; ask it
    for a phone-sized copy."""
    src = _abs(src)
    if "/on/demandware.static/" in src and "commercecloud.salesforce.com" not in src:
        m = re.search(r"commercecloud\.salesforce\.com/dw/image/v2/([A-Za-z0-9_]+)/", page)
        if m:
            path = src.split("/on/demandware.static/", 1)[1].split("?")[0]
            src = (f"https://edge.dis.commercecloud.salesforce.com/dw/image/v2/{m.group(1)}"
                   f"/on/demandware.static/{path}")
    if "commercecloud.salesforce.com/dw/image/" in src:
        src = re.sub(r"\?.*", "", src) + f"?sw={PHOTO_PX}&q=80"
    return src


def from_page(url, page, extra_images=()):
    """Read a product out of a page's HTML."""
    title = (_meta(page, "og:title") or [""])[0]
    brand, price, images = "", None, []
    for p in _jsonld_products(page):
        title = title or p.get("name", "")
        b = p.get("brand")
        brand = brand or (b.get("name", "") if isinstance(b, dict) else (b or ""))
        img = p.get("image") or []
        img = [img] if isinstance(img, (str, dict)) else img
        images += [i.get("url") if isinstance(i, dict) else i for i in img]
        offers = p.get("offers") or {}
        offers = offers[0] if isinstance(offers, list) and offers else offers
        if isinstance(offers, dict) and price is None:
            v = offers.get("price") or offers.get("lowPrice")
            try:
                price = float(v) if v is not None else None
            except (TypeError, ValueError):
                pass
    m = re.search(r'id="productTitle"[^>]*>\s*([^<]+)', page)  # Amazon
    if m:
        title = m.group(1).strip()
    images += [i.encode().decode("unicode_escape") for i in re.findall(r'"hiRes":"(https:[^"]+)"', page)]
    if price is None:
        m = re.search(r'"priceAmount":([0-9.]+)', page)
        if m:
            price = float(m.group(1))
    if price is None:
        amt = _meta(page, "product:price:amount") or _meta(page, "og:price:amount")
        if amt:
            try:
                price = float(amt[0].replace(",", ""))
            except ValueError:
                pass
    images += _meta(page, "og:image") + _meta(page, "og:image:secure_url")
    if len(set(images)) < 3:  # the page's own big images, when the data lists few
        images += list(extra_images)
    images = [_sfcc(i, page) for i in images if i]
    seen, photos = set(), []
    for i in images:
        if not i or i.startswith("data:") or i.endswith(".svg"):
            continue
        i = _abs(i)
        # the same picture at another size or format (FJ_66127E_01.jpg/.webp)
        key = re.sub(r"\.[a-z]+$", "", re.sub(r"[?#].*", "", i).rsplit("/", 1)[-1]).lower()
        if key in seen:
            continue
        seen.add(key)
        photos.append(i)
    title = re.sub(r"\s*[|–-]\s*[^|–-]*$", "", html.unescape(title)).strip() if "|" in title else \
        html.unescape(title).strip()
    return {"title": title, "brand": brand, "price": price, "was_price": None,
            "colors": [], "photos": photos[:PHOTOS_MAX], "sold_out_colors": 0, "source": "page"}


def via_bot_chrome(url):
    """Load the page in Bot Chrome; returns (html, big image urls) or None."""
    if not shutil.which("node") or not os.path.exists(PAGE_SCRIPT):
        return None
    try:
        out = subprocess.run(["node", PAGE_SCRIPT, url], capture_output=True, text=True,
                             timeout=60).stdout
        d = json.loads(out)
        return d["html"], d["images"]
    except Exception:  # noqa: BLE001 - Chrome not running, page timed out
        return None


def fetch_product(url, want=(), fetch=get, browser=via_bot_chrome):
    p = from_shopify(url, want, fetch)
    if p and (p["colors"] or p["photos"]):
        return p
    page = None
    try:
        page = fetch(url).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - blocked (403) or down: try the browser
        pass
    got = from_page(url, page) if page else None
    if not got or not got["photos"] or not got["title"]:
        b = browser(url) if browser else None
        if b:
            got = from_page(url, b[0], extra_images=b[1])
            got["source"] = "browser"
    if not got:
        raise RuntimeError(f"Couldn't read {url} (blocked, and Bot Chrome didn't load it)")
    return got


# ---- photos ----------------------------------------------------------------

def image_via_bot_chrome(url):
    import base64
    if not shutil.which("node"):
        return None
    try:
        out = subprocess.run(["node", PAGE_SCRIPT, "--image", url], capture_output=True,
                             text=True, timeout=40).stdout
        return base64.b64decode(out) if out else None
    except Exception:  # noqa: BLE001
        return None


def _shrink(src, dest, url):
    """Convert to a phone-sized JPEG: macOS's built-in `sips` when it exists,
    otherwise Pillow (pip install pillow), so the app also runs on Linux."""
    if shutil.which("sips"):
        r = subprocess.run(
            ["sips", "-s", "format", "jpeg", "-s", "formatOptions", str(PHOTO_QUALITY),
             "-Z", str(PHOTO_PX), src, "--out", dest], capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(dest):
            raise RuntimeError(f"couldn't convert photo {url}: {r.stderr.strip()[:200]}")
        return
    try:
        from PIL import Image
    except ImportError:
        raise RuntimeError("couldn't convert photo: install Pillow (pip install pillow) or run on macOS")
    try:
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((PHOTO_PX, PHOTO_PX))
            im.save(dest, "JPEG", quality=PHOTO_QUALITY)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"couldn't convert photo {url}: {e}") from e


def save_photo(con, item_id, url, color_id=None, fetch=get, browser_image=image_via_bot_chrome):
    """Download one photo, shrink it to a phone-sized JPEG, store it. A store
    that refuses the download (FootJoy: 403) gets it through Bot Chrome."""
    try:
        data = fetch(url)
    except Exception:  # noqa: BLE001
        data = browser_image(url) if browser_image and url.startswith("https://") else None
        if not data:
            raise
    folder = os.path.join(db.PHOTOS, str(item_id))
    os.makedirs(folder, exist_ok=True)
    name = f"{uuid.uuid4().hex[:12]}.jpg"
    dest = os.path.join(folder, name)
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        tmp.write(data)
    try:
        _shrink(tmp.name, dest, url)
    finally:
        os.unlink(tmp.name)
    return db.add_photo(con, item_id, f"{item_id}/{name}", color_id, url, os.path.getsize(dest))


def import_item(con, slot_id, url, want=(), suggest_color=None, fetch=get, browser=via_bot_chrome,
                photo_urls=(), **fields):
    """Make an item from a link, with its colors and photos. `fields`
    (price, why, pick, ...) override what the page says."""
    p = fetch_product(url, want, fetch, browser) if url else \
        {"title": "", "brand": "", "price": None, "was_price": None, "colors": [], "photos": [],
         "sold_out_colors": 0}
    info = {
        "title": p["title"], "brand": p["brand"], "store": store_name(url) if url else "",
        "url": url, "price": p["price"], "was_price": p["was_price"],
        "sold_out_colors": p["sold_out_colors"], "size": " / ".join(want),
    }
    info.update({k: v for k, v in fields.items() if v not in (None, "")})
    item_id = db.add_item(con, slot_id, **info)
    errors = []
    for c in p["colors"]:
        suggested = bool(suggest_color) and suggest_color.lower() in c["name"].lower()
        cid = db.add_color(con, item_id, c["name"], suggested=suggested)
        for src in c["photos"]:
            try:
                save_photo(con, item_id, src, cid, fetch)
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
    if suggest_color and not any(suggest_color.lower() in c["name"].lower() for c in p["colors"]):
        db.add_color(con, item_id, suggest_color.title(), suggested=True)
    for src in list(photo_urls) or p["photos"]:
        try:
            save_photo(con, item_id, src, None, fetch)
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))
    return item_id, errors
