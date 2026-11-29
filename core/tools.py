"""Tools the agent can call. Each returns a JSON-able dict the UI can show."""
import json
import uuid
from datetime import datetime, timedelta

from . import config

CHECKINS = config.DATA_DIR / "checkins.json"


def _parse_time(s: str | None) -> datetime:
    if s:
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime(s[:19], fmt)
            except ValueError:
                continue
    # default: next half hour
    now = datetime.now().replace(second=0, microsecond=0)
    return now + timedelta(minutes=30 - now.minute % 30)


def make_first_step(task: str, step: str, minutes: int = 10) -> dict:
    minutes = max(2, min(int(minutes or 10), 25))
    return {"type": "first_step", "task": task, "step": step, "minutes": minutes}


def _write_ics(path, title: str, dt: datetime, minutes: int, note: str = "", uid: str | None = None) -> None:
    end = dt + timedelta(minutes=int(minutes or 25))
    fmt = "%Y%m%dT%H%M%S"
    clean = lambda t: (t or "").replace("\r", " ").replace("\n", " ")  # one line per field
    ics = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Pip//pip-tidalbyte-2026//EN",
        "BEGIN:VEVENT", f"UID:{uid or uuid.uuid4()}@pip-tidalbyte-2026",
        f"DTSTAMP:{datetime.now().strftime(fmt)}",
        f"DTSTART:{dt.strftime(fmt)}", f"DTEND:{end.strftime(fmt)}",
        f"SUMMARY:{clean(title)}", f"DESCRIPTION:{clean(note)}",
        "BEGIN:VALARM", "TRIGGER:-PT5M", "ACTION:DISPLAY", "DESCRIPTION:Pip says: it's time!", "END:VALARM",
        "END:VEVENT", "END:VCALENDAR", "",
    ])
    path.write_text(ics)


def create_calendar_block(title: str, start: str | None = None, minutes: int = 25, note: str = "") -> dict:
    dt = _parse_time(start)
    path = config.DATA_DIR / f"block_{dt.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:6]}.ics"
    _write_ics(path, title, dt, minutes, note)
    return {"type": "calendar", "title": title, "start": dt.strftime("%a %b %d, %I:%M %p"),
            "start_iso": dt.isoformat(timespec="minutes"),
            "minutes": int(minutes or 25), "note": note, "ics_path": str(path), "id": path.stem}


def _block_path(block_id: str):
    """block_*.ics path for an id, refusing anything that isn't a plain file name in DATA_DIR."""
    if not block_id or not block_id.startswith("block_") or "/" in block_id or "\\" in block_id or ".." in block_id:
        return None
    return config.DATA_DIR / f"{block_id}.ics"


def update_block(block_id: str, title: str, start: datetime, minutes: int, note: str = "") -> bool:
    p = _block_path(block_id)
    if not p or not p.exists():
        return False
    _write_ics(p, title, start, minutes, note)
    return True


def delete_block(block_id: str) -> bool:
    p = _block_path(block_id)
    if p and p.exists():
        p.unlink()
        return True
    return False


def schedule_checkin(task: str, when: str | None = None, message: str = "") -> dict:
    dt = _parse_time(when)
    items = list_checkins()
    item = {"id": uuid.uuid4().hex[:10], "task": task, "when": dt.isoformat(timespec="minutes"), "message": message}
    items.append(item)
    _save(CHECKINS, items)
    return {"type": "checkin", **item, "pretty": dt.strftime("%a %I:%M %p")}


def link_to_goal(task: str, goal: str, connection: str) -> dict:
    return {"type": "goal_link", "task": task, "goal": goal, "connection": connection}


def _load(path) -> list:
    try:
        items = json.loads(path.read_text())
        return items if isinstance(items, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save(path, items: list) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2))
    tmp.replace(path)  # atomic: a crash mid-write never leaves half a file


def list_checkins() -> list:
    items = _load(CHECKINS)
    if any("id" not in c for c in items):  # older files: give every check-in a stable id
        for c in items:
            c.setdefault("id", uuid.uuid4().hex[:10])
        _save(CHECKINS, items)
    return items


def update_checkin(cid: str, **fields) -> bool:
    items = list_checkins()
    for c in items:
        if c.get("id") == cid:
            c.update({k: v for k, v in fields.items() if v is not None})
            _save(CHECKINS, items)
            return True
    return False


def delete_checkin(cid: str) -> bool:
    items = list_checkins()
    keep = [c for c in items if c.get("id") != cid]
    _save(CHECKINS, keep)
    return len(keep) != len(items)


# ---------------- the student's own tasks and events (added / edited in My week) ----------------
EVENTS = config.DATA_DIR / "events.json"


def list_events() -> list:
    return _load(EVENTS)


def add_event(**fields) -> dict:
    item = {"id": uuid.uuid4().hex[:10], "title": "New event", "date": "", "time": "", "minutes": 0,
            "type": "Task", "course": "", "note": "", "done": False}
    item.update(fields)
    _save(EVENTS, list_events() + [item])
    return item


def update_event(eid: str, **fields) -> bool:
    items = list_events()
    for e in items:
        if e.get("id") == eid:
            e.update(fields)
            _save(EVENTS, items)
            return True
    return False


def delete_event(eid: str) -> bool:
    items = list_events()
    keep = [e for e in items if e.get("id") != eid]
    _save(EVENTS, keep)
    return len(keep) != len(items)


REGISTRY = {
    "make_first_step": make_first_step,
    "create_calendar_block": create_calendar_block,
    "schedule_checkin": schedule_checkin,
    "link_to_goal": link_to_goal,
}

SCHEMAS = [
    {"type": "function", "function": {
        "name": "make_first_step",
        "description": "Write ONE concrete, physical first step the student can finish in a few minutes.",
        "parameters": {"type": "object", "properties": {
            "task": {"type": "string"},
            "step": {"type": "string", "description": "Imperative, specific, e.g. 'Open the lab doc and write the title + 3 section headers'"},
            "minutes": {"type": "integer", "description": "2-25"}},
            "required": ["task", "step"]}}},
    {"type": "function", "function": {
        "name": "create_calendar_block",
        "description": "Put a focused work block (or a personal mini-deadline) on the student's calendar.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"},
            "start": {"type": "string", "description": "Local time, format YYYY-MM-DDTHH:MM"},
            "minutes": {"type": "integer"},
            "note": {"type": "string", "description": "The if-then plan / what to do in the block"}},
            "required": ["title", "start"]}}},
    {"type": "function", "function": {
        "name": "schedule_checkin",
        "description": "Schedule Pip to check in on the student later (body doubling / countdown).",
        "parameters": {"type": "object", "properties": {
            "task": {"type": "string"},
            "when": {"type": "string", "description": "Local time, format YYYY-MM-DDTHH:MM"},
            "message": {"type": "string", "description": "Pip's nudge, MAX 12 words, warm and direct. Don't restate times or deadlines (the app shows a countdown). Examples: 'Pip here! 10 minutes in. Still going?' / 'Quick check: did the first step happen?'"}},
            "required": ["task", "when", "message"]}}},
    {"type": "function", "function": {
        "name": "link_to_goal",
        "description": "Explain in 1-2 sentences how this task connects to the student's personal goal.",
        "parameters": {"type": "object", "properties": {
            "task": {"type": "string"}, "goal": {"type": "string"},
            "connection": {"type": "string"}},
            "required": ["task", "goal", "connection"]}}},
]
