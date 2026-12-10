# Shop: spec

Shop is the screen; an assistant (a chat bot, a Claude Code session, a script) does
the searching. The assistant fills the app with the `shop` command; you react in the app;
your reactions go back to the assistant.

## The model

| Thing | Meaning |
|---|---|
| Hunt | one shopping trip ("Golf rain gear") |
| Slot | one thing to buy in it ("Rain jacket"); `outfit` slots show together in a "worn together" strip |
| Item | a product option for a slot; the assistant's pick is marked |
| Color / photo | each item's colors, each with its own photos |
| State | For review (`suggested`) → To buy (`kept`) → Bought, or Skipped |
| Event | each tap you make; "Tell the bot" sends the unsent ones as one message |
| Profile | your sizes and what you own, for the assistant to read |

## Features

| Feature | Where | Needs |
|---|---|---|
| Hunts list and a swipeable hunt page | `/`, `/h/<id>` | nothing |
| Keep / skip / undo, pick a color | `POST /api/item/<id>` | nothing |
| Tell the bot (send your taps), ask about an item, start a new search | `/api/hunt/<id>/send`, `/ask`, `/api/hunts` | `SHOP_BOT_SCRIPT` |
| `shop` command: make hunts, add products from a link, set states | `cli.py` | nothing |
| Product import from a link: Shopify data, page metadata, or a real browser for stores that block downloads | `importer.py`, `bin/page.mjs` | Node + Chrome for the browser fallback |
| Photo cleanup for skipped items after 30 days | `db.cleanup` | nothing |

`SHOP_BOT_SCRIPT` is called as `SCRIPT --shop "<message>"` (your taps) or
`SCRIPT --shop-ask "<question>"`; exit code 0 means delivered. Point it at whatever forwards
a message to your assistant.

**There is no login.** Run it on a private network (for example Tailscale) or put it behind
a login before exposing it.

## Data

`data/shop.db` plus photos under `data/photos/` (or `$SHOP_DATA`).
