"""The chat: ask about spending, or tell it to change how things are filed.

Modeled on Workouts' coach. Whatever you type is saved to the thread; with an
API key you also get an answer. Unlike the coach, changes here apply right
away: you only get them by asking ("always file Venmo as a transfer"), and
every one can be undone from the Rules tab or a transaction's own screen.

    search_transactions   find transactions (read only)
    spending              totals by category for a date range (read only)
    add_rule              "anything containing X counts as Y", past and future
    remove_rule           forget a rule
    update_transactions   recategorize specific transactions
"""
import datetime

import ai
import db

KIND_NAMES = {"spend": "spending", "income": "money in", "transfer": "ignored (transfer)"}
KIND_ENUM = ["spend", "income", "transfer", ""]

SEARCH = {
    "name": "search_transactions",
    "description": (
        "Find transactions, newest first. Use before changing anything, to see what a "
        "pattern would catch or to get ids. All filters optional; empty means any."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Description contains this (case-insensitive)"},
            "start": {"type": "string", "description": "YYYY-MM-DD, inclusive, or empty"},
            "end": {"type": "string", "description": "YYYY-MM-DD, inclusive, or empty"},
            "category": {"type": "string", "description": "Exact category name, or empty"},
            "kind": {"type": "string", "enum": KIND_ENUM},
        },
        "required": ["text", "start", "end", "category", "kind"],
        "additionalProperties": False,
    },
}

SPENDING = {
    "name": "spending",
    "description": "Total spent and money in between two dates, broken down by category.",
    "input_schema": {
        "type": "object",
        "properties": {
            "start": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
            "end": {"type": "string", "description": "YYYY-MM-DD, inclusive"},
        },
        "required": ["start", "end"],
        "additionalProperties": False,
    },
}

ADD_RULE = {
    "name": "add_rule",
    "description": (
        "Save a rule: every transaction whose description contains `pattern` gets this "
        "category and/or kind — all past ones now, and every future sync. Only when they "
        "ask for something to always/from now on be filed a certain way. Pick a pattern "
        "that is the stable part of the description (no store numbers or dates), and "
        "search first so you know what it will catch. A rule with the same pattern "
        "replaces the old one."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Case-insensitive 'description contains'"},
            "category": {"type": "string", "description": "Category name, or empty to leave categories alone"},
            "kind": {"type": "string", "enum": KIND_ENUM,
                     "description": "spend, income, transfer (= left out of totals), or empty to leave alone"},
        },
        "required": ["pattern", "category", "kind"],
        "additionalProperties": False,
    },
}

REMOVE_RULE = {
    "name": "remove_rule",
    "description": ("Forget a rule (id from RULES). Transactions it already filed keep their "
                    "category; change them with update_transactions if they want them back."),
    "input_schema": {
        "type": "object",
        "properties": {"rule_id": {"type": "integer"}},
        "required": ["rule_id"],
        "additionalProperties": False,
    },
}

UPDATE = {
    "name": "update_transactions",
    "description": ("Change specific transactions (ids from search_transactions) without a rule — "
                    "one-offs like 'that Costco trip was a gift'."),
    "input_schema": {
        "type": "object",
        "properties": {
            "ids": {"type": "array", "items": {"type": "integer"}},
            "category": {"type": "string", "description": "Category name, or empty to leave alone"},
            "kind": {"type": "string", "enum": KIND_ENUM},
        },
        "required": ["ids", "category", "kind"],
        "additionalProperties": False,
    },
}

TOOLS = [SEARCH, SPENDING, ADD_RULE, REMOVE_RULE, UPDATE]

SYSTEM = """You help one person keep an eye on their spending. The app pulls
his transactions from Monarch Money every 3 hours and shows what he spent each
week and month, by category. He is not an accountant: plain words, dollars
rounded unless cents matter.

HOW IT WORKS
- Every transaction has a kind: spend (counts toward spending), income (money
  in), or transfer (left out of totals: card payments, moving money between
  his own accounts). Its category is Monarch's unless he changed it.
- Taxes are left out of spending entirely, by his choice.
- A rule says "anything whose description contains X is category Y / kind Z".
  It applies to past transactions at once and to everything synced later.

HOW YOU ANSWER
- Short: a few sentences. Questions about money: look it up with the tools,
  never guess a number.
- Plain text only: the chat shows your words as typed, so no markdown (no **,
  #, or tables). Simple numbered lines are fine.
- When he asks you to change how something is filed, do it, then say in one
  line what changed and how many transactions it touched. If a pattern would
  catch things he probably didn't mean (search first), say so and ask before
  saving.
- If he only seems unhappy with a number ("why is shopping so high?"), explain
  and offer a fix; don't change anything until he says so.
- Use existing category names where one fits; a new name creates a new
  category.
- Never mention the tools by name.

CATEGORIES IN USE
{categories}"""


def _rules_text(conn):
    lines = []
    for r in db.rules(conn):
        what = [r["category"]] if r["category"] else []
        if r["kind"]:
            what.append(KIND_NAMES[r["kind"]])
        lines.append(f"  rule_id={r['id']} “{r['pattern']}” → {', '.join(what) or '(nothing)'}")
    return "\n".join(lines) or "  (none)"


def _live_context(conn, today=None):
    """What changes turn to turn goes in the USER message, so the cached system
    prompt survives every rule he adds."""
    today = today or datetime.date.today()
    parts = [f"(Today: {today:%a %b %-d, %Y})"]
    latest = db.latest_date(conn)
    parts.append(f"Newest transaction: {latest or 'none yet'}")
    start, end, label = db.period("month", today)
    t = db.totals(conn, start, end)
    parts.append(f"This month ({label}) so far: spent ${t['spent']:,.0f}, money in ${t['income']:,.0f}")
    parts.append("RULES:\n" + _rules_text(conn))
    return "\n".join(parts)


def _fmt_tx(r):
    flag = " (pending)" if r["pending"] else ""
    kind = "" if r["kind"] == "spend" else f" [{KIND_NAMES[r['kind']]}]"
    return f"id={r['id']} {r['date']} {r['description']} {r['amount']:+,.2f} · {r['cat']}{kind} · {r['account']}{flag}"


def _date(s):
    try:
        return datetime.date.fromisoformat((s or "").strip())
    except ValueError:
        return None


def run_tool(conn, call):
    """Returns (result text for the model, True if it changed anything)."""
    data, name = call["input"], call["name"]

    if name == "search_transactions":
        rows, total = db.search(conn, text=(data.get("text") or "").strip(),
                                start=data.get("start") or None, end=data.get("end") or None,
                                category=data.get("category") or None, kind=data.get("kind") or None)
        if not rows:
            return "no matching transactions", False
        head = f"{total} match" + ("" if total == 1 else "es")
        if total > len(rows):
            head += f" (newest {len(rows)} shown)"
        return head + "\n" + "\n".join(_fmt_tx(r) for r in rows), False

    if name == "spending":
        start, end = _date(data.get("start")), _date(data.get("end"))
        if not start or not end or end < start:
            return "need start and end as YYYY-MM-DD, end not before start", False
        end_ex = end + datetime.timedelta(days=1)
        t = db.totals(conn, start, end_ex)
        lines = [f"{start} to {end}: spent ${t['spent']:,.2f} over {t['n']} transactions; "
                 f"money in ${t['income']:,.2f}"]
        lines += [f"  {c['cat']}: ${c['spent']:,.2f} ({c['n']})" for c in db.by_category(conn, start, end_ex)]
        return "\n".join(lines), False

    if name == "add_rule":
        pattern = (data.get("pattern") or "").strip()
        category = (data.get("category") or "").strip() or None
        kind = data.get("kind") or None
        if len(pattern) < 3:
            return "pattern too short — it would catch too much", False
        if not category and not kind:
            return "nothing to do — give a category, a kind, or both", False
        n = db.add_rule(conn, pattern, category, kind)
        return f"rule saved; {n} past transaction{'s' if n != 1 else ''} changed", True

    if name == "remove_rule":
        row = db.delete_rule(conn, int(data.get("rule_id") or 0))
        if not row:
            return "no such rule_id — use one from RULES", False
        return f"removed the rule for “{row['pattern']}”", True

    if name == "update_transactions":
        ids = [int(i) for i in data.get("ids") or []]
        category = (data.get("category") or "").strip() or None
        kind = data.get("kind") or None
        if not category and not kind:
            return "nothing to do — give a category, a kind, or both", False
        n = db.set_transactions(conn, ids, category, kind)
        if not n:
            return "none of those ids exist — search first", False
        return f"{n} transaction{'s' if n != 1 else ''} changed", True

    return "unknown tool", False


def build_system(conn):
    return SYSTEM.format(categories=", ".join(db.categories_in_use(conn)))


def _history(conn, limit=20):
    return [{"role": m["role"], "content": m["content"]}
            for m in db.list_messages(conn)[-limit:] if m["content"].strip()]


def ask_events(conn, question, stream=True):
    """Yields ("text", delta), ("status", msg), then one ("done", (answer, n_changed)).

    The question is saved by the caller BEFORE this runs, so a failed API call
    loses the answer but never the question."""
    if not ai.available():
        yield ("done", (None, 0))
        return

    system = build_system(conn)
    messages = _history(conn)[:-1]          # drop the turn just saved
    # The API wants turns to alternate; a failed earlier answer leaves two user
    # turns in a row, so fold those together.
    folded = []
    for m in messages:
        if folded and folded[-1]["role"] == m["role"]:
            folded[-1] = {"role": m["role"], "content": folded[-1]["content"] + "\n\n" + m["content"]}
        else:
            folded.append(m)
    if folded and folded[0]["role"] == "assistant":
        folded = folded[1:]
    if folded and folded[-1]["role"] == "user":
        question = folded.pop()["content"] + "\n\n" + question
    messages = folded
    messages.append({"role": "user", "content": [
        {"type": "text", "text": _live_context(conn)},
        {"type": "text", "text": question},
    ]})

    changed, said = 0, []
    for _ in range(6):                       # search, then change, then answer
        if stream:
            text, calls, content, started = "", [], [], False
            for kind, payload in ai.chat_stream(system, messages, tools=TOOLS, max_tokens=2000):
                if kind == "text":
                    if said and not started:
                        yield ("text", "\n\n")
                    started = True
                    yield ("text", payload)
                else:
                    text, calls, content = payload
            if calls:
                yield ("status", "looking…" if all(c["name"] in ("search_transactions", "spending")
                                                   for c in calls) else "saving that…")
        else:
            text, calls, content = ai.chat(system, messages, tools=TOOLS, max_tokens=2000)
        if text:
            said.append(text)
        if not calls:
            break
        results = []
        for call in calls:
            outcome, did = run_tool(conn, call)
            changed += did
            results.append({"type": "tool_result", "tool_use_id": call["id"], "content": outcome})
        conn.commit()
        messages.append({"role": "assistant", "content": content})
        messages.append({"role": "user", "content": results})
    yield ("done", ("\n\n".join(said) or "Done.", changed))
