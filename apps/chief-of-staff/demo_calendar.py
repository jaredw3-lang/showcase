"""Demo mode only: a local stand-in for the shared iCloud calendar.

The real app writes calendar changes to iCloud (cal.py) and mirrors the
calendar back every few minutes (social.sync_calendar). The public demo has
no iCloud account, so in demo mode events are kept only in the app's own
database: adding, moving and deleting still work, and nothing is synced.
"""
import uuid


def install():
    import cal
    import social

    def create_event(collection_url, title, start_date, start_time=None, end_date=None,
                     end_time=None, place=None, notes=None, **_):
        uid = f"demo-{uuid.uuid4().hex[:12]}"
        return uid, f"demo://calendar/{uid}.ics", "1"

    cal.calendar_url = lambda name, cache=None: "demo://calendar/"
    cal.create_event = create_event
    cal.update_event = lambda href, title=None, place=None, when=None, notes=None: "2"
    cal.delete_event = lambda href, etag=None: None
    cal.sync = lambda conn, days_ahead=30: []
    social.sync_calendar = lambda conn, today=None, fetch_fn=None, sort_fn=None: (0, 0, 0)
    social.sync_if_stale = lambda conn, minutes=2: None
