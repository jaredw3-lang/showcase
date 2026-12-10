"""Cheap first pass for the email scan, powered by TypeSafe Jev.

Jev only decides whether each email is worth the generative extraction call.
It does not write task titles or dates: those are strings, and Jev is a typed
decision model rather than a text generator. The small surviving set goes to
the cheap email model in ai.py.

If TypeSafe is not configured or is temporarily unavailable, email_scan.py
falls back to sending the fresh messages directly to that cheap model. Mail is
never silently dropped because a second provider is down.
"""
import os
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

MODEL = os.environ.get("LIFE_TRIAGE_MODEL", "jev-latest")
THRESHOLD = float(os.environ.get("LIFE_TRIAGE_THRESHOLD", "0.30"))
BATCH = 12
CONCURRENCY = 8
TIMEOUT = 4.0
RETRY_DEADLINE = 9.0


def available():
    return bool(os.environ.get("TYPESAFE_API_KEY"))


def _example_rows(rows):
    return [
        {"title": row["title"], "source": row["source_desc"] or "not stated"}
        for row in (rows or [])
    ]


def _email(mail):
    return {
        "id": mail["id"],
        "from": mail.get("from") or "not stated",
        "date": mail.get("date") or "not stated",
        "subject": mail.get("subject") or "(no subject)",
        "snippet": (mail.get("snippet") or "")[:600],
    }


def _question(path):
    from typesafe_sdk import Noul, NoulCriteria

    return Noul(
        instructions={
            "question": (
                f"Does the email at `{path}` contain a genuine personal commitment "
                "that the owner still needs to act on?"
            ),
            "how_to_judge": [
                "A commitment requires a concrete action and has a consequence if missed: "
                "for example a bill due, appointment to attend or confirm, form to return, "
                "RSVP, renewal, expiry, delivery needing action, or explicit awaited reply.",
                "Return false for marketing, newsletters, promotions, receipts, order "
                "confirmations with nothing left to do, completed events, statements merely "
                "being available, automated reports, and anything whose only action is reading.",
                "Use accepted_examples and dismissed_examples as strong evidence of this "
                "owner's preferences. Return false when it duplicates existing_titles.",
                "When evidence of an obligation is vague, prefer false. Suggestions are meant "
                "to be useful enough that the owner keeps trusting the list.",
            ],
        },
        criteria=NoulCriteria(
            true="The owner has a real, still-open action with a consequence if ignored.",
            false="The email is informational, promotional, already completed, duplicative, or optional.",
        ),
    )


def score(emails, today, rejected=None, accepted=None, existing=None):
    """Return {Message-ID: probability of a genuine commitment}."""
    if not emails:
        return {}
    if not available():
        raise RuntimeError("TYPESAFE_API_KEY is not set")

    import httpx2
    from typesafe_sdk import RetryPolicy, TypeSafeClient

    http = httpx2.Client(
        timeout=TIMEOUT,
        limits=httpx2.Limits(
            max_connections=CONCURRENCY * 2,
            max_keepalive_connections=CONCURRENCY * 2,
        ),
    )
    client = TypeSafeClient(
        model=MODEL,
        http_client=http,
        retry=RetryPolicy(
            max_retries=1,
            backoff_initial=0.3,
            timeout=RETRY_DEADLINE,
        ),
    )
    context = {
        "today": today,
        "accepted_examples": _example_rows(accepted),
        "dismissed_examples": _example_rows(rejected),
        "existing_titles": list(existing or []),
    }
    chunks = [emails[i:i + BATCH] for i in range(0, len(emails), BATCH)]

    def one(chunk):
        state = dict(context)
        state["emails"] = [_email(mail) for mail in chunk]
        response = client.system_one(
            state=state,
            questions={
                f"commitment_{i}": _question(f"emails[{i}]")
                for i in range(len(chunk))
            },
        )
        return {
            mail["id"]: response.nouls[f"commitment_{i}"].noul
            for i, mail in enumerate(chunk)
        }

    scores = {}
    try:
        with ThreadPoolExecutor(max_workers=CONCURRENCY, thread_name_prefix="email-triage") as pool:
            for part in pool.map(one, chunks):
                scores.update(part)
    finally:
        http.close()
    return scores


def select(emails, today, rejected=None, accepted=None, existing=None):
    """Return (candidates, scores), retaining probabilities at/above threshold."""
    scores = score(emails, today, rejected, accepted, existing)
    return [mail for mail in emails if scores.get(mail["id"], 0.0) >= THRESHOLD], scores
