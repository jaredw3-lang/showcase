"""`shop`: how the bot fills the Shop app. Run `./shop -h` for the commands.

  shop hunt "Golf rain gear"                       -> new hunt, prints its id and link
  shop add 1 "Rain jacket" <url> --size M --color Navy --pick --outfit \\
      --why "30% off makes it $238, same as FootJoy's"
  shop show 1                                      -> every item with its id and state
  shop set 7 --state bought                        -> after checkout
  shop pending                                     -> taps not sent to the bot yet
"""
import argparse
import os
import sys

import db
import importer

BASE_URL = os.environ.get("SHOP_URL", "http://127.0.0.1:5013")


def money(v):
    return f"${v:,.2f}" if v is not None else "?"


def need_hunt(con, ref):
    h = db.find_hunt(con, ref)
    if not h:
        sys.exit(f"No hunt matches {ref!r}. `shop hunts` lists them.")
    return h


def need_item(con, item_id):
    it = db.item(con, item_id)
    if not it:
        sys.exit(f"No item {item_id}.")
    return it


def cmd_hunt(con, a):
    hid = db.add_hunt(con, a.title, a.note or "")
    print(f"Hunt {hid}: {a.title}\n{BASE_URL}/h/{hid}")


def cmd_hunt_set(con, a):
    h = need_hunt(con, a.hunt)
    if a.title is not None:
        con.execute("UPDATE hunts SET title = ? WHERE id = ?", (a.title.strip() or h["title"], h["id"]))
    if a.note is not None:
        con.execute("UPDATE hunts SET note = ? WHERE id = ?", (a.note.strip(), h["id"]))
    con.commit()
    if a.done or a.reopen:
        db.set_done(con, h["id"], bool(a.done))
    db.touch(con, h["id"])
    h = db.find_hunt(con, h["id"])
    print(f"Hunt {h['id']}: {h['title']}" + (f" ({h['note']})" if h["note"] else ""))


def cmd_hunts(con, a):
    for h in db.hunts(con):
        print(f"{h['id']:>3}  {h['created'][:10]}  {h['title']}  ({h['items']} items, "
              f"{h['count']} kept, {money(h['total'])})  {BASE_URL}/h/{h['id']}")


def cmd_add(con, a):
    h = need_hunt(con, a.hunt)
    slot = db.slot_for(con, h["id"], a.slot, outfit=True if a.outfit else None)
    fields = dict(title=a.title, brand=a.brand, price=a.price, was_price=a.was, why=a.why,
                  color_note=a.color_note, deadline=a.deadline, cart=a.cart,
                  pick=1 if a.pick else None, state="kept" if a.kept else None)
    if a.store:
        fields["store"] = a.store
    db.touch(con, h["id"])  # an open page shows "new options" even if photos fail
    item_id, errors = importer.import_item(con, slot, a.url or "", want=a.size or [],
                                           suggest_color=a.color, photo_urls=a.photo or [], **fields)
    it = db.item(con, item_id)
    if not it["title"]:
        db.update_item(con, item_id, title=a.slot)
    colors = con.execute("SELECT name, suggested FROM colors WHERE item_id = ?", (item_id,)).fetchall()
    n = con.execute("SELECT COUNT(*) FROM photos WHERE item_id = ?", (item_id,)).fetchone()[0]
    db.touch(con, h["id"])
    it = db.item(con, item_id)
    print(f"Item {item_id}: {it['title']} ({it['store']}) {money(it['price'])}"
          + (f" was {money(it['was_price'])}" if it["was_price"] else ""))
    if colors:
        print("  colors in his size: " + ", ".join(c["name"] + (" *" if c["suggested"] else "")
                                                  for c in colors)
              + (f"  ({it['sold_out_colors']} more sold out in his size)" if it["sold_out_colors"] else ""))
    print(f"  {n} photos")
    if n == 0:
        print("  No photos found: add some with `shop photo "
              f"{item_id} <image url>` (Bot Chrome can find them).")
    for e in errors[:3]:
        print(f"  photo skipped: {e}")


def cmd_show(con, a):
    h = need_hunt(con, a.hunt)
    v = db.hunt_view(con, h["id"])
    print(f"Hunt {v['id']}: {v['title']}  kept {v['count']}, {money(v['total'])}  "
          f"{BASE_URL}/h/{v['id']}")
    for s in v["slots"]:
        print(f"\n{s['name']}" + ("  [outfit]" if s["outfit"] else ""))
        for it in s["items"]:
            color = next((c["name"] for c in it["colors"] if c["id"] == it["current_color"]), "")
            chosen = any(c["chosen"] for c in it["colors"])
            print(f"  {it['id']:>4} {'★' if it['pick'] else ' '} {it['state']:<9} {it['title']} "
                  f"({it['store']}) {money(it['price'])}"
                  + (f"  size {it['size']}" if it["size"] else "")
                  + (f"  color {color}{'' if chosen else ' (suggested)'}" if color else "")
                  + f"  {len(it['photos'])} photos")


def cmd_set(con, a):
    it = need_item(con, a.item)
    db.update_item(con, it["id"], state=a.state, price=a.price, was_price=a.was, why=a.why,
                   color_note=a.color_note, deadline=a.deadline, cart=a.cart, size=a.size_text,
                   title=a.title, pick=(1 if a.pick else 0) if a.pick is not None else None)
    if a.color:
        row = con.execute("SELECT id FROM colors WHERE item_id = ? AND lower(name) LIKE lower(?)",
                          (it["id"], f"%{a.color}%")).fetchone()
        cid = row["id"] if row else db.add_color(con, it["id"], a.color.title())
        db.choose_color(con, it["id"], cid)
    db.touch(con, db.hunt_of_item(con, it["id"]))
    it = db.item(con, it["id"])
    print(f"Item {it['id']}: {it['title']} now {it['state']}, {money(it['price'])}")


def cmd_photo(con, a):
    it = need_item(con, a.item)
    cid = None
    if a.color:
        row = con.execute("SELECT id FROM colors WHERE item_id = ? AND lower(name) LIKE lower(?)",
                          (it["id"], f"%{a.color}%")).fetchone()
        cid = row["id"] if row else db.add_color(con, it["id"], a.color.title())
    for url in a.url:
        importer.save_photo(con, it["id"], url, cid)
    db.touch(con, db.hunt_of_item(con, it["id"]))
    print(f"Added {len(a.url)} photo(s) to item {it['id']}.")


def cmd_rm(con, a):
    it = need_item(con, a.item)
    db.touch(con, db.hunt_of_item(con, it["id"]))
    for (f,) in con.execute("SELECT file FROM photos WHERE item_id = ?", (it["id"],)):
        try:
            os.remove(os.path.join(db.PHOTOS, f))
        except FileNotFoundError:
            pass
    con.execute("DELETE FROM items WHERE id = ?", (it["id"],))
    con.commit()
    print(f"Removed item {it['id']}: {it['title']}")


def cmd_reply(con, a):
    q = db.message(con, a.question)
    if not q:
        sys.exit(f"No question {a.question}. `shop messages <hunt>` lists them.")
    mid = db.add_message(con, q["hunt_id"], "bot", " ".join(a.text), item_id=q["item_id"],
                         reply_to=q["id"])
    print(f"Replied (message {mid}); it shows under his question in the app.")


def cmd_say(con, a):
    h = need_hunt(con, a.hunt)
    item_id = need_item(con, a.item)["id"] if a.item else None
    mid = db.add_message(con, h["id"], "bot", " ".join(a.text), item_id=item_id)
    print(f"Posted message {mid} in hunt {h['id']}.")


def cmd_messages(con, a):
    h = need_hunt(con, a.hunt)
    waiting = set(db.unanswered(con, h["id"]))
    for m in db.messages(con, h["id"]):
        about = f" [item {m['item_id']}: {m['item_title']}]" if m["item_id"] else ""
        flag = "  <- unanswered" if m["id"] in waiting else ""
        who = "You" if m["author"] == "me" else "Bot"
        print(f"{m['id']:>4} {who}{about}: {m['text']}{flag}")


def cmd_pending(con, a):
    ev = db.pending(con)
    if not ev:
        print("Nothing new from the app.")
        return
    for line in db.summarize(ev):
        print(line)
    if a.mark_sent:
        db.mark_sent(con, [e["id"] for e in ev])


def cmd_profile(con, a):
    if a.key:
        db.set_profile(con, a.key, " ".join(a.value))
    for p in db.profile(con):
        print(f"{p['key']}: {p['value']}")


def cmd_storage(con, a):
    s = db.storage(con)
    print(f"{s['photos']} photos, {s['bytes'] / 1e6:.1f} MB")


def cmd_cleanup(con, a):
    gone = db.cleanup(con, dry_run=a.dry_run)
    mb = sum(g["bytes"] for g in gone) / 1e6
    print(f"{'Would delete' if a.dry_run else 'Deleted'} {len(gone)} photos ({mb:.1f} MB).")


def parser():
    p = argparse.ArgumentParser(prog="shop", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("hunt", help="start a hunt (one shopping trip)")
    s.add_argument("title")
    s.add_argument("--note")
    s.set_defaults(fn=cmd_hunt)

    s = sub.add_parser("hunt-set", help="rename a hunt or change its note")
    s.add_argument("hunt")
    s.add_argument("--title")
    s.add_argument("--note", help='"" clears it')
    s.add_argument("--done", action="store_true", help="finished: moves to Done on the home page")
    s.add_argument("--reopen", action="store_true")
    s.set_defaults(fn=cmd_hunt_set)

    s = sub.add_parser("hunts", help="list hunts")
    s.set_defaults(fn=cmd_hunts)

    s = sub.add_parser("add", help="add a product from its link")
    s.add_argument("hunt", help="hunt id or part of its title")
    s.add_argument("slot", help='what it is for, e.g. "Rain jacket"; same name = alternatives')
    s.add_argument("url", nargs="?", help="product page (Shopify stores give colors + stock)")
    s.add_argument("--size", action="append", help='his size, repeatable: --size M --size 30')
    s.add_argument("--color", help="color to suggest")
    s.add_argument("--color-note", help="why that color, one line")
    s.add_argument("--why", help="why this pick, one line")
    s.add_argument("--price", type=float, help="the price he'd pay (e.g. after a sale code)")
    s.add_argument("--was", type=float, help="regular price")
    s.add_argument("--deadline", help="YYYY-MM-DD the price ends")
    s.add_argument("--cart", help='where it is in a cart, e.g. "Bot Chrome"')
    s.add_argument("--pick", action="store_true", help="the bot's pick for this slot")
    s.add_argument("--kept", action="store_true", help="he decided to buy it (goes on the To buy list)")
    s.add_argument("--outfit", action="store_true", help="worn together: show in the outfit strip")
    s.add_argument("--title")
    s.add_argument("--brand")
    s.add_argument("--store")
    s.add_argument("--photo", action="append", help="image url, when the page has none")
    s.set_defaults(fn=cmd_add)

    s = sub.add_parser("show", help="a hunt's items with ids")
    s.add_argument("hunt")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("set", help="change an item")
    s.add_argument("item", type=int)
    s.add_argument("--state", choices=db.STATES)
    s.add_argument("--color", help="the color he picked")
    s.add_argument("--price", type=float)
    s.add_argument("--was", type=float)
    s.add_argument("--why")
    s.add_argument("--color-note")
    s.add_argument("--deadline")
    s.add_argument("--cart")
    s.add_argument("--size", dest="size_text")
    s.add_argument("--title")
    s.add_argument("--pick", type=int, choices=(0, 1))
    s.set_defaults(fn=cmd_set)

    s = sub.add_parser("photo", help="add photos to an item")
    s.add_argument("item", type=int)
    s.add_argument("url", nargs="+")
    s.add_argument("--color")
    s.set_defaults(fn=cmd_photo)

    s = sub.add_parser("rm", help="remove an item")
    s.add_argument("item", type=int)
    s.set_defaults(fn=cmd_rm)

    s = sub.add_parser("reply", help="answer a question he asked in the app")
    s.add_argument("question", type=int, help="the question's number")
    s.add_argument("text", nargs="+")
    s.set_defaults(fn=cmd_reply)

    s = sub.add_parser("say", help="post a message in a hunt's chat (e.g. a price drop)")
    s.add_argument("hunt")
    s.add_argument("text", nargs="+")
    s.add_argument("--item", type=int, help="show it under this item")
    s.set_defaults(fn=cmd_say)

    s = sub.add_parser("messages", help="a hunt's questions and answers")
    s.add_argument("hunt")
    s.set_defaults(fn=cmd_messages)

    s = sub.add_parser("pending", help="his taps not yet sent to the bot")
    s.add_argument("--mark-sent", action="store_true")
    s.set_defaults(fn=cmd_pending)

    s = sub.add_parser("profile", help='sizes and gear he owns: shop profile "Jacket size" M')
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="*")
    s.set_defaults(fn=cmd_profile)

    s = sub.add_parser("storage", help="how much space photos use")
    s.set_defaults(fn=cmd_storage)

    s = sub.add_parser("cleanup", help=f"delete old unneeded photos ({db.CLEANUP_DAYS} days)")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_cleanup)
    return p


def main(argv=None):
    a = parser().parse_args(argv)
    con = db.connect()
    a.fn(con, a)


if __name__ == "__main__":
    main()
