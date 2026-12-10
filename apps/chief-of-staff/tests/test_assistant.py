"""Sam's in-app assistant and view: python3 -m unittest tests.test_assistant

Claude is replaced by a script of canned responses; iCloud by FakeICloud."""
import datetime
import json
import os
import sys
import tempfile
import unittest

os.environ.setdefault("LIFE_DB", os.path.join(tempfile.mkdtemp(), "life.db"))
os.environ.setdefault("SOCIAL_NOTES", os.path.join(tempfile.mkdtemp(), "social.md"))
os.environ.setdefault("TRAVEL_NOTES", os.path.join(tempfile.mkdtemp(), "travel.md"))
os.environ["ICLOUD_APP_PASSWORD"] = ""
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import assistant  # noqa: E402
import db  # noqa: E402
from tests.test_calendar import FakeICloud  # noqa: E402

DAY = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()


class Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def model_dump(self, exclude_none=False):
        return dict(self.__dict__)


def text(t):
    return Block(type="text", text=t)


def tool(name, **args):
    tool.n = getattr(tool, "n", 0) + 1
    return Block(type="tool_use", id=f"t{tool.n}", name=name, input=args)


class Script:
    """Hands out canned responses in order and records what it was sent."""
    def __init__(self, *turns):
        self.turns, self.seen = list(turns), []

    def __call__(self, messages, system):
        self.seen.append((json.loads(json.dumps(messages)), system))
        content = self.turns.pop(0)
        stop = "tool_use" if any(b.type == "tool_use" for b in content) else "end_turn"
        return Block(content=content, stop_reason=stop)


class AssistantTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.conn = db.init()
        FakeICloud().install(self)
        self.sent = []
        self.dinner = db.add_social(self.conn, source="calendar", cal_key="d", title="Dinner with Marco",
                                    start_date=DAY, end_date=DAY, start_time="19:00",
                                    end_time="21:00", cal_href="https://cal.test/d.ics")

    def tearDown(self):
        self.conn.close()

    def ask(self, script, words, chat_id=None):
        return assistant.ask(self.conn, "sam", words, context="Calendar tab", chat_id=chat_id,
                             call=script, notify=self.sent.append)

    def test_moves_an_event_tells_her_and_tells_alex(self):
        script = Script([tool("list_calendar", start_date=DAY, days=1)],
                        [tool("change_event", id=self.dinner, start_time="19:30")],
                        [text("Done: moved Dinner with Marco to 7:30–9:30pm.")])
        out = self.ask(script, "move dinner with jimmy to 7:30")
        self.assertEqual((out["reply"], out["changed"]), ("Done: moved Dinner with Marco to 7:30–9:30pm.", True))
        row = db.get_social(self.conn, self.dinner)
        self.assertEqual((row["start_time"], row["end_time"]), ("19:30", "21:30"))   # kept 2h
        listed = script.seen[1][0][-1]["content"][0]["content"]
        self.assertIn(f"#{self.dinner}", listed)                                    # saw the id
        self.assertIn("On the page: Calendar tab", script.seen[0][0][0]["content"])
        self.assertIn("talking to Sam", script.seen[0][1])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Sam (in the app): moved Dinner with Marco from", self.sent[0])
        self.assertIn("Sam: moved", assistant.recent(self.conn)[0]["detail"])

    def test_a_question_then_her_answer_continue_one_chat(self):
        first = self.ask(Script([text("Which dinner, Friday's or Saturday's?")]), "move dinner")
        self.assertFalse(first["changed"])
        self.assertEqual(self.sent, [])
        script = Script([text("OK, leaving it.")])
        second = self.ask(script, "never mind", chat_id=first["chat_id"])
        self.assertEqual(second["chat_id"], first["chat_id"])
        sent = script.seen[0][0]
        self.assertEqual([m["role"] for m in sent], ["user", "assistant", "user"])

    def test_a_tool_error_goes_back_to_claude_not_to_her(self):
        script = Script([tool("change_event", id=999, title="x")],
                        [text("I couldn't find that event.")])
        out = self.ask(script, "rename it")
        result = script.seen[1][0][-1]["content"][0]
        self.assertTrue(result["is_error"])
        self.assertEqual((out["reply"], out["changed"]), ("I couldn't find that event.", False))

    def test_trip_tools(self):
        trip = db.add_trip(self.conn, "San Diego", start_date=DAY, end_date=DAY)
        script = Script([tool("update_trip", id=trip, no_stay_needed=True)], [text("Done.")])
        self.ask(script, "no hotel needed in san diego")
        self.assertEqual(db.get_trip(self.conn, trip)["no_stay"], 1)
        self.assertIn("San Diego", self.sent[0])

    def test_her_bot_is_named_in_alexs_line(self):
        script = Script([tool("mark_plan", id=self.dinner, who="sam")], [text("Done.")])
        assistant.ask(self.conn, "sam", "that's just me", call=script,
                      notify=self.sent.append, via="via her bot")
        self.assertTrue(self.sent[0].startswith("📅 Sam (via her bot): "))

    def test_alex_using_it_isnt_sent_to_himself(self):
        script = Script([tool("mark_plan", id=self.dinner, who="alex")], [text("Done.")])
        assistant.ask(self.conn, "alex", "that's just me", call=script, notify=self.sent.append)
        self.assertEqual(self.sent, [])
        self.assertEqual(db.get_social(self.conn, self.dinner)["who"], "alex")


class SamViewTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init().close()
        import app
        self.app = app
        app.app.config["TESTING"] = True
        self.client = app.app.test_client()
        conn = db.connect()
        db.set_kv(conn, "social_synced_at",
                  datetime.datetime.now().astimezone().isoformat(timespec="minutes"))

    def login(self, user=None):
        with self.client.session_transaction() as s:
            s["in"] = True
            if user:
                s["user"] = user

    def test_alex_can_preview_her_version(self):
        self.login()
        self.client.get("/view-as/sam")
        page = self.client.get("/calendar").get_data(as_text=True)
        self.assertIn("ask-box", page)
        self.assertIn("Back to your view", page)
        self.assertNotIn(">Inbox", page)
        mine = self.client.get("/view-as/alex", follow_redirects=True).get_data(as_text=True)
        self.assertIn(">Inbox", mine)
        self.assertNotIn("icon-sam.png", mine)

    def test_alex_gets_the_same_in_app_box(self):
        # Alex, 2026-10-19: answer in the box, don't send it to Telegram.
        self.login()
        for page in ("/calendar", "/social", "/travel"):
            body = self.client.get(page).get_data(as_text=True)
            self.assertIn("ask-box", body, page)
            self.assertNotIn("replies in Telegram", body, page)

    def test_sam_sees_only_her_tabs(self):
        self.login("sam")
        self.assertIn("/calendar", self.client.get("/").headers["Location"])
        self.assertIn("/calendar", self.client.get("/projects").headers["Location"])
        self.assertIn("/calendar", self.client.post("/travel/scan").headers["Location"])
        for page in ("/calendar", "/social", "/travel"):
            body = self.client.get(page).get_data(as_text=True)
            self.assertIn("ask-box", body, page)
            self.assertNotIn("Check email now", body)
            self.assertIn("icon-sam.png", body)            # her W home-screen icon
        self.client.get("/view-as/alex")                    # she can't switch to his
        self.assertIn("/calendar", self.client.get("/").headers["Location"])

    def test_her_password_signs_her_in_as_sam(self):
        os.environ["LIFE_PASSWORD"], os.environ["PARTNER_PASSWORD"] = "jp", "hp"
        try:
            self.client.post("/login", data={"password": "hp"})
            with self.client.session_transaction() as s:
                self.assertEqual(s.get("user"), "sam")
        finally:
            os.environ.pop("LIFE_PASSWORD"); os.environ.pop("PARTNER_PASSWORD")

    def test_ask_endpoint(self):
        self.login("sam")
        calls = []
        orig = assistant.ask
        assistant.ask = lambda conn, user, text, **kw: calls.append((user, text, kw["context"])) or {
            "reply": "Done.", "chat_id": 1, "changed": True}
        try:
            out = self.client.post("/assistant/ask", json={"text": "hi", "context": "Social tab"}).get_json()
        finally:
            assistant.ask = orig
        self.assertEqual(out["reply"], "Done.")
        self.assertEqual(calls, [("sam", "hi", "Social tab")])

    def test_her_bot_says_who_it_is(self):
        self.login("sam")
        seen = []
        orig = assistant.ask
        assistant.ask = lambda conn, user, text, **kw: seen.append(kw["via"]) or {
            "reply": "ok", "chat_id": 1, "changed": False}
        try:
            self.client.post("/assistant/ask", json={"text": "hi", "via": "her bot"})
            self.client.post("/assistant/ask", json={"text": "hi", "via": "anything else"})
        finally:
            assistant.ask = orig
        self.assertEqual(seen, ["via her bot", "in the app"])


if __name__ == "__main__":
    unittest.main()
