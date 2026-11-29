"""Google Calendar, without OAuth (so it works locally AND on Streamlit Cloud with zero setup):

  - Pip -> Google: an "Add to Google Calendar" link per event (Google's event-template URL),
    plus a one-click .ics export of everything Pip knows (Google Calendar: Settings -> Import).
  - Google -> Pip: paste your calendar's "Secret address in iCal format" (Google Calendar ->
    Settings -> your calendar -> Integrate calendar), or upload an exported .ics file.
    Repeating events are expanded. These show up read-only in My week.

The secret address is only kept in the browser session, never written to disk, and we only
fetch https URLs on calendar.google.com (so the server can't be pointed at anything else).
"""
import hashlib
import uuid
from datetime import date, datetime, timedelta
from urllib.parse import urlencode, urlparse
import ssl
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

GCAL_HOSTS = {"calendar.google.com"}
MAX_BYTES = 5_000_000


class CalendarError(Exception):
    pass


# ---------------- Pip -> Google ----------------
def add_link(title: str, start: datetime | date, minutes: int = 0, details: str = "") -> str:
    """Google's 'create event' page, pre-filled. Timed events use the viewer's own timezone."""
    if isinstance(start, datetime):
        end = start + timedelta(minutes=minutes or 30)
        dates = f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}"
    else:  # all-day (end date is exclusive)
        dates = f"{start:%Y%m%d}/{start + timedelta(days=1):%Y%m%d}"
    q = {"action": "TEMPLATE", "text": title or "Pip event", "dates": dates,
         "details": (details + "\n\nAdded from Pip, your tiny study buddy.").strip()}
    return "https://calendar.google.com/calendar/render?" + urlencode(q)


def link_for(e: dict) -> str:
    start = e["time"] or e["day"]
    title = e["title"] if e["kind"] != "Deadline" else f"Due: {e['title']}"
    return add_link(title, start, e.get("minutes") or (0 if e["kind"] == "Deadline" else 30), e.get("detail", ""))


def _esc(t: str) -> str:
    return (t or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def export_ics(events: list) -> bytes:
    """All Pip events (not ones imported from Google) as one calendar file."""
    now = datetime.now().strftime("%Y%m%dT%H%M%S")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Pip//pip-tidalbyte-2026//EN", "X-WR-CALNAME:Pip"]
    for e in events:
        if e.get("src") == "google":
            continue
        uid = hashlib.sha1(f"{e.get('src')}:{e.get('id')}:{e['title']}:{e['day']}".encode()).hexdigest()
        lines += ["BEGIN:VEVENT", f"UID:{uid}@pip-tidalbyte-2026", f"DTSTAMP:{now}"]
        if e["time"]:
            mins = e.get("minutes") or (15 if e["kind"] in ("Deadline", "Pip check-in") else 30)
            lines += [f"DTSTART:{e['time']:%Y%m%dT%H%M%S}", f"DTEND:{e['time'] + timedelta(minutes=mins):%Y%m%dT%H%M%S}"]
        else:
            lines += [f"DTSTART;VALUE=DATE:{e['day']:%Y%m%d}", f"DTEND;VALUE=DATE:{e['day'] + timedelta(days=1):%Y%m%d}"]
        title = f"Due: {e['title']}" if e["kind"] == "Deadline" else e["title"]
        lines += [f"SUMMARY:{_esc(title)}", f"DESCRIPTION:{_esc(e.get('detail', ''))}", "END:VEVENT"]
    lines += ["END:VCALENDAR", ""]
    return "\r\n".join(lines).encode()


# ---------------- Google -> Pip ----------------
def check_url(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    u = urlparse(url)
    if u.scheme != "https" or (u.hostname or "").lower() not in GCAL_HOSTS:
        raise CalendarError("That doesn't look like a Google Calendar address. It should start with "
                            "https://calendar.google.com/calendar/ical/")
    return url


class _GoogleOnlyRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = (urlparse(newurl).hostname or "").lower()
        if urlparse(newurl).scheme != "https" or not (host == "google.com" or host.endswith(".google.com")):
            raise CalendarError("That calendar address tried to send Pip somewhere other than Google.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _ssl_context():
    try:  # some Python installs (e.g. python.org on macOS) ship without root certificates
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


_OPENER = build_opener(_GoogleOnlyRedirects, HTTPSHandler(context=_ssl_context()))


def fetch(url: str) -> bytes:
    url = check_url(url)
    try:
        with _OPENER.open(Request(url, headers={"User-Agent": "Pip-study-buddy/1.0"}), timeout=15) as r:
            data = r.read(MAX_BYTES + 1)
    except CalendarError:
        raise
    except Exception as e:  # network, 404 (address reset), etc.
        raise CalendarError(f"Couldn't load that calendar ({str(e)[:120]}). If you reset the secret address, "
                            "copy the new one.") from e
    if len(data) > MAX_BYTES:
        raise CalendarError("That calendar is too big to load.")
    return data


def _local(v):
    """icalendar value -> naive local datetime, or a date for all-day events."""
    if isinstance(v, datetime):
        return v.astimezone().replace(tzinfo=None) if v.tzinfo else v
    return v


def parse(data: bytes, start: date, end: date) -> list[dict]:
    """Events between start and end (repeats expanded) as {id, day, time, title, detail, calendar}."""
    try:
        import icalendar
        import recurring_ical_events
        cal = icalendar.Calendar.from_ical(data)
    except ImportError as e:
        raise CalendarError("Calendar support needs: pip install -r requirements.txt") from e
    except Exception as e:
        raise CalendarError(f"That file isn't a calendar Pip can read ({str(e)[:100]}).") from e
    name = str(cal.get("X-WR-CALNAME") or "Google Calendar")
    out = []
    for comp in recurring_ical_events.of(cal).between(start, end + timedelta(days=1)):
        s = comp.get("DTSTART")
        if s is None:
            continue
        s = _local(s.dt)
        e_ = comp.get("DTEND")
        e_ = _local(e_.dt) if e_ is not None else None
        timed = isinstance(s, datetime)
        mins = int((e_ - s).total_seconds() // 60) if timed and isinstance(e_, datetime) else 0
        where = str(comp.get("LOCATION") or "")
        detail = " · ".join(x for x in [f"{mins} min" if mins else "", where, name] if x)
        out.append({"id": f"{comp.get('UID', uuid.uuid4())}:{s}", "day": s.date() if timed else s,
                    "time": s if timed else None, "title": str(comp.get("SUMMARY") or "Busy"),
                    "detail": detail, "calendar": name, "minutes": mins})
    out.sort(key=lambda x: (x["day"], x["time"] or datetime.min))
    return out
