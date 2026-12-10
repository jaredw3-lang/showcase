# Budget: spec

## Getting data in

| Source | How | Needs |
|---|---|---|
| Chase CSV downloads (card and checking) | `/import` or `python -m importer`, `importer.py` | nothing. Other banks: add a parser next to the Chase ones |
| Monarch Money sync | `monarch_sync.py`, a timer every few hours, or the Sync button | a Monarch account; the login is read once from 1Password (`OP_*` settings) |

Re-importing is safe: each row has a fingerprint, so duplicates are skipped.

## Features

| Feature | Where | Needs |
|---|---|---|
| This week / this month by category, with a typical-week line | `/` | nothing |
| Month-by-month table, with one-off project spending shown apart | `/months` | nothing |
| Transactions: search, filter, recategorize, mark as transfer | `/transactions`, `/tx/<id>` | nothing |
| Rules: "description contains X → category / kind", applied to past and future | `/rules` | nothing |
| To check: odd charges and bills you may have paid for a group | `/check`, `alerts.py` | nothing; optional Telegram message after each sync |
| Chat: ask about spending, or tell it how to file things (it makes rules) | `/chat`, `chat.py` | `ANTHROPIC_API_KEY` |
| Password login | `BUDGET_PASSWORD` | set it before putting the app online |

## Data

One SQLite file, `data/budget.db` (or `$BUDGET_DB`). Tables: `accounts`, `transactions`
(amount negative = money out; `kind` spend / income / transfer), `rules`, `flags`,
`messages`. Categories are listed in `db.CATEGORIES`.
