from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.calendar_service import build_calendar_links, generate_ics_bytes
from app.llm_service import postprocess_extracted_event
from app.main import app
from app.schemas import EventData, ExtractedEventLLM

TAIPEI_TZ = ZoneInfo("Asia/Taipei")


def test_postprocess_fills_default_duration_and_extracts_url() -> None:
    extracted = ExtractedEventLLM(
        title="資科系學會講座：學長實習面試經驗分享",
        start_time="2026-11-25T19:00",
        end_time=None,
        location="大仁樓 201 教室",
        url=None,
        notes="記得自備環保杯",
        missing_date_warning=False,
    )
    raw_text = "下週三晚上 19:00 在大仁樓 201，直播連結 https://meet.google.com/abc-defg-hij"
    now_dt = datetime(2026, 11, 16, 10, 0, tzinfo=TAIPEI_TZ)

    event, warnings = postprocess_extracted_event(extracted, raw_text, now_dt, reminder_minutes=60)

    assert event.start_time == "2026-11-25T19:00"
    assert event.end_time == "2026-11-25T21:00"
    assert event.url == "https://meet.google.com/abc-defg-hij"
    assert any("2 小時" in w for w in warnings)


def test_postprocess_handles_missing_date_warning() -> None:
    extracted = ExtractedEventLLM(
        title="期末社大",
        start_time=None,
        end_time=None,
        location="綜合大樓 305",
        url=None,
        notes="詳情之後公告",
        missing_date_warning=True,
    )
    now_dt = datetime(2026, 11, 16, 14, 30, tzinfo=TAIPEI_TZ)

    event, warnings = postprocess_extracted_event(extracted, "期末社大在綜合大樓 305", now_dt, reminder_minutes=30)

    assert event.start_time == "2026-11-16T15:00"
    assert event.end_time == "2026-11-16T17:00"
    assert any("未找到明確日期" in w for w in warnings)


def test_generate_ics_includes_valarm_and_url() -> None:
    event = EventData(
        title="資科系學會講座",
        start_time="2026-11-25T19:00",
        end_time="2026-11-25T21:00",
        location="大仁樓 201 教室",
        url="https://meet.google.com/abc-defg-hij",
        notes="記得自備環保杯",
        reminder_minutes=60,
    )
    ics_text = generate_ics_bytes(event).decode("utf-8")

    assert "BEGIN:VCALENDAR" in ics_text
    assert "BEGIN:VEVENT" in ics_text
    assert "BEGIN:VALARM" in ics_text
    assert "TRIGGER:-PT1H" in ics_text
    assert "https://meet.google.com/abc-defg-hij" in ics_text

    links = build_calendar_links(event)
    assert "calendar.google.com/calendar/render" in links.google_calendar_url
    assert "outlook.live.com/calendar/0/deeplink/compose" in links.outlook_calendar_url


def test_share_and_download_ics_endpoints(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test_events.db"))
    client = TestClient(app)

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    payload = {
        "title": "吉他社期末草地音樂會",
        "start_time": "2026-12-19T17:30",
        "end_time": "2026-12-19T21:00",
        "location": "學生活動中心前草坪",
        "url": "https://forms.gle/example12345",
        "notes": "晚上風大記得帶薄外套",
        "reminder_minutes": 60,
    }

    share_res = client.post("/api/share", json=payload)
    assert share_res.status_code == 200
    share_data = share_res.json()
    short_id = share_data["short_id"]
    assert len(short_id) == 6
    assert share_data["share_url"].endswith(f"/e/{short_id}")

    get_res = client.get(f"/api/events/{short_id}")
    assert get_res.status_code == 200
    assert get_res.json()["event"]["title"] == "吉他社期末草地音樂會"

    ics_res = client.get(f"/api/events/{short_id}/ics")
    assert ics_res.status_code == 200
    assert "text/calendar" in ics_res.headers["content-type"]
    assert "BEGIN:VALARM" in ics_res.text

    page_res = client.get(f"/e/{short_id}")
    assert page_res.status_code == 200
    assert "吉他社期末草地音樂會" in page_res.text  # OG title for LINE previews
