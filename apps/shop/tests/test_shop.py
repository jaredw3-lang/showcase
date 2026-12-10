"""Run: .venv/bin/python -m unittest discover tests"""
import datetime
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

TMP = tempfile.mkdtemp(prefix="shoptest-")
os.environ["SHOP_DATA"] = TMP
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as webapp  # noqa: E402
import db  # noqa: E402
import importer  # noqa: E402

TINY_JPEG = None


def tiny_jpeg():
    """A real 2x2 JPEG (sips on macOS, Pillow elsewhere), so save_photo's conversion runs."""
    global TINY_JPEG
    if TINY_JPEG is None:
        import subprocess
        bmp = os.path.join(TMP, "t.bmp")
        # 2x2 24-bit BMP
        header = bytes.fromhex("424d46000000000000003600000028000000020000000200000001001800000000001000000000000000000000000000000000000000")
        with open(bmp, "wb") as f:
            f.write(header + b"\xff\x00\x00\x00\xff\x00\x00\x00" * 2)
        out = os.path.join(TMP, "t.jpg")
        import shutil
        if shutil.which("sips"):
            subprocess.run(["sips", "-s", "format", "jpeg", bmp, "--out", out], capture_output=True)
        else:
            from PIL import Image
            Image.open(bmp).save(out, "JPEG")
        TINY_JPEG = open(out, "rb").read()
    return TINY_JPEG


SHOPIFY_JS = {
    "title": "Power Torque Jacket", "vendor": "Zero Restriction",
    "options": [{"name": "Color"}, {"name": "Size"}],
    "variants": [
        {"id": 1, "option1": "NAVY", "option2": "MED", "available": True, "price": 34000, "compare_at_price": None},
        {"id": 2, "option1": "NAVY", "option2": "LRG", "available": True, "price": 34000},
        {"id": 3, "option1": "BLACK", "option2": "MED", "available": True, "price": 34000},
        {"id": 4, "option1": "BLUE INDIGO", "option2": "MED", "available": False, "price": 34000},
        {"id": 5, "option1": "BLUE INDIGO", "option2": "LRG", "available": True, "price": 34000},
    ],
}
SHOPIFY_JSON = {"product": {"images": [
    {"src": "https://cdn.example/navy1.jpg", "alt": "NAVY", "variant_ids": [1]},
    {"src": "https://cdn.example/navy2.jpg", "alt": "NAVY", "variant_ids": []},
    {"src": "https://cdn.example/black1.jpg", "alt": None, "variant_ids": [3]},
    {"src": "https://cdn.example/indigo.jpg", "alt": "BLUE INDIGO", "variant_ids": []},
    {"src": "https://cdn.example/oldred.jpg", "alt": "TRUE RED", "variant_ids": []},
]}}


def fake_fetch(url):
    if url.endswith(".js"):
        return json.dumps(SHOPIFY_JS).encode()
    if url.endswith(".json"):
        return json.dumps(SHOPIFY_JSON).encode()
    if url.endswith(".jpg"):
        return tiny_jpeg()
    raise OSError("not found")


class Base(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TMP, ignore_errors=True)
        os.makedirs(TMP)
        self.con = db.connect()
        self.addCleanup(self.con.close)


class SizesTest(unittest.TestCase):
    def test_aliases(self):
        self.assertTrue(importer.value_matches("M", "MED"))
        self.assertTrue(importer.value_matches("m", "Medium"))
        self.assertFalse(importer.value_matches("M", "SML"))
        self.assertTrue(importer.value_matches("30", "30 Inch"))
        self.assertFalse(importer.value_matches("3", "30 Inch"))
        self.assertFalse(importer.value_matches("XL", "2XL"))


class ShopifyTest(unittest.TestCase):
    def test_colors_in_his_size_only(self):
        p = importer.from_shopify("https://zerorestriction.com/products/power-torque?variant=1", ["M"], fake_fetch)
        self.assertEqual([c["name"] for c in p["colors"]], ["Navy", "Black"])
        self.assertEqual(p["sold_out_colors"], 1)  # Blue Indigo: none left in M
        navy = p["colors"][0]
        self.assertEqual(navy["photos"], ["https://cdn.example/navy1.jpg", "https://cdn.example/navy2.jpg"])
        self.assertEqual(p["colors"][1]["photos"], ["https://cdn.example/black1.jpg"])  # by variant id
        self.assertEqual(p["photos"], [])  # the retired red one isn't shown
        self.assertEqual(p["price"], 340.0)

    def test_not_shopify(self):
        self.assertIsNone(importer.from_shopify("https://www.footjoy.com/product/x.html", [], fake_fetch))


class PageTest(unittest.TestCase):
    def test_amazon_style_page(self):
        page = ('<span id="productTitle"> Titleist Tour Umbrella </span>'
                '"hiRes":"https://m.media-amazon.com/images/I/a._AC_SL1500_.jpg",'
                '"hiRes":"https://m.media-amazon.com/images/I/b._AC_SL1500_.jpg" "priceAmount":80.57')
        p = importer.from_page("https://www.amazon.com/dp/X", page)
        self.assertEqual(p["title"], "Titleist Tour Umbrella")
        self.assertEqual(p["price"], 80.57)
        self.assertEqual(len(p["photos"]), 2)

    def test_jsonld_and_dedupe(self):
        page = ('<meta property="og:title" content="RainGrip Pair | FootJoy">'
                '<script type="application/ld+json">{"@type":"Product","name":"RainGrip Pair",'
                '"brand":{"name":"FootJoy"},"image":["https://x/FJ_1.jpg"],"offers":{"price":"24.95"}}</script>'
                '<meta property="og:image" content="https://cdn/FJ_1.webp?sw=640">')
        p = importer.from_page("https://www.footjoy.com/p.html", page)
        self.assertEqual(p["title"], "RainGrip Pair")
        self.assertEqual(p["brand"], "FootJoy")
        self.assertEqual(p["price"], 24.95)
        self.assertEqual(p["photos"], ["https://x/FJ_1.jpg"])

    def test_blocked_page_uses_browser(self):
        seen = []

        def browser(url):
            seen.append(url)
            return ('<meta property="og:title" content="Gloves">', ["https://x/g.jpg"])
        p = importer.fetch_product("https://www.footjoy.com/p.html", fetch=fake_fetch, browser=browser)
        self.assertEqual(seen, ["https://www.footjoy.com/p.html"])
        self.assertEqual((p["title"], p["photos"], p["source"]), ("Gloves", ["https://x/g.jpg"], "browser"))


class ImportTest(Base):
    def test_import_with_photos_and_suggested_color(self):
        h = db.add_hunt(self.con, "Rain gear")
        slot = db.slot_for(self.con, h, "Rain jacket", outfit=True)
        iid, errors = importer.import_item(
            self.con, slot, "https://zerorestriction.com/products/power-torque", want=["M"],
            suggest_color="navy", fetch=fake_fetch, browser=None, price=238, was_price=340, pick=1)
        self.assertEqual(errors, [])
        v = db.hunt_view(self.con, h)
        it = v["slots"][0]["items"][0]
        self.assertEqual((it["store"], it["price"], it["size"], it["pick"]), ("Zero Restriction", 238, "M", 1))
        self.assertEqual([c["name"] for c in it["colors"]], ["Navy", "Black"])
        self.assertEqual(it["current_color"], it["colors"][0]["id"])  # the suggested one
        self.assertEqual(len(it["photos"]), 3)
        self.assertTrue(all(os.path.exists(os.path.join(db.PHOTOS, p["file"])) for p in it["photos"]))
        self.assertTrue(all(p["bytes"] > 0 for p in it["photos"]))

    def test_blocked_photo_comes_through_browser(self):
        h = db.add_hunt(self.con, "x")
        iid = db.add_item(self.con, db.slot_for(self.con, h, "Gloves"), title="g")

        def refuse(url):
            raise OSError("403")
        importer.save_photo(self.con, iid, "https://www.footjoy.com/a.jpg", fetch=refuse,
                            browser_image=lambda u: tiny_jpeg())
        self.assertEqual(db.storage(self.con)["photos"], 1)


class EventsTest(Base):
    def test_last_word_wins(self):
        h = db.add_hunt(self.con, "x")
        s = db.slot_for(self.con, h, "Jacket")
        a = db.add_item(self.con, s, title="Jacket A", store="ZR")
        b = db.add_item(self.con, s, title="Jacket B", store="FJ")
        for item, kind, detail in [(a, "keep", ""), (a, "color", "Black"), (a, "color", "Navy"),
                                   (b, "keep", ""), (b, "skip", ""), (a, "buy", ""), (a, "buy", "")]:
            db.log_event(self.con, item, kind, detail)
        db.log_event(self.con, b, "more")
        lines = db.summarize(db.pending(self.con, h))
        self.assertEqual(lines, [f"Jacket A (ZR, item {a}): decided: to buy, color Navy, buy it now",
                                 f'Jacket B (FJ, item {b}): skip it, show me alternatives (add them to the "Jacket" section)'])


class CleanupTest(Base):
    def make(self, state, days_old):
        h = db.add_hunt(self.con, "old")
        created = (datetime.date.today() - datetime.timedelta(days=days_old)).isoformat()
        self.con.execute("UPDATE hunts SET created = ? WHERE id = ?", (created, h))
        iid = db.add_item(self.con, db.slot_for(self.con, h, "Jacket"), title="j", state=state)
        navy = db.add_color(self.con, iid, "Navy")
        black = db.add_color(self.con, iid, "Black")
        os.makedirs(db.PHOTOS, exist_ok=True)
        for cid, name in [(navy, "n.jpg"), (black, "b.jpg"), (None, "g.jpg")]:
            path = os.path.join(db.PHOTOS, f"{iid}-{name}")
            open(path, "wb").write(b"x" * 10)
            db.add_photo(self.con, iid, f"{iid}-{name}", cid, nbytes=10)
        return iid, navy

    def test_rules(self):
        skipped, _ = self.make("skipped", 40)
        kept, navy = self.make("kept", 40)
        db.choose_color(self.con, kept, navy)
        kept_nocolor, _ = self.make("kept", 40)   # no color chosen: keep all
        undecided, _ = self.make("suggested", 40)
        recent, _ = self.make("skipped", 5)
        gone = db.cleanup(self.con)
        left = {r[0]: r[1] for r in self.con.execute(
            "SELECT item_id, COUNT(*) FROM photos GROUP BY item_id")}
        self.assertNotIn(skipped, left)
        self.assertEqual(left[kept], 2)  # navy + the any-color photo
        self.assertEqual(left[kept_nocolor], 3)
        self.assertEqual(left[undecided], 3)
        self.assertEqual(left[recent], 3)
        self.assertEqual(len(gone), 4)
        self.assertFalse(os.path.exists(os.path.join(db.PHOTOS, f"{skipped}-n.jpg")))


class WebTest(Base):
    def setUp(self):
        super().setUp()
        self.client = webapp.app.test_client()
        self.h = db.add_hunt(self.con, "Golf rain gear")
        s = db.slot_for(self.con, self.h, "Rain jacket", outfit=True)
        self.item = db.add_item(self.con, s, title="Jacket", store="ZR", price=238, was_price=340, pick=1)
        self.navy = db.add_color(self.con, self.item, "Navy", suggested=True)
        self.script = os.path.join(TMP, "fakebot")
        self.log = os.path.join(TMP, "bot.log")
        with open(self.script, "w") as f:
            f.write(f'#!/bin/sh\nprintf "%s|%s" "$1" "$2" > {self.log}\n')
        os.chmod(self.script, stat.S_IRWXU)
        webapp.BOT_SCRIPT = self.script

    def test_pages_render(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        r = self.client.get(f"/h/{self.h}")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Bot's pick", r.data)
        self.assertIn(b"\xe2\x88\x9230%", r.data)  # −30%
        self.assertEqual(self.client.get("/settings").status_code, 200)

    def test_keep_color_and_send(self):
        d = self.client.post(f"/api/item/{self.item}", json={"action": "keep"}).get_json()
        self.assertEqual((d["state"], d["total"], d["count"], d["pending"]), ("kept", 238, 1, 1))
        d = self.client.post(f"/api/item/{self.item}", json={"action": "color", "color_id": self.navy}).get_json()
        self.assertEqual(d["pending"], 2)
        r = self.client.post(f"/api/hunt/{self.h}/send").get_json()
        self.assertTrue(r["ok"])
        sent = open(self.log).read()
        self.assertTrue(sent.startswith("--shop|"))
        self.assertIn("Jacket (ZR, item", sent)
        self.assertIn("decided: to buy, color Navy", sent)
        self.assertEqual(db.pending(self.con, self.h), [])

    def test_bot_down_keeps_taps(self):
        with open(self.script, "w") as f:
            f.write("#!/bin/sh\necho \"The Telegram bot isn't running on the Mac.\"\nexit 2\n")
        self.client.post(f"/api/item/{self.item}", json={"action": "skip"})
        r = self.client.post(f"/api/hunt/{self.h}/send")
        self.assertEqual(r.status_code, 502)
        self.assertIn("isn't running", r.get_json()["message"])
        self.assertEqual(len(db.pending(self.con, self.h)), 1)

    def test_lists(self):
        s = db.slot_for(self.con, self.h, "Rain jacket")
        alt = db.add_item(self.con, s, title="FootJoy jacket", store="FJ", price=225)
        r = self.client.get(f"/h/{self.h}").data.decode()   # opens on For review
        self.assertIn("FootJoy jacket", r)
        self.assertIn("For review <span", r)
        self.client.post(f"/api/item/{self.item}", json={"action": "keep"})
        d = self.client.post(f"/api/item/{alt}", json={"action": "skip"}).get_json()
        self.assertEqual(d["counts"], {"suggested": 0, "kept": 1, "bought": 0, "skipped": 1})
        r = self.client.get(f"/h/{self.h}").data.decode()   # review empty: opens on To buy
        self.assertIn('class="tab on" data-tab-state="kept"', r)
        self.assertIn("Jacket", r)
        self.assertNotIn("FootJoy jacket", r)
        r = self.client.get(f"/h/{self.h}?tab=skipped").data.decode()
        self.assertIn("FootJoy jacket", r)
        d = self.client.post(f"/api/item/{alt}", json={"action": "undo"}).get_json()
        self.assertEqual(d["state"], "suggested")
        self.assertEqual((d["total"], d["count"]), (238, 1))

    def test_bot_changes_are_noticed(self):
        page = self.client.get(f"/h/{self.h}").data.decode()
        self.assertIn('data-at=""', page)
        self.assertEqual(self.client.get(f"/api/hunt/{self.h}/changed").get_json()["at"], "")
        self.client.post(f"/api/item/{self.item}", json={"action": "keep"})  # his own tap: no
        self.assertEqual(self.client.get(f"/api/hunt/{self.h}/changed").get_json()["at"], "")
        import cli
        cli.main(["set", str(self.item), "--price", "199"])  # the bot: yes
        at = self.client.get(f"/api/hunt/{self.h}/changed").get_json()["at"]
        self.assertTrue(at)
        self.assertIn(f'data-at="{at}"', self.client.get(f"/h/{self.h}").data.decode())

    def test_ask_and_reply(self):
        self.client.post(f"/api/item/{self.item}", json={"action": "skip"})  # an unsent tap
        r = self.client.post(f"/api/hunt/{self.h}/ask",
                             json={"text": "Does it  pack small?", "item_id": self.item}).get_json()
        self.assertTrue(r["ok"])
        qid = r["message"]["id"]
        sent = open(self.log).read()
        self.assertTrue(sent.startswith("--shop-ask|"))
        self.assertIn(f'Question {qid} from the Shop app', sent)
        self.assertIn(f'about item {self.item} "Jacket" (ZR) in the "Rain jacket" section: Does it pack small?', sent)
        self.assertIn("Also his taps since last time: Jacket (ZR, item", sent)
        self.assertEqual(db.pending(self.con, self.h), [])  # the tap went with it
        d = self.client.get(f"/api/hunt/{self.h}/messages").get_json()
        self.assertEqual(d["waiting"], [qid])
        import cli
        cli.main(["reply", str(qid), "Yes,", "into", "its", "own", "pocket."])
        d = self.client.get(f"/api/hunt/{self.h}/messages?after={qid}").get_json()
        self.assertEqual(d["waiting"], [])
        self.assertEqual([(m["author"], m["text"], m["item_id"], m["reply_to"]) for m in d["messages"]],
                         [("bot", "Yes, into its own pocket.", self.item, qid)])
        page = self.client.get(f"/h/{self.h}?tab=skipped").data.decode()
        self.assertIn("Yes, into its own pocket.", page)
        self.assertEqual(self.client.get(f"/api/hunt/{self.h}/changed").get_json()["at"], "")  # no bar

    def test_ask_whole_list_and_escaping(self):
        r = self.client.post(f"/api/hunt/{self.h}/ask", json={"text": "<script>x</script> cheapest?"}).get_json()
        self.assertIn("about the whole list", open(self.log).read())
        page = self.client.get(f"/h/{self.h}").data.decode()
        self.assertNotIn("<script>x</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_ask_bot_down_drops_question(self):
        with open(self.script, "w") as f:
            f.write("#!/bin/sh\necho \"The Telegram bot isn't running on the Mac.\"\nexit 2\n")
        r = self.client.post(f"/api/hunt/{self.h}/ask", json={"text": "hi"})
        self.assertEqual(r.status_code, 502)
        self.assertEqual(db.messages(self.con, self.h), [])

    def test_ask_other_hunts_item_refused(self):
        other = db.add_hunt(self.con, "Other")
        r = self.client.post(f"/api/hunt/{other}/ask", json={"text": "hi", "item_id": self.item})
        self.assertEqual(r.status_code, 400)

    def test_new_search(self):
        self.assertEqual(self.client.get("/").status_code, 200)  # home: list + new search box
        self.assertIn(b"data-new-search", self.client.get("/").data)
        r = self.client.post("/api/hunts", json={"text": "a warm golf beanie under $40"}).get_json()
        self.assertTrue(r["ok"])
        hid = int(r["url"].rsplit("/", 1)[1])
        h = db.find_hunt(self.con, hid)
        self.assertEqual((h["title"], h["note"]), ("A warm golf beanie under $40", "The bot is searching…"))
        sent = open(self.log).read()
        self.assertTrue(sent.startswith("--shop-ask|"))
        self.assertIn('NEW SHOPPING SEARCH. He wants: "a warm golf beanie under $40"', sent)
        self.assertIn(f'shop add {hid} "<section>"', sent)
        page = self.client.get(r["url"]).data.decode()
        self.assertIn("The bot is searching for “a warm golf beanie under $40”", page)
        self.assertIn("data-auto", page)
        import cli
        cli.main(["hunt-set", str(hid), "--title", "Golf beanie", "--note", ""])
        s = db.slot_for(self.con, hid, "Beanie")
        db.add_item(self.con, s, title="Beanie A", store="X", price=30)
        page = self.client.get(r["url"]).data.decode()
        self.assertIn("Golf beanie", page)
        self.assertIn("Beanie A", page)
        self.assertNotIn("data-auto", page)

    def test_new_search_bot_down(self):
        with open(self.script, "w") as f:
            f.write("#!/bin/sh\necho \"The Telegram bot isn't running on the Mac.\"\nexit 2\n")
        r = self.client.post("/api/hunts", json={"text": "beanie"})
        self.assertEqual(r.status_code, 502)
        self.assertEqual(len(db.hunts(self.con)), 1)

    def test_done_and_reopen(self):
        page = self.client.get(f"/h/{self.h}").data.decode()
        self.assertNotIn("Nothing left to review or buy", page)  # the jacket is still undecided
        self.assertIn("Mark this search done", page)
        self.client.post(f"/api/item/{self.item}", json={"action": "skip"})
        page = self.client.get(f"/h/{self.h}").data.decode()
        self.assertIn("Nothing left to review or buy", page)
        other = db.add_hunt(self.con, "Navy jeans")
        self.client.post(f"/api/hunt/{self.h}/done", json={"done": True})
        home = self.client.get("/").data.decode()
        self.assertLess(home.index("Navy jeans"), home.index(">Done<"))
        self.assertGreater(home.index("Golf rain gear"), home.index(">Done<"))
        self.assertIn("✓ Done", home)
        self.assertIn("This search is done", self.client.get(f"/h/{self.h}").data.decode())
        import cli
        cli.main(["hunt-set", str(self.h), "--reopen"])
        self.assertEqual(db.find_hunt(self.con, self.h)["done"], "")
        cli.main(["hunt-set", str(self.h), "--done"])
        self.assertTrue(db.find_hunt(self.con, self.h)["done"])

    def test_bad_color(self):
        r = self.client.post(f"/api/item/{self.item}", json={"action": "color", "color_id": 999})
        self.assertEqual(r.status_code, 400)

    def test_profile_saves(self):
        self.client.post("/settings", data={"key": ["Jacket size", ""], "value": ["M", ""]})
        self.assertEqual(db.profile(self.con), [{"key": "Jacket size", "value": "M"}])


if __name__ == "__main__":
    unittest.main()
