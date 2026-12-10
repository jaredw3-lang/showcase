"""The one place that talks to a model.

Two entry points — `extract_json` and `chat` — with every provider detail behind
them, so adding another provider later is a new adapter rather than a rewrite.

This is a SEAM, not a portability guarantee. The Claude adapter uses prompt
caching, tool loops and structured outputs, none of which live in the
Anthropic-OpenAI intersection, and all of which are why a cook session costs a
cent instead of a dime. Designing to the intersection today would cost real
money and capability for a portability that may never be exercised. A future
adapter implements the same two functions its own way.

THREE MODELS, SPLIT BY WHAT A MISTAKE COSTS — not by what a call looks like.
Measured over the first nine days: extraction was 65% of all spend, calorie
estimates 19%, and the cook chat only 15%. Every text-only job was riding the
expensive vision model, which is where the waste was.

    EXTRACTION_MODEL  anything that PRODUCES OR EDITS A RECIPE: cookbook photos,
                      PDF scans, URL and conversation imports, prose amendments.
                      A wrong quantity here is followed months later with the
                      book back on the shelf, so this tier buys accuracy.
    CHEAP_MODEL       DERIVED data that is visible and correctable: calorie
                      estimates, splitting ingredient lines into qty/unit/item,
                      the extras pass. Wrong here is obvious and cheap to fix.
    COOK_MODEL        the interactive mid-cook chat. Left on the top tier
                      deliberately: its system prompt is cache_control'd, which
                      is what makes a follow-up question $0.005 instead of 3.7x
                      that, so the cheap-model saving would be swallowed anyway.

Config (.env):
    AI_PROVIDER=anthropic
    EXTRACTION_MODEL=claude-sonnet-5    recipe in, recipe out — accuracy tier
    CHEAP_MODEL=claude-haiku-4-5        derived, correctable data
    COOK_MODEL=claude-opus-5            interactive, and prompt-cached
"""
import base64
import os

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

PROVIDER = os.environ.get("AI_PROVIDER", "anthropic")
EXTRACTION_MODEL = os.environ.get("EXTRACTION_MODEL", "claude-sonnet-5")
CHEAP_MODEL = os.environ.get("CHEAP_MODEL", "claude-haiku-4-5")
COOK_MODEL = os.environ.get("COOK_MODEL", "claude-opus-5")


class AIError(RuntimeError):
    """Anything that went wrong talking to the model. Message is user-safe."""


class AIUnavailable(AIError):
    """No credentials configured. The app must stay usable without them —
    every caller catches this and falls back to a manual path."""


def available():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


# ---------------------------------------------------------------- anthropic

def _client():
    if not available():
        raise AIUnavailable(
            "No ANTHROPIC_API_KEY set — add one to .env to use extraction and chat."
        )
    import anthropic
    return anthropic.Anthropic()


def _image_block(data, mime="image/jpeg"):
    return {"type": "image",
            "source": {"type": "base64", "media_type": mime,
                       "data": base64.standard_b64encode(data).decode()}}


def _document_block(data):
    """A PDF goes up as a `document`, not an `image`. The model reads both the
    text layer and a rendered picture of every page, so a scanned cookbook page
    transcribes better this way than the same page photographed."""
    return {"type": "document",
            "source": {"type": "base64", "media_type": "application/pdf",
                       "data": base64.standard_b64encode(data).decode()}}


def _attachment_block(data, mime):
    return _document_block(data) if mime == "application/pdf" \
        else _image_block(data, mime)


def _text_of(resp):
    """Pull the text out of a response, refusing safely.

    stop_reason must be checked BEFORE touching content: on a refusal the
    content list can be empty and indexing it would raise something unhelpful.
    Not using the `fallbacks` parameter — it guards against cyber/bio classifier
    trips, which recipe text will not produce."""
    if getattr(resp, "stop_reason", None) == "refusal":
        raise AIError("The model declined to answer that one.")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def extract_json(prompt, schema, attachments=None, model=None, max_tokens=8000):
    """Structured extraction. Returns a dict guaranteed to match `schema`.

    `attachments` is a list of (bytes, mime) — images, or a PDF. Their blocks go
    BEFORE the instruction, which is the documented ordering for both vision and
    document requests.
    """
    import json
    client = _client()

    content = [_attachment_block(data, mime) for data, mime in (attachments or [])]
    content.append({"type": "text", "text": prompt})

    chosen = model or EXTRACTION_MODEL

    def create(with_effort):
        # max_tokens caps thinking + output together on models where thinking is
        # on by default — hence the headroom.
        output_config = {"format": {"type": "json_schema", "schema": schema}}
        if with_effort:
            output_config["effort"] = "medium"
        return client.messages.create(
            model=chosen, max_tokens=max_tokens, output_config=output_config,
            messages=[{"role": "user", "content": content}],
        )

    try:
        resp = create(True)
    except Exception as e:
        # `effort` is not universal — Haiku 4.5 rejects it outright with a 400,
        # which is how the cheap tier first broke. Retry without it rather than
        # keeping a list of which models accept what: the API is the authority,
        # and a hardcoded list goes stale the next time a model ships.
        if "does not support the effort parameter" in str(e):
            try:
                resp = create(False)
            except Exception as e2:
                raise AIError(f"{type(e2).__name__}: {e2}") from e2
        else:
            raise AIError(f"{type(e).__name__}: {e}") from e

    text = _text_of(resp)
    if not text:
        raise AIError("The model returned nothing.")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise AIError(f"Could not parse the model's response: {e}") from e


def chat(system, messages, tools=None, model=None, max_tokens=2000, effort="low"):
    """One conversational turn. Returns (text, tool_calls, assistant_content).

    `tool_calls` is a list of {name, input, id} the caller executes itself — this
    function never runs a tool, so persistence decisions stay with the caller.
    `assistant_content` is the raw content list, which the caller appends back to
    `messages` (along with tool_result blocks) to continue after running tools.

    The system prompt is cached: it carries the whole recipe and its adjustments,
    and re-sending that uncached on every question is most of what a cook session
    would otherwise cost.
    """
    client = _client()
    kwargs = {
        "model": model or COOK_MODEL,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system,
                    "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
        "output_config": {"effort": effort},
    }
    if tools:
        kwargs["tools"] = tools

    try:
        resp = client.messages.create(**kwargs)
    except Exception as e:
        raise AIError(f"{type(e).__name__}: {e}") from e

    text = _text_of(resp)
    calls = [{"name": b.name, "input": b.input, "id": b.id}
             for b in resp.content if b.type == "tool_use"]
    return text, calls, resp.content


def chat_stream(system, messages, tools=None, model=None, max_tokens=2000, effort="low"):
    """The same turn as `chat`, delivered as it arrives instead of all at once.

    Yields ("text", delta) for each chunk, then exactly one
    ("done", (text, calls, assistant_content)) carrying the identical triple
    `chat` returns — so the caller can paint tokens as they land and still run
    the tool loop afterwards from the same result.

    Worth the duplication: the answer is unchanged, but the cook stops staring
    at a dead page for fifteen seconds waiting for it.
    """
    client = _client()
    kwargs = {
        "model": model or COOK_MODEL,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system,
                    "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
        "output_config": {"effort": effort},
    }
    if tools:
        kwargs["tools"] = tools

    try:
        with client.messages.stream(**kwargs) as stream:
            for delta in stream.text_stream:
                yield ("text", delta)
            resp = stream.get_final_message()
    except Exception as e:
        raise AIError(f"{type(e).__name__}: {e}") from e

    calls = [{"name": b.name, "input": b.input, "id": b.id}
             for b in resp.content if b.type == "tool_use"]
    yield ("done", (_text_of(resp), calls, resp.content))


def usage_note(resp):
    """Cache effectiveness, for when costs look wrong. cache_read at zero across
    repeated questions in one session means something is invalidating the prefix."""
    u = resp.usage
    return (f"in={u.input_tokens} cache_read={u.cache_read_input_tokens} "
            f"cache_write={u.cache_creation_input_tokens} out={u.output_tokens}")
