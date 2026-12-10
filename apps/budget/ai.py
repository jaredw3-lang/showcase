"""The one place that talks to a model. Trimmed from Workouts' ai.py: chat and
streamed chat only.

Config (.env):
    ANTHROPIC_API_KEY=...
    CHAT_MODEL=claude-opus-5-5
"""
import os

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

CHAT_MODEL = os.environ.get("CHAT_MODEL", "claude-opus-5-5")


class AIError(RuntimeError):
    """Anything that went wrong talking to the model. Message is user-safe."""


class AIUnavailable(AIError):
    """No credentials configured. The rest of the app works without them."""


def available():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _client():
    if not available():
        raise AIUnavailable("No ANTHROPIC_API_KEY set — add one to .env to use the chat.")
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
        "model": model or CHAT_MODEL,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": messages,
        "output_config": {"effort": effort},
    }
    if tools:
        kwargs["tools"] = tools
    return kwargs


def _calls(resp):
    return [{"name": b.name, "input": b.input, "id": b.id}
            for b in resp.content if b.type == "tool_use"]


def chat(system, messages, tools=None, model=None, max_tokens=2000, effort="low"):
    """One turn. Returns (text, tool_calls, assistant_content). Never runs a tool
    itself — persistence decisions stay with the caller."""
    try:
        resp = _client().messages.create(**_kwargs(system, messages, tools, model, max_tokens, effort))
    except AIUnavailable:
        raise
    except Exception as e:
        raise AIError(f"{type(e).__name__}: {e}") from e
    return _text_of(resp), _calls(resp), resp.content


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
    yield ("done", (_text_of(resp), _calls(resp), resp.content))
