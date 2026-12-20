from __future__ import annotations

import json
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import llm_service
from app.date_rules import find_date_hints
from app.llm_service import postprocess_with_checks
from app.main import _RATE_BUCKETS, app
from app.schemas import ExtractedEventLLM

TPE = ZoneInfo("Asia/Taipei")
MON = date(2026, 11, 16)  # Monday anchor used in the proposal


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("PARSE_RATE_LIMIT_PER_MIN", "100")
    _RATE_BUCKETS.clear()
    return TestClient(app)


EVENT = {
    "title": "資科系學會講座",
    "start_time": "2026-11-25T19:00",
    "end_time": "2026-11-25T21:00",
    "location": "大仁樓 201 教室",
    "url": "https://meet.google.com/abc-defg-hij",
    "notes": "記得自備環保杯",
    "reminder_minutes": 60,
}


# ---------- deterministic date rules ----------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("下週三晚上 7 點", date(2026, 11, 25)),
        ("下禮拜五", date(2026, 11, 27)),
        ("這週六下午", date(2026, 11, 21)),
        ("本週日", date(2026, 11, 22)),
        ("下下週一", date(2026, 11, 30)),
        ("明天中午", date(2026, 11, 17)),
        ("後天", date(2026, 11, 18)),
        ("12/5（六）", date(2026, 12, 5)),
        ("12月5日", date(2026, 12, 5)),
        ("2027/1/7", date(2027, 1, 7)),
    ],
)
def test_date_rules_resolve_common_phrases(text, expected):
    hints = find_date_hints(text, MON)
    assert hints and hints[0].resolved == expected


def test_date_rules_roll_into_next_year_and_ignore_urls():
    hints = find_date_hints("活動日期：1/7 https://forms.gle/a/12/3", date(2026, 12, 20))
    assert [h.resolved for h in hints] == [date(2027, 1, 7)]


def _extracted(**kw):
    base = dict(title="講座", start_time="2026-11-25T19:00", end_time=None, location="大仁樓",
                url=None, notes=None, missing_date_warning=False, date_phrase=None, poster_text=None)
    base.update(kw)
    return ExtractedEventLLM(**base)


NOW = datetime(2026, 11, 16, 10, 0, tzinfo=TPE)


def test_postprocess_verifies_correct_llm_date():
    ev, warnings, check = postprocess_with_checks(_extracted(), "下週三晚上 19:00 在大仁樓", NOW, 60)
    assert check.status == "verified"
    assert ev.start_time == "2026-11-25T19:00"


def test_postprocess_corrects_wrong_weekday_arithmetic():
    # LLM miscounted "下週三" as this Wednesday.
    ex = _extracted(start_time="2026-11-18T19:00", end_time="2026-11-18T21:00", date_phrase="下週三")
    ev, warnings, check = postprocess_with_checks(ex, "下週三晚上 19:00 在大仁樓", NOW, 60)
    assert check.status == "corrected"
    assert ev.start_time == "2026-11-25T19:00" and ev.end_time == "2026-11-25T21:00"
    assert any("日期校正" in w for w in warnings)


def test_postprocess_uses_date_phrase_when_post_has_several_dates():
    text = "報名截止 12/28，活動日期 1/7 14:00-17:00"
    now = datetime(2026, 12, 20, 9, 0, tzinfo=TPE)
    ex = _extracted(start_time="2027-01-08T14:00", end_time="2027-01-08T17:00", date_phrase="1/7")
    ev, _, check = postprocess_with_checks(ex, text, now, 60)
    assert check.status == "corrected" and ev.start_time == "2027-01-07T14:00"


def test_postprocess_warns_when_ambiguous():
    text = "報名截止 12/28，活動日期 1/7"
    now = datetime(2026, 12, 20, 9, 0, tzinfo=TPE)
    ex = _extracted(start_time="2027-01-09T14:00", end_time=None)
    _, warnings, check = postprocess_with_checks(ex, text, now, 60)
    assert check.status == "mismatch"
    assert any("多個日期" in w for w in warnings)


def test_postprocess_flags_evening_am_confusion_and_past_dates():
    ex = _extracted(start_time="2026-11-25T07:00")
    _, warnings, _ = postprocess_with_checks(ex, "下週三晚上 7 點", NOW, 60)
    assert any("晚上" in w for w in warnings)
    ex = _extracted(start_time="2026-11-01T19:00")
    _, warnings, _ = postprocess_with_checks(ex, "11/1 晚上 7 點", NOW, 60)
    assert any("已經過去" in w for w in warnings)


def test_postprocess_prefers_literal_url_and_reads_poster_text():
    ex = _extracted(url="https://forms.gle/EXAMPLE")
    ev, warnings, _ = postprocess_with_checks(ex, "下週三 報名 https://forms.gle/example12345", NOW, 60)
    assert ev.url == "https://forms.gle/example12345"
    ex = _extracted(poster_text="下週三 19:00 報名 https://bit.ly/poster1")
    ev, _, check = postprocess_with_checks(ex, "", NOW, 60)
    assert ev.url == "https://bit.ly/poster1" and check.status == "verified"


# ---------- /api/parse with a fake Gemini ----------

class _FakeModels:
    def __init__(self, payload, fail_times=0, error="503 UNAVAILABLE"):
        self.payload, self.fail_times, self.error, self.calls = payload, fail_times, error, []

    def generate_content(self, model, contents, config):
        self.calls.append(model)
        if len(self.calls) <= self.fail_times:
            raise RuntimeError(self.error)
        usage = SimpleNamespace(prompt_token_count=180, candidates_token_count=60, total_token_count=240)
        return SimpleNamespace(text=json.dumps(self.payload, ensure_ascii=False), usage_metadata=usage)


def _install_fake(monkeypatch, models):
    from google import genai

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(genai, "Client", lambda api_key: SimpleNamespace(models=models))
    monkeypatch.setattr(llm_service.time, "sleep", lambda s: None)


PAYLOAD = {"title": "講座", "start_time": "2030-01-02T19:00", "end_time": None, "location": "A101",
           "url": None, "notes": None, "missing_date_warning": False, "date_phrase": None, "poster_text": None}


def test_parse_endpoint_text_and_image(client, monkeypatch):
    models = _FakeModels(PAYLOAD)
    _install_fake(monkeypatch, models)
    res = client.post("/api/parse", json={"text": "2030/1/2 晚上七點 A101 講座"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["event"]["end_time"] == "2030-01-02T21:00"
    assert body["debug"]["total_tokens"] == 240
    assert body["debug"]["date_check"]["status"] == "verified"

    png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    res = client.post("/api/parse", json={"text": "", "image_base64": png_b64, "image_mime": "image/png"})
    assert res.status_code == 200, res.text
    assert res.json()["debug"]["input_mode"] == "image"


def test_parse_endpoint_retries_then_falls_back(client, monkeypatch):
    models = _FakeModels(PAYLOAD, fail_times=2)
    _install_fake(monkeypatch, models)
    res = client.post("/api/parse", json={"text": "2030/1/2 講座"})
    assert res.status_code == 200
    assert models.calls == ["gemini-2.5-flash", "gemini-2.5-flash", "gemini-3.5-flash-lite"]
    assert res.json()["debug"]["model"] == "gemini-3.5-flash-lite"


def test_parse_endpoint_quota_and_validation_errors(client, monkeypatch):
    _install_fake(monkeypatch, _FakeModels(PAYLOAD, fail_times=5, error="429 RESOURCE_EXHAUSTED"))
    assert client.post("/api/parse", json={"text": "x"}).status_code == 429
    assert client.post("/api/parse", json={"text": "   "}).status_code == 422
    bad = client.post("/api/parse", json={"text": "", "image_base64": "abc", "image_mime": "image/gif"})
    assert bad.status_code == 422


def test_parse_rate_limit(client, monkeypatch):
    _install_fake(monkeypatch, _FakeModels(PAYLOAD))
    monkeypatch.setenv("PARSE_RATE_LIMIT_PER_MIN", "2")
    codes = [client.post("/api/parse", json={"text": "2030/1/2"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# ---------- sharing, editing, feeds ----------

def test_invalid_time_range_rejected(client):
    bad = dict(EVENT, end_time="2026-11-25T18:00")
    assert client.post("/api/share", json=bad).status_code == 422
    assert client.post("/api/ics", json=dict(EVENT, start_time="tomorrow")).status_code == 422


def test_edit_shared_event_requires_key(client):
    created = client.post("/api/share", json=EVENT).json()
    sid, key = created["short_id"], created["edit_key"]
    changed = dict(EVENT, location="線上")
    assert client.put(f"/api/events/{sid}", json=changed, headers={"X-Edit-Key": "wrong"}).status_code == 403
    assert client.put(f"/api/events/{sid}", json=changed, headers={"X-Edit-Key": key}).status_code == 200
    fetched = client.get(f"/api/events/{sid}?view=1").json()
    assert fetched["event"]["location"] == "線上"
    assert fetched["edit_key"] is None  # never leaked to friends
    assert client.get(f"/api/events/{sid}/stats").json()["views"] == 1


def test_subscription_feed_flow(client):
    feed = client.post("/api/feed").json()
    token = feed["token"]
    assert feed["webcal_url"].startswith("webcal://") and feed["webcal_url"].endswith(f"/feed/{token}.ics")
    assert "calendar.google.com" in feed["google_subscribe_url"]

    a = client.post("/api/share", json=EVENT).json()["short_id"]
    b = client.post("/api/share", json=dict(EVENT, title="吉他社", start_time="2026-11-21T17:30",
                                            end_time="2026-11-21T21:00")).json()["short_id"]
    assert client.post(f"/api/feed/{token}/events/{a}").status_code == 200
    assert client.post(f"/api/feed/{token}/events/{b}").status_code == 200
    assert client.post(f"/api/feed/{token}/events/{b}").status_code == 200  # idempotent

    listed = client.get(f"/api/feed/{token}").json()
    assert [e["short_id"] for e in listed["events"]] == [b, a]  # sorted by start time

    ics = client.get(f"/feed/{token}.ics")
    assert ics.status_code == 200 and "text/calendar" in ics.headers["content-type"]
    assert ics.text.count("BEGIN:VEVENT") == 2
    assert f"UID:{a}@social-event-calendar" in ics.text
    assert "X-WR-CALNAME" in ics.text and "REFRESH-INTERVAL" in ics.text

    assert client.delete(f"/api/feed/{token}/events/{a}").status_code == 200
    assert client.get(f"/feed/{token}.ics").text.count("BEGIN:VEVENT") == 1
    assert client.get("/feed/not-a-real-token-xxxxxx.ics").status_code == 404
    assert client.post(f"/api/feed/{token}/events/zzzzzz").status_code == 404


def test_qr_manifest_and_pwa(client):
    sid = client.post("/api/share", json=EVENT).json()["short_id"]
    qr = client.get(f"/api/events/{sid}/qr.svg")
    assert qr.status_code == 200 and qr.headers["content-type"].startswith("image/svg+xml")
    assert client.get("/manifest.webmanifest").json()["share_target"]["params"]["text"] == "text"
    assert client.get("/sw.js").headers["service-worker-allowed"] == "/"
    page = client.get(f"/e/{sid}").text
    assert 'property="og:title" content="資科系學會講座"' in page
    assert "11/25（三）19:00" in page
    assert client.get("/e/nope00").status_code == 200


def test_weekday_written_next_to_date_is_checked():
    hints = find_date_hints("活動日期：1/7（三）14:00", date(2026, 12, 20))
    assert hints[0].resolved == date(2027, 1, 7) and hints[0].weekday_conflict  # 2027-01-07 is Thursday
    assert not find_date_hints("1/7（四）", date(2026, 12, 20))[0].weekday_conflict
    ex = _extracted(start_time="2027-01-07T14:00", end_time="2027-01-07T17:00")
    _, warnings, check = postprocess_with_checks(ex, "活動日期：1/7（三）14:00", datetime(2026, 12, 20, 9, 0, tzinfo=TPE), 60)
    assert check.status == "verified"
    assert any("星期四" in w for w in warnings)


def test_second_link_is_kept_in_notes():
    text = "下週三 20:00 Zoom：https://us02web.zoom.us/j/81234567890 報名 https://forms.gle/cv2026"
    ev, _, _ = postprocess_with_checks(_extracted(url="https://forms.gle/cv2026"), text, NOW, 60)
    assert ev.url == "https://forms.gle/cv2026"
    assert "其他連結：https://us02web.zoom.us/j/81234567890" in ev.notes


def test_retired_fallback_model_reports_unavailable(client, monkeypatch):
    class Flaky(_FakeModels):
        def generate_content(self, model, contents, config):
            self.calls.append(model)
            raise RuntimeError("503 UNAVAILABLE" if model == "gemini-2.5-flash" else "404 NOT_FOUND model retired")

    _install_fake(monkeypatch, Flaky(PAYLOAD))
    res = client.post("/api/parse", json={"text": "2030/1/2"})
    assert res.status_code == 503 and "忙碌" in res.json()["detail"]
