"""Point every test at a scratch database before any app module is imported.

test_cos.py and test_projects.py set LIFE_DB themselves, but db.DB_PATH is read
once at import. When pytest collected test_ai.py first, db was already imported
with the real path, and their tearDown's os.remove(db.DB_PATH) deleted the live
data/life.db (2026-10-11; restored from the droplet copy). conftest.py loads
before any test module, so the override always wins.
"""
import os
import tempfile

os.environ["LIFE_DB"] = os.path.join(tempfile.mkdtemp(), "life.db")
# The travel notes file goes to ~/ai-memory for real; never from a test.
os.environ["TRAVEL_NOTES"] = os.path.join(tempfile.mkdtemp(), "travel.md")
os.environ["SOCIAL_NOTES"] = os.path.join(tempfile.mkdtemp(), "social.md")
# Never reach the real iCloud calendar from a test (cos and app load .env,
# which doesn't override variables already set, even to "").
os.environ["ICLOUD_APP_PASSWORD"] = ""
os.environ["CALENDAR_ICS_URLS"] = ""
# The bot's reminders file is real data in ~/ai-memory; tests read an empty one.
os.environ["BOT_REMINDERS"] = os.path.join(tempfile.mkdtemp(), "reminders.json")
