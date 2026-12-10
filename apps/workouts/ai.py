"""The one place that talks to a model. Trimmed from Recipe Book' ai.py —
chat and streamed chat only, since nothing here extracts from photos yet.

The system prompt is cache_control'd: it carries the whole program, the
reference pages, the learnings and recent history, and re-sending that uncached
on every mid-set question is most of what a session would otherwise cost.

Config (.env):
    ANTHROPIC_API_KEY=...
    COACH_MODEL=claude-opus-5-5
    EXTRACT_MODEL=claude-sonnet-5
"""
import os

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

COACH_MODEL = os.environ.get("COACH_MODEL", "claude-opus-5-5")
# Turning a pasted artifact into program rows: accuracy matters (a wrong dose
# gets followed for weeks), but it's one call per import, not per set.
EXTRACT_MODEL = os.environ.get("EXTRACT_MODEL", "claude-sonnet-5")


class AIError(RuntimeError):
    """Anything that went wrong talking to the model. Message is user-safe."""


class AIUnavailable(AIError):
    """No credentials configured. The app stays usable without them — the chat
    degrades to a notes field."""


def available():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _client():
    if not available():
        raise AIUnavailable("No ANTHROPIC_API_KEY set — add one to .env to use the coach.")
    import anthropic
    return anthropic.Anthropic()


def _text_of(resp):
    """stop_reason is checked BEFORE touching content: on a refusal the content
    list can be empty and indexing it would raise something unhelpful."""
    if getattr(resp, "stop_reason", None) == "refusal":
        raise AIError("The model declined to answer that one.")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def _kwargs(system, messages, tools, model, max_tokens, effort):
    kwargs = {
        "model": model or COACH_MODEL,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
        "output_config": {"effort": effort},
    }
    if tools:
        kwargs["tools"] = tools
    return kwargs


def chat(system, messages, tools=None, model=None, max_tokens=2000, effort="low"):
    """One turn. Returns (text, tool_calls, assistant_content). Never runs a tool
    itself — persistence decisions stay with the caller."""
    try:
        resp = _client().messages.create(**_kwargs(system, messages, tools, model, max_tokens, effort))
    except AIUnavailable:
        raise
    except Exception as e:
        raise AIError(f"{type(e).__name__}: {e}") from e
    calls = [{"name": b.name, "input": b.input, "id": b.id}
             for b in resp.content if b.type == "tool_use"]
    return _text_of(resp), calls, resp.content


def chat_stream(system, messages, tools=None, model=None, max_tokens=2000, effort="low"):
    """The same turn as `chat`, streamed. Yields ("text", delta) chunks, then one
    ("done", (text, calls, assistant_content))."""
    client = _client()
    try:
        with client.messages.stream(**_kwargs(system, messages, tools, model, max_tokens, effort)) as s:
            for delta in s.text_stream:
                yield ("text", delta)
            resp = s.get_final_message()
    except Exception as e:
        raise AIError(f"{type(e).__name__}: {e}") from e
    calls = [{"name": b.name, "input": b.input, "id": b.id}
             for b in resp.content if b.type == "tool_use"]
    yield ("done", (_text_of(resp), calls, resp.content))


def extract_json(prompt, schema, model=None, max_tokens=16000):
    """Structured output: returns a dict guaranteed to match `schema`."""
    import json
    client = _client()
    chosen = model or EXTRACT_MODEL

    def create(with_effort):
        cfg = {"format": {"type": "json_schema", "schema": schema}}
        if with_effort:
            cfg["effort"] = "medium"
        return client.messages.create(model=chosen, max_tokens=max_tokens, output_config=cfg,
                                      messages=[{"role": "user", "content": prompt}])

    try:
        resp = create(True)
    except Exception as e:
        # Not every model accepts `effort` (Haiku 4.5 400s on it) — let the API decide.
        if "does not support the effort parameter" not in str(e):
            raise AIError(f"{type(e).__name__}: {e}") from e
        try:
            resp = create(False)
        except Exception as e2:
            raise AIError(f"{type(e2).__name__}: {e2}") from e2
    text = _text_of(resp)
    if not text:
        raise AIError("The model returned nothing.")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise AIError(f"Could not parse the model's response: {e}") from e
