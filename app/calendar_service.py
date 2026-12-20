from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from icalendar import Alarm, Calendar, Event

from app.schemas import CalendarLinks, EventData

TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def parse_taipei_datetime(value: str) -> datetime:
    """Parse YYYY-MM-DDTHH:MM into a timezone-aware Asia/Taipei datetime."""
    cleaned = value.strip()
    dt = datetime.strptime(cleaned, "%Y-%m-%dT%H:%M")
    return dt.replace(tzinfo=TAIPEI_TZ)


def build_description(event: EventData) -> str:
    parts: list[str] = []
    if event.url.strip():
        parts.append(f"相關連結：{event.url.strip()}")
    if event.notes.strip():
        parts.append(f"備註：{event.notes.strip()}")
    return "\n\n".join(parts)


def build_calendar_links(event: EventData) -> CalendarLinks:
    start_dt = parse_taipei_datetime(event.start_time)
    end_dt = parse_taipei_datetime(event.end_time)
    if end_dt <= start_dt:
        end_dt = start_dt + timedelta(hours=2)

    start_utc = start_dt.astimezone(timezone.utc)
    end_utc = end_dt.astimezone(timezone.utc)
    description = build_description(event)

    google_params = {
        "action": "TEMPLATE",
        "text": event.title.strip(),
        "dates": f"{start_utc.strftime('%Y%m%dT%H%M%SZ')}/{end_utc.strftime('%Y%m%dT%H%M%SZ')}",
        "details": description,
        "location": event.location.strip(),
        "ctz": "Asia/Taipei",
    }
    google_url = f"https://calendar.google.com/calendar/render?{urlencode(google_params)}"

    outlook_params = {
        "path": "/calendar/action/compose",
        "rru": "addevent",
        "subject": event.title.strip(),
        "startdt": start_dt.isoformat(),
        "enddt": end_dt.isoformat(),
        "location": event.location.strip(),
        "body": description,
    }
    outlook_url = f"https://outlook.live.com/calendar/0/deeplink/compose?{urlencode(outlook_params)}"

    return CalendarLinks(
        google_calendar_url=google_url,
        outlook_calendar_url=outlook_url,
    )


def _build_vevent(event: EventData, uid: str, sequence: int = 0, share_url: str = "") -> Event:
    start_dt = parse_taipei_datetime(event.start_time)
    end_dt = parse_taipei_datetime(event.end_time)
    if end_dt <= start_dt:
        end_dt = start_dt + timedelta(hours=2)

    vevent = Event()
    vevent.add("uid", uid)
    vevent.add("dtstamp", datetime.now(timezone.utc))
    vevent.add("sequence", sequence)
    vevent.add("summary", event.title.strip())
    vevent.add("dtstart", start_dt.astimezone(timezone.utc))
    vevent.add("dtend", end_dt.astimezone(timezone.utc))

    if event.location.strip():
        vevent.add("location", event.location.strip())

    description = build_description(event)
    if share_url:
        description = (description + "\n\n" if description else "") + f"活動分享頁：{share_url}"
    if description:
        vevent.add("description", description)

    if event.url.strip().startswith(("http://", "https://")):
        vevent.add("url", event.url.strip())

    if event.reminder_minutes > 0:
        alarm = Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("trigger", timedelta(minutes=-event.reminder_minutes))
        alarm.add("description", f"活動行前提醒：{event.title.strip()}")
        vevent.add_component(alarm)
    return vevent


def _new_calendar(name: str | None = None) -> Calendar:
    cal = Calendar()
    cal.add("prodid", "-//Social Event Calendar Tool//TAICA GenAI//ZH-TW")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("method", "PUBLISH")
    if name:
        cal.add("x-wr-calname", name)
        cal.add("x-wr-timezone", "Asia/Taipei")
        # Ask subscribing clients to re-fetch roughly every hour.
        cal.add("refresh-interval", timedelta(hours=1), parameters={"VALUE": "DURATION"})
        cal.add("x-published-ttl", "PT1H")
    return cal


def generate_ics_bytes(event: EventData, uid_seed: str | None = None, share_url: str = "") -> bytes:
    """Generate RFC 5545 .ics calendar file with native VALARM reminder."""
    cal = _new_calendar()
    uid = f"{uid_seed or uuid.uuid4().hex}@social-event-calendar"
    cal.add_component(_build_vevent(event, uid, share_url=share_url))
    return cal.to_ical()


def generate_feed_ics_bytes(items: list[tuple[str, EventData]], base_url: str = "") -> bytes:
    """Subscription feed: every saved event, with stable UIDs so edits update in place."""
    cal = _new_calendar("我的社群活動")
    for short_id, event in items:
        share_url = f"{base_url}/e/{short_id}" if base_url else ""
        cal.add_component(_build_vevent(event, f"{short_id}@social-event-calendar", share_url=share_url))
    return cal.to_ical()
