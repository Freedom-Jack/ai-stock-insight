"""Shared parser for bounded official iCalendar schedules."""


import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .db import instant

HOST = "www.bls.gov"
PATH = "/schedule/news_release/bls.ics"
ZONE = "America/New_York"


def _time(field, default_zone):
    params, value = field
    if params.get("VALUE") == "DATE" or re.fullmatch(r"[0-9]{8}", value):
        return datetime.strptime(value, "%Y%m%d").date().isoformat(), "day", None
    clock = datetime.strptime(value.removesuffix("Z"), "%Y%m%dT%H%M%S")
    label = "UTC" if value.endswith("Z") else params.get("TZID", default_zone)
    if label not in ("America/New_York", "US/Eastern", "Eastern Standard Time", "UTC"):
        raise ValueError("The BLS release time requires an explicit recognized timezone.")
    zone = ZoneInfo("UTC" if label == "UTC" else ZONE)
    first = clock.replace(tzinfo=zone)
    if (
        first.utcoffset() != first.replace(fold=1).utcoffset()
        or first.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != clock
    ):
        raise ValueError("Ambiguous or nonexistent local BLS release time.")
    return instant(first.isoformat()), "instant", zone.key


def event_fields(raw):
    """Unfold the supported non-recurring agency calendars and extract VEVENT fields."""
    unfolded = re.sub(r"\r?\n[ \t]", "", raw)
    if not unfolded.startswith("BEGIN:VCALENDAR") or not unfolded.rstrip().endswith("END:VCALENDAR"):
        raise ValueError("Invalid agency calendar container.")
    timezone_line = re.search(r"^X-WR-TIMEZONE:([^\r\n]+)", unfolded, re.MULTILINE)
    default_zone = timezone_line[1] if timezone_line else None
    records = re.findall(r"^BEGIN:VEVENT\r?\n(.*?)^END:VEVENT\s*$", unfolded, re.DOTALL | re.MULTILINE)
    if (len(records) > 1500 or len(records) != unfolded.count("BEGIN:VEVENT")
            or len(records) != unfolded.count("END:VEVENT")):
        raise ValueError("Incomplete or oversized agency calendar.")
    for record in records:
        fields = {}
        record = re.sub(r"^BEGIN:VALARM\r?\n.*?^END:VALARM\s*$", "", record, flags=re.DOTALL | re.MULTILINE)
        for line in record.splitlines():
            head, sep, value = line.partition(":")
            if not sep:
                continue
            key, *params = head.split(";")
            if key in ("RRULE", "RECURRENCE-ID", "RDATE", "EXDATE"):
                raise ValueError("Unsupported recurring agency calendar entry.")
            if key not in ("SUMMARY", "UID", "DTSTART", "DTEND", "STATUS", "SEQUENCE", "LAST-MODIFIED", "URL"):
                continue
            if key in fields:
                raise ValueError("Duplicate calendar field.")
            fields[key] = (
                {k: v.strip('"') for param in params for k, eq, v in [param.partition("=")] if eq},
                value,
            )
        yield fields, default_zone
