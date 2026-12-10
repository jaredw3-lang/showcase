import json
import types
import unittest
from unittest import mock

import ai


class FakeMessages:
    def __init__(self, body):
        self.body = body
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return types.SimpleNamespace(
            stop_reason="end_turn",
            content=[types.SimpleNamespace(type="text", text=json.dumps(self.body))],
        )


class HaikuCompatibilityTests(unittest.TestCase):
    def _client(self, body):
        messages = FakeMessages(body)
        return types.SimpleNamespace(messages=messages), messages

    def test_commitment_classifier_does_not_send_effort(self):
        client, messages = self._client({"commitments": []})
        email = {"id": "<one>", "from": "a@example.com", "date": "2026-09-20",
                 "subject": "Hello", "snippet": "Nothing to do."}
        with mock.patch.object(ai, "_client", return_value=client):
            ai.find_commitments([email], "2026-09-20")
        self.assertNotIn("effort", messages.calls[0]["output_config"])

    def test_completion_classifier_does_not_send_effort(self):
        client, messages = self._client({"completions": []})
        email = {"id": "<one>", "from": "a@example.com", "date": "2026-09-20",
                 "subject": "Receipt", "snippet": "Paid."}
        task = {"id": 1, "title": "Pay bill", "area": "Money", "due_date": None}
        with mock.patch.object(ai, "_client", return_value=client):
            ai.find_completions([email], [task], "2026-09-20")
        self.assertNotIn("effort", messages.calls[0]["output_config"])

    def test_capture_parser_uses_cheap_model_without_effort(self):
        client, messages = self._client({
            "title": "Call the vet", "due_date": "2026-09-21", "due_time": None,
        })
        with mock.patch.object(ai, "_client", return_value=client):
            ai.parse_capture("Call the vet tomorrow", "2026-09-20")
        call = messages.calls[0]
        self.assertEqual(call["model"], ai.CAPTURE_MODEL)
        self.assertNotIn("effort", call["output_config"])

    def test_capture_splitter_uses_cheap_model_without_effort(self):
        client, messages = self._client({"items": ["Call the vet", "Pay rent"]})
        with mock.patch.object(ai, "_client", return_value=client):
            ai.split_capture("Call the vet and pay rent", "2026-09-20")
        call = messages.calls[0]
        self.assertEqual(call["model"], ai.CAPTURE_MODEL)
        self.assertNotIn("effort", call["output_config"])


if __name__ == "__main__":
    unittest.main()
