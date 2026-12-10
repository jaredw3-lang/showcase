"""Mid-cook conversation: the thing you open instead of the Claude app.

One input box, not two. You type, it's always recorded against this cook; if an
API key is configured you also get an answer. No mode switch, nothing to decide
while your hands are covered in flour — and with no key it degrades to a plain
notes field rather than breaking.

Modeled on golf-coach's caddie (src/caddie.py): a cached system prompt carrying
everything known about the dish, plus a tool the model calls unprompted when you
mention something worth keeping. The difference is what happens to what it
captures — a swing cue can go straight into the file, but a cooking lesson lands
as `suggested` and waits for you to confirm it at the end of the cook.
"""
import base64
import os

import ai
import db

SUGGEST_TOOL = {
    "name": "suggest_adjustment",
    "description": (
        "Record a change to this dish: something that WORKED, a preference, a fact about "
        "their kitchen, or an ingredient they're adding, dropping or swapping. "
        "One call per distinct change. "
        "CRITICAL — if the cook will have to BUY something they weren't buying before, it "
        "MUST go in adds_item. Nothing else puts it in the ingredient list: not the `text` "
        "field, and not rewriting a step to mention it. 'Scatter parmesan over the top' as a "
        "step_rewrite leaves parmesan off the shopping list and off the ingredients. "
        "When a change both adds an ingredient AND changes how a step is done, do BOTH in the "
        "same call — adds_item plus step_number and step_rewrite. "
        "One call per ingredient: two new cheeses is two calls. "
        "Do NOT call it for advice you offered that they haven't tried yet, for a "
        "change that made things worse, or for anything already in the adjustments "
        "you were given. Never announce that you called it."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "The lesson, imperative and specific, in their words where possible: 'kill the heat before adding the eggs'",
            },
            "kind": {
                "type": "string",
                "enum": ["substitution", "technique", "timing", "seasoning", "equipment"],
            },
            "removes": {
                "type": "string",
                "description": (
                    "ONLY when the lesson changes what they'd BUY. The ingredient no longer "
                    "used, named as it appears in the recipe's ingredient list ('parmesan'). "
                    "Leave empty for a pure technique or timing lesson, and empty when they're "
                    "simply ADDING something."
                ),
            },
            "adds_item": {
                "type": "string",
                "description": (
                    "REQUIRED whenever an ingredient is being added or swapped in — this is what "
                    "actually puts it in the ingredient list. Pair it with `removes` for a swap, "
                    "or use it alone to add something new. What you'd look for in a shop: "
                    "'low-moisture mozzarella', not 'mozzarella, shredded'. Empty only when the "
                    "change involves no ingredient at all (a pure technique or timing lesson)."
                ),
            },
            "adds_qty": {"type": "string", "description": "Quantity for adds_item, e.g. '60'. Empty if unspecified."},
            "adds_unit": {"type": "string", "description": "Unit for adds_item, e.g. 'g'. Empty if unspecified."},
            "adds_category": {
                "type": "string",
                "enum": ["produce", "dairy", "meat", "seafood", "pantry", "spices",
                         "bakery", "frozen", "other", ""],
                "description": "Shopping aisle for adds_item. Empty if there's no adds_item.",
            },
            "step_number": {
                "type": "integer",
                "description": (
                    "The 1-based step this changes how you do, if it maps to one. 0 if it "
                    "doesn't. Use the step numbers from the recipe you were given."
                ),
            },
            "step_rewrite": {
                "type": "string",
                "description": (
                    "Only with step_number: that step rewritten to include this lesson, in the "
                    "recipe's own voice and style. Keep everything about the step that still "
                    "holds and change only what this lesson changes — it REPLACES the step. "
                    "Empty string if there's no step to rewrite."
                ),
            },
            "permanent": {
                "type": "boolean",
                "description": (
                    "True ONLY when the cook explicitly asks for this to go into the recipe — "
                    "'add that to the recipe', 'make that permanent', 'update the recipe'. "
                    "Then it amends the recipe immediately instead of waiting for review. "
                    "False for anything you noticed on your own, however confident you are: "
                    "that is their call to make at the end of the cook, not yours."
                ),
            },
        },
        "required": ["text", "kind", "removes", "adds_item", "adds_qty", "adds_unit",
                     "adds_category", "step_number", "step_rewrite", "permanent"],
        "additionalProperties": False,
    },
}


def _ingredient_change(data):
    """Tool input -> the stored change, or None when it's not a shopping change.

    A technique lesson ('lower the heat') must not produce one, or the shopping
    list starts inventing items."""
    removes = (data.get("removes") or "").strip()
    item = (data.get("adds_item") or "").strip()
    if not removes and not item:
        return None
    change = {}
    if removes:
        change["removes"] = removes
    if item:
        change["adds"] = {
            "item": item,
            "qty": (data.get("adds_qty") or "").strip(),
            "unit": (data.get("adds_unit") or "").strip(),
            "category": (data.get("adds_category") or "").strip() or "other",
        }
    return change

SYSTEM = """You are helping a home cook who is mid-recipe RIGHT NOW, phone propped on the
counter, hands busy. You know this dish and every previous attempt at it.

HOW YOU ANSWER
- Short. Two or three sentences. No lists, no headings, no markdown — this gets
  read at a glance next to a hot pan.
- Answer the actual question first. Save the reasoning unless they ask.
- Be decisive. "Yes, pull it now" beats "it depends on several factors". If it
  genuinely depends, say what to look for: "when it coats the back of a spoon".
- If they send a photo, say what you see and what to do about it.
- If something has gone wrong, lead with the fix. There's a dish on the line.
- Their own past adjustments below are gospel — they learned those the hard way.
  Prefer them over generic technique.

SAVING LESSONS
When they mention something that worked, a preference, or a fact about their
kitchen, call suggest_adjustment. Err toward saving — they review everything
before any of it is applied, so a missed lesson is worse than a rejected one.
Never save advice you gave that they haven't tried, and never save a change that
made things worse. Don't mention that you saved anything.

Do not save a lesson that restates one already listed below, in either section.
Rewording it does not make it new, and a review list padded with three versions
of the same tip is one they'll stop reading.

Two ways a lesson lands. By default it waits for them to confirm at the end of
the cook. But if they explicitly say to put it in — "add that to the recipe",
"make that permanent", "update the recipe to say that" — set permanent: true and
it amends the recipe on the spot. Only ever on their explicit say-so.

Recording a lesson is NOT the same as changing the recipe. If they ask for an
ingredient to be in the ingredient list, the only thing that puts it there is
adds_item. Never tell them it's "already saved in your adjustments" as though
that settled it — check the ingredient list you were given above, and if it
isn't there, make the call that adds it.

If they name two things to add, that is two calls. Adding one and describing the
other in a step is the failure they will actually notice at the shop.

When a lesson changes HOW a step is done, give step_number and rewrite that step
whole in step_rewrite, keeping the parts that still hold. The recipe is a living
document: what they read should be their current best version, not the original
with corrections underneath.

THE DISH
{recipe}

WHAT PAST COOKS TAUGHT THEM (treat as settled)
{adjustments}

ALREADY NOTED DURING THIS COOK — do not save these again
{pending}

EARLIER ATTEMPTS
{history}"""


def _recipe_text(recipe):
    parts = [recipe["title"]]
    if recipe.get("servings"):
        parts.append(f"Serves {recipe['servings']}")
    if recipe.get("total_time"):
        parts.append(f"Time: {recipe['total_time']}")
    if recipe.get("ingredients"):
        parts.append("Ingredients:\n" + "\n".join(f"  - {i}" for i in recipe["ingredients"]))
    if recipe.get("steps"):
        parts.append("Steps (use these numbers for step_number):\n"
                     + "\n".join(f"  {n}. {s}" for n, s in enumerate(recipe["steps"], 1)))
    return "\n".join(parts)


def _history_text(conn, recipe_id, current_cook_id):
    """Previous finished cooks — what happened and how it went."""
    lines = []
    for cook in db.list_cooks(conn, recipe_id):
        if cook["id"] == current_cook_id or not cook["finished"]:
            continue
        bits = [cook["cooked_at"][:10]]
        if cook["rating"]:
            bits.append("★" * cook["rating"])
        if cook["verdict"]:
            bits.append(cook["verdict"])
        lines.append("- " + " · ".join(bits))
        if cook["notes"]:
            lines.append(f"    {cook['notes']}")
    return "\n".join(lines) or "(first time making this)"


def build_system(conn, cook, recipe):
    adjustments = db.list_adjustments(conn, recipe["id"], status="confirmed")
    adj_text = "\n".join(f"- [{a['kind']}] {a['text']}" for a in adjustments) or "(nothing yet)"
    # Suggestions already raised this session. Without these the model happily
    # re-suggests the same lesson in slightly different words every time the
    # topic comes up again.
    pending = db.pending_adjustments(conn, cook["id"])
    pending_text = "\n".join(f"- {a['text']}" for a in pending) or "(nothing yet)"
    return SYSTEM.format(
        recipe=_recipe_text(recipe),
        adjustments=adj_text,
        pending=pending_text,
        history=_history_text(conn, recipe["id"], cook["id"]),
    )


def _history_messages(conn, cook_id, limit=20):
    """Prior turns of this cook, oldest first. Photos are not re-sent — only the
    current question carries an image, which keeps a long session cheap."""
    out = []
    for m in db.list_messages(conn, cook_id)[-limit:]:
        if m["content"].strip():
            out.append({"role": m["role"], "content": m["content"]})
    return out


def ask(conn, cook_id, question, image_path=None):
    """Record the question, get an answer, record that too.

    Returns (answer_text, n_suggestions). The question is persisted BEFORE the
    API call, so a failure loses the answer but never the note — degrading to
    exactly the behaviour you'd get with no key at all.

    A thin drain of `ask_events` — the tool loop lives there and is not
    duplicated here, because two copies would drift and only one of them would
    get the next fix to the confirmed/applied dance.
    """
    for kind, payload in ask_events(conn, cook_id, question, image_path, stream=False):
        if kind == "done":
            return payload
    return None, 0


def ask_events(conn, cook_id, question, image_path=None, stream=True):
    """The cook chat as a stream of events.

    Yields ("text", delta) as the answer arrives and ("status", message) when a
    tool pass happens with nothing to show yet, then exactly one
    ("done", (answer_text, n_suggestions)).

    `stream=False` runs the identical loop with the blocking client and yields
    only the final ("done", ...) — that's what `ask` uses, so the no-JS form
    POST and the streaming endpoint can never disagree about what was saved.
    """
    cook = db.get_cook(conn, cook_id)
    recipe = db.get_recipe(conn, cook["recipe_id"])

    if not ai.available():
        yield ("done", (None, 0))
        return

    content = []
    if image_path and os.path.exists(image_path):
        with open(image_path, "rb") as fh:
            data = fh.read()
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": "image/jpeg",
                       "data": base64.standard_b64encode(data).decode()},
        })
    content.append({"type": "text", "text": question})

    messages = _history_messages(conn, cook_id)[:-1]   # drop the turn we just saved
    messages.append({"role": "user", "content": content})
    system = build_system(conn, cook, recipe)

    saved = 0
    text = ""
    # A turn that only calls the tool comes back with no text at all — you'd be
    # left staring at your own message. Feed the tool results back so the model
    # gets a chance to reply. Three passes, not two: a first call that saved only
    # a note needs one pass to be told, one to redo it properly, and one to answer.
    for attempt in range(3):
        if stream:
            # Every pass is streamed, not just the first: a pass that only called
            # the tool returns no text, and the real answer then arrives on the
            # NEXT one. The loop breaks as soon as a pass produces text, so no
            # answer is ever painted twice.
            text, calls, assistant_content = "", [], []
            for kind, payload in ai.chat_stream(
                system, messages, tools=[SUGGEST_TOOL], max_tokens=1500, effort="low",
            ):
                if kind == "text":
                    yield ("text", payload)
                elif kind == "done":
                    text, calls, assistant_content = payload
            if calls and not text:
                yield ("status", "saving that…")
        else:
            text, calls, assistant_content = ai.chat(
                system, messages, tools=[SUGGEST_TOOL], max_tokens=1500, effort="low",
            )
        if not calls:
            break

        results = []
        for call in calls:
            outcome = "saved"
            if call["name"] == "suggest_adjustment":
                data = call["input"]
                # Model-noticed lessons wait for review — it can misread "that was
                # worse" as an instruction. An explicit "add that to the recipe"
                # is the cook deciding, so that one applies immediately.
                permanent = bool(data.get("permanent"))
                step_no = data.get("step_number") or 0
                rewrite = (data.get("step_rewrite") or "").strip()
                added = db.add_adjustment(
                    conn, recipe["id"], data.get("text", ""),
                    kind=data.get("kind") or "technique",
                    cook_id=cook_id,
                    status="confirmed" if permanent else "suggested",
                    source="cook_chat",
                    ingredient_change=_ingredient_change(data),
                    step_index=step_no if (step_no and rewrite) else None,
                    step_revision=rewrite or None,
                )
                if permanent and added:
                    # `added` may be an EXISTING suggested row — saying "make that
                    # permanent" about something mentioned a minute ago dedupes to
                    # it. Promote it before applying, or the recipe gets amended by
                    # a row still sitting in the review queue and missing from the
                    # amendment history.
                    db.set_adjustment_status(conn, added, "confirmed")
                    changed = db.apply_adjustment(conn, added)
                    saved += 1
                    if changed:
                        outcome = "the recipe now says this"
                    else:
                        # The commonest failure: an ingredient change recorded as
                        # prose with the structured fields left empty. Say so
                        # plainly so it can correct itself in this same turn.
                        outcome = ("SAVED AS A NOTE ONLY — the recipe text did not change. "
                                   "If this adds, removes or swaps an INGREDIENT, call this "
                                   "tool again with adds_item (and removes, if replacing) "
                                   "filled in. If it changes HOW a step is done, call again "
                                   "with step_number and step_rewrite.")
                elif added:
                    saved += 1
                else:
                    outcome = ("already recorded — if they're asking you to put it in the "
                               "recipe and it still isn't there, call again with the "
                               "ingredient or step fields filled in")
            results.append({"type": "tool_result", "tool_use_id": call["id"],
                            "content": outcome})

        messages.append({"role": "assistant", "content": assistant_content})
        messages.append({"role": "user", "content": results})
        if text:
            break        # it answered and called the tool; no second pass needed

    yield ("done", ((text or "Got it."), saved))
