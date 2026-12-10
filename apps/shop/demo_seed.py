"""Build a fresh demo: two shopping hunts with drawn product "photos".

    SHOP_DATA=/tmp/shop-demo python3 demo_seed.py

Deletes the database and photos in SHOP_DATA (or ./data) first, so running it
again resets the demo. Brands, stores and prices are invented, and the photos
are simple drawings generated here, so no store's images are copied.
"""
import datetime
import os
import shutil

import db

SHAPES = {  # simple silhouettes on a 400x500 canvas
    "jacket": "M120 90 L170 70 Q200 95 230 70 L280 90 L340 200 L300 220 L285 180 L285 430 L115 430 L115 180 "
              "L100 220 L60 200 Z M200 100 L200 430",
    "pants": "M130 70 L270 70 L290 440 L220 440 L200 180 L180 440 L110 440 Z",
    "shoe": "M60 330 Q70 250 140 250 L200 250 Q230 290 300 300 Q350 310 350 350 L350 370 L60 370 Z",
    "umbrella": "M200 70 Q330 80 350 230 Q320 205 290 230 Q260 205 230 230 L215 230 L215 400 Q215 440 180 430 "
                "L182 412 Q197 418 197 400 L197 230 L170 230 Q140 205 110 230 Q80 205 50 230 Q70 80 200 70 Z",
    "backpack": "M130 120 Q130 70 200 70 Q270 70 270 120 L300 150 L300 430 L100 430 L100 150 Z "
                "M140 260 L260 260 L260 380 L140 380 Z",
    "bottle": "M175 60 L225 60 L225 100 Q260 120 260 170 L260 430 Q260 450 240 450 L160 450 Q140 450 140 430 "
              "L140 170 Q140 120 175 100 Z",
}
HEX = {"Navy": "#1e3a5f", "Black": "#1f2328", "Olive": "#5b6b3a", "Charcoal": "#3d4148", "Red": "#b3352f",
       "White": "#e9e9e6", "Sand": "#c9b38a", "Blue": "#2f6db3", "Green": "#2f7d55", "Grey": "#8a8f98"}

HUNTS = [
    ("Golf rain gear", "Waterproof, quiet fabric, packs into the bag.", [
        ("Rain jacket", True, [
            dict(title="Stormline Pro rain jacket", brand="Northline", price=238, was_price=340, size="M", pick=1,
                 why="Fully waterproof and the quietest fabric of the three. 30% off until Sunday.",
                 color_note="Navy hides mud and goes with everything you own.", shape="jacket",
                 colors=["Navy", "Black", "Olive"], suggested="Navy", deadline_days=4),
            dict(title="Packable shell", brand="Fairway Co.", price=129, size="M", shape="jacket",
                 why="Half the price and packs into its own pocket; a little noisier.", colors=["Charcoal", "Red"]),
        ]),
        ("Rain pants", True, [
            dict(title="Stormline rain trousers", brand="Northline", price=165, size="M / 32", pick=1, shape="pants",
                 why="Matches the jacket; ankle zips go over golf shoes.", colors=["Black", "Navy"], suggested="Black"),
        ]),
        ("Golf umbrella", False, [
            dict(title="68-inch vented umbrella", brand="Canopy", price=45, pick=1, shape="umbrella",
                 why="Double canopy so it won't flip in wind.", colors=["Black", "White", "Blue"], suggested="Black",
                 state="kept"),
        ]),
        ("Waterproof shoes", False, [
            dict(title="Hydro spikeless shoe", brand="Greenside", price=150, size="10", pick=1, shape="shoe",
                 why="Two-year waterproof warranty and wide fit.", colors=["White", "Grey"], suggested="White"),
            dict(title="Tour waterproof", brand="Fairway Co.", price=189, size="10", shape="shoe",
                 why="Stiffer and more stable, but runs narrow.", colors=["Black"], state="skipped"),
        ]),
    ]),
    ("Weekend hiking kit", "Day hikes, a 3-liter water bladder, nothing heavy.", [
        ("Daypack", False, [
            dict(title="Ridge 24L daypack", brand="Summit & Co.", price=110, pick=1, shape="backpack",
                 why="Ventilated back and a sleeve for a water bladder.", colors=["Green", "Grey", "Red"],
                 suggested="Green", state="bought"),
        ]),
        ("Water bottle", False, [
            dict(title="Insulated 32 oz bottle", brand="Canopy", price=38, pick=1, shape="bottle",
                 why="Keeps water cold all day; fits the side pocket.", colors=["Sand", "Blue", "Black"],
                 suggested="Sand"),
        ]),
    ]),
]


def _svg(shape, color, variant):
    fill = HEX.get(color, "#777")
    bg = ["#f3f1ec", "#ebeef2", "#f1ece6"][variant % 3]
    stroke = "#00000022" if color != "White" else "#00000033"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 500" width="1200" height="1500">'
            f'<rect width="400" height="500" fill="{bg}"/>'
            f'<ellipse cx="200" cy="455" rx="140" ry="14" fill="#00000012"/>'
            f'<path d="{SHAPES[shape]}" fill="{fill}" stroke="{stroke}" stroke-width="3" '
            f'fill-rule="evenodd" transform="rotate({(variant - 1) * 4} 200 250)"/></svg>')


def build():
    for path in (db.DB_PATH, db.PHOTOS):
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)
    os.makedirs(db.PHOTOS, exist_ok=True)
    con = db.connect()
    for key, value in [("Jacket size", "M"), ("Pants", "32 waist, 32 inseam"), ("Shoe size", "10, wide"),
                       ("Owns", "Black golf bag, grey hiking boots")]:
        db.set_profile(con, key, value)

    n = 0
    for h_i, (title, note, slots) in enumerate(HUNTS):
        hid = db.add_hunt(con, title, note)
        if h_i == 1:
            db.set_done(con, hid)
        for slot_name, outfit, items in slots:
            sid = db.slot_for(con, hid, slot_name, outfit=outfit)
            for it in items:
                deadline = ""
                if it.get("deadline_days"):
                    deadline = (datetime.date.today() + datetime.timedelta(days=it["deadline_days"])).isoformat()
                iid = db.add_item(con, sid, title=it["title"], brand=it["brand"], store="Demo store", url="",
                                  price=it.get("price"), was_price=it.get("was_price"), size=it.get("size", ""),
                                  why=it["why"], color_note=it.get("color_note", ""), deadline=deadline,
                                  pick=it.get("pick", 0), state=it.get("state", "suggested"))
                for c_i, color in enumerate(it["colors"]):
                    cid = db.add_color(con, iid, color, suggested=color == it.get("suggested"),
                                       chosen=color == it.get("suggested"))
                    for v in range(2 if c_i == 0 else 1):
                        n += 1
                        name = f"demo-{n}.svg"
                        body = _svg(it["shape"], color, v)
                        with open(os.path.join(db.PHOTOS, name), "w") as f:
                            f.write(body)
                        db.add_photo(con, iid, name, color_id=cid, source="demo drawing", nbytes=len(body))
        if h_i == 0:
            jacket = con.execute("SELECT id FROM items WHERE title LIKE 'Stormline Pro%'").fetchone()[0]
            q = db.add_message(con, hid, "me", "Is the Northline jacket OK in heavy wind?", item_id=jacket)
            db.add_message(con, hid, "bot", "Yes: it has a storm hood and drawcord hem, and reviewers call it the "
                           "best of the three in gusty rain. The packable shell flaps more.", item_id=jacket, reply_to=q)
    con.commit()
    print(f"demo shop ready: {db.DB_PATH} ({n} drawings)")


if __name__ == "__main__":
    build()
