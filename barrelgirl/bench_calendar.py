#!/usr/bin/env python3
"""The bench calendar of the switcheroo (barrelgirl card 34): who has the engine host on which night.

Owner rule (2026-12-09): an agent planner (Agent Zero, a weekly task) proposes the bench week, the owner approves it in chat, and only
then the planner books the nights here. This module keeps the calendar and its rules; switcheroo.py serves it, and a swap that would run
into somebody's booked slot is refused (switcheroo.py and switcheroo_exec.py both ask slot_conflict).

A slot: {id, start, end, owner, purpose, card, state, created, by}. States:
  requested   a wish from any agent ("the TensorFold trial needs a night"); the planner collects these into its proposal
  booked      on the calendar, after the owner's approval in chat; only the planner (or the owner) books
  cancelled   withdrawn by its owner, the planner or the owner
  declined    a request the planner did not take
Rules, from the policy key calendar (swap_policy.DEFAULTS):
  window                 [start, end] local time of day a slot must fit in; an end before the start wraps past midnight
  min_minutes            shortest slot
  max_nights_per_owner_week   booked slots of one owner in one ISO week
Booked slots never overlap; a request may not overlap a booked slot (requests may overlap each other: they are wishes).
Times are ISO 8601; a time without an offset is the host's local time. The file is STATE/calendar/calendar.json, written atomically:
the calendar folder belongs to the unprivileged API user, the rest of STATE to root (switcheroo_exec.py reads it without following links)."""
import json, os, re, secrets, time
from datetime import datetime, timedelta

STATES = ("requested", "booked", "cancelled", "declined")
LIVE = ("requested", "booked")
OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:-]{0,62}\Z")
SID = re.compile(r"s[0-9a-f]{8}\Z")
DEFAULTS = {"window": ["23:00", "06:30"], "min_minutes": 30, "max_nights_per_owner_week": 3}


def when(text):
    """An aware datetime from ISO text (local time when it has no offset), or None."""
    if not isinstance(text, str):
        return None
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.astimezone()


def iso(d):
    return d.astimezone().isoformat(timespec="minutes")


def rules(policy):
    r = dict(DEFAULTS, **((policy or {}).get("calendar") or {}))
    unknown = set(r) - set(DEFAULTS)
    if unknown:
        raise ValueError("unknown calendar keys: %s" % ", ".join(sorted(unknown)))
    return r


def _hm(text):
    h, m = text.split(":")
    return int(h), int(m)


def window_of(start, window):
    """(window start, window end) of the window START falls in, as local aware datetimes; None when START is outside every window."""
    s = start.astimezone()
    (h1, m1), (h2, m2) = _hm(window[0]), _hm(window[1])
    wraps = (h2, m2) <= (h1, m1)
    for day in (s.date() - timedelta(days=1), s.date()):
        ws = s.replace(year=day.year, month=day.month, day=day.day, hour=h1, minute=m1, second=0, microsecond=0)
        end_day = day + timedelta(days=1) if wraps else day
        we = s.replace(year=end_day.year, month=end_day.month, day=end_day.day, hour=h2, minute=m2, second=0, microsecond=0)
        if ws <= s < we:
            return ws, we
    return None


def path_in(state_dir):
    return os.path.join(state_dir, "calendar", "calendar.json")


def overlaps(a0, a1, b0, b1):
    return a0 < b1 and b0 < a1


class Calendar:
    def __init__(self, path, policy=None, now=time.time):
        self.path, self.rules, self.now = path, rules(policy), now

    # ------------------------------------------------------------ storage
    def load(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as f:
                d = json.load(f)
            return d if isinstance(d, list) else []
        except (OSError, ValueError):
            return []

    def save(self, slots):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(slots, f, indent=1, sort_keys=True)
        os.chmod(tmp, 0o640)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ reads
    def nowdt(self):
        return datetime.fromtimestamp(self.now()).astimezone()

    def listing(self, days_back=7, include_closed=False):
        cut = self.nowdt() - timedelta(days=days_back)
        out = [s for s in self.load() if when(s["end"]) >= cut and (include_closed or s["state"] in LIVE)]
        return sorted(out, key=lambda s: when(s["start"]))

    def current(self):
        """The booked slot running now, or None."""
        n = self.nowdt()
        return next((s for s in self.load() if s["state"] == "booked" and when(s["start"]) <= n < when(s["end"])), None)

    def slot_conflict(self, start, end, slot_id=None):
        """Why a swap from START to END may not run, or None. A swap inside a booked slot must name that slot and end by its end;
        a swap that reaches into a booked slot it does not name is refused."""
        for s in self.load():
            if s["state"] != "booked":
                continue
            s0, s1 = when(s["start"]), when(s["end"])
            if not overlaps(start, end, s0, s1):
                continue
            if slot_id == s["id"] and s0 <= start and end <= s1:
                continue
            return "the engine host is booked from %s to %s by %s (%s); a swap in that time must name slot %s and end by its end" % (
                s["start"], s["end"], s["owner"], s.get("purpose", ""), s["id"])
        if slot_id and not any(x["id"] == slot_id and x["state"] == "booked" for x in self.load()):
            return "slot %s is not a booked slot" % slot_id
        return None

    # ------------------------------------------------------------ writes
    def _check(self, slots, start, end, owner, state, ignore=None):
        r, errs = self.rules, []
        if start is None or end is None:
            return ["start and end must be ISO 8601 times"]
        if end <= start:
            errs.append("end must be after start")
        if (end - start) < timedelta(minutes=r["min_minutes"]):
            errs.append("a slot lasts at least %d minutes" % r["min_minutes"])
        if start < self.nowdt() - timedelta(minutes=5):
            errs.append("start is in the past")
        w = window_of(start, r["window"])
        if not w or end > w[1]:
            errs.append("a slot must fit in the window %s to %s" % tuple(r["window"]))
        live = [s for s in slots if s["id"] != ignore and s["state"] == "booked"]
        for s in live:
            if overlaps(start, end, when(s["start"]), when(s["end"])):
                errs.append("overlaps booked slot %s (%s, %s to %s)" % (s["id"], s["owner"], s["start"], s["end"]))
        if state == "booked":
            wk = start.isocalendar()[:2]
            mine = [s for s in live if s["owner"] == owner and when(s["start"]).isocalendar()[:2] == wk]
            if len(mine) >= r["max_nights_per_owner_week"]:
                errs.append("%s already has %d booked slots that week (the most is %d)" % (owner, len(mine), r["max_nights_per_owner_week"]))
        return errs

    def add(self, body, state, by):
        """Request or book a slot. body: {start, end, owner, purpose, card?}. Returns (errors, slot)."""
        if not isinstance(body, dict):
            return ["send a JSON object"], None
        extra = set(body) - {"start", "end", "owner", "purpose", "card", "request"}
        if extra:
            return ["unknown keys: %s" % ", ".join(sorted(extra))], None
        owner, purpose = body.get("owner"), body.get("purpose", "")
        if not isinstance(owner, str) or not OWNER.match(owner):
            return ["owner must be a short name (letters, digits, space . _ : -)"], None
        if not isinstance(purpose, str) or not 0 < len(purpose) <= 200:
            return ["purpose must be a string of 1 to 200 characters"], None
        card = body.get("card", "")
        if not isinstance(card, str) or len(card) > 40:
            return ["card must be a short string"], None
        start, end = when(body.get("start")), when(body.get("end"))
        slots = self.load()
        errs = self._check(slots, start, end, owner, state)
        if errs:
            return errs, None
        slot = {"id": "s" + secrets.token_hex(4), "start": iso(start), "end": iso(end), "owner": owner, "purpose": purpose, "card": card,
                "state": state, "by": by, "created": iso(self.nowdt())}
        req = body.get("request")
        if state == "booked" and req:   # booking a request closes the wish it answers
            r = next((s for s in slots if s["id"] == req and s["state"] == "requested"), None)
            if not r:
                return ["request %s is not an open request" % req], None
            r.update(state="cancelled", closed_by=slot["id"])
            slot["request"] = req
        slots.append(slot)
        self.save(slots)
        return [], slot

    def close(self, sid, state, who, may_close_any):
        """Cancel (or decline) a slot. Agents may cancel only their own requests."""
        if not isinstance(sid, str) or not SID.match(sid):
            return ["bad slot id"], None
        slots = self.load()
        s = next((x for x in slots if x["id"] == sid), None)
        if not s or s["state"] not in LIVE:
            return ["no open slot %s" % sid], None
        if state == "declined" and s["state"] != "requested":
            return ["only a request can be declined; cancel a booked slot"], None
        if not may_close_any and not (s["state"] == "requested" and who and s["owner"] == who):
            return ["an agent may cancel only its own requests"], None
        s.update(state=state, closed=iso(self.nowdt()))
        self.save(slots)
        return [], s


def ics(slots, host=""):
    """An iCalendar text of booked slots (a read-only feed for a phone calendar)."""
    def z(t):
        return when(t).astimezone().strftime("%Y%m%dT%H%M%S")
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//barrelgirl//switcheroo calendar//EN"]
    for s in slots:
        if s["state"] != "booked":
            continue
        text = ("%s: %s" % (s["owner"], s.get("purpose", ""))).replace("\n", " ").replace(",", "\\,").replace(";", "\\;")
        out += ["BEGIN:VEVENT", "UID:%s@switcheroo%s" % (s["id"], ("-" + host) if host else ""), "DTSTAMP:" + z(s["created"]),
                "DTSTART:" + z(s["start"]), "DTEND:" + z(s["end"]), "SUMMARY:" + text[:200], "END:VEVENT"]
    out.append("END:VCALENDAR")
    return "\r\n".join(out) + "\r\n"
