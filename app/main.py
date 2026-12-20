from __future__ import annotations

import html
import io
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from app.calendar_service import (
    build_calendar_links,
    generate_feed_ics_bytes,
    generate_ics_bytes,
    parse_taipei_datetime,
)
from app.database import (
    add_event_to_feed,
    backend_name,
    create_feed,
    feed_exists,
    get_shared_event,
    get_view_count,
    init_db,
    list_feed_events,
    remove_event_from_feed,
    save_shared_event_with_key,
    update_shared_event,
)
from app.llm_service import (
    LLMConfigError,
    LLMQuotaError,
    LLMUnavailableError,
    WEEKDAY_ZH,
    parse_event_with_gemini,
)
from app.schemas import (
    CalendarLinks,
    EventData,
    FeedEventItem,
    FeedListResponse,
    FeedResponse,
    ParseRequest,
    ParseResponse,
    ShareRequest,
    ShareResponse,
)

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = BASE_DIR / "templates" / "index.html"
load_dotenv(BASE_DIR / ".env")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="揪活動：社群活動文案一鍵轉行事曆",
    description="TAICA 生成式 AI 期末專案：單次 Gemini 解析（文字／海報截圖）+ 日期規則校正 + 通用行事曆 + 群組分享 + 個人訂閱日曆",
    version="2.0.0",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


# ---------- helpers ----------

def _get_public_base_url(request: Request) -> str:
    configured = (os.getenv("BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    base = str(request.base_url).rstrip("/")
    # Render / most PaaS terminate TLS at a proxy.
    if request.headers.get("x-forwarded-proto") == "https" and base.startswith("http://"):
        base = "https://" + base[len("http://"):]
    return base


def _validate_event(event: EventData) -> CalendarLinks:
    try:
        start = parse_taipei_datetime(event.start_time)
        end = parse_taipei_datetime(event.end_time)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"時間格式錯誤：{exc}") from exc
    if end <= start:
        raise HTTPException(status_code=422, detail="結束時間必須晚於開始時間。")
    return build_calendar_links(event)


def _ics_response(content: bytes, title: str, inline: bool = False) -> Response:
    safe_name = "".join(c for c in title if c.isalnum() or c in ("-", "_", " ")).strip() or "event"
    encoded_filename = quote(f"{safe_name[:40]}.ics")
    disposition = "inline" if inline else "attachment"
    return Response(
        content=content,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": f"{disposition}; filename=\"event.ics\"; filename*=UTF-8''{encoded_filename}",
            "Cache-Control": "no-cache",
        },
    )


def _share_response(short_id: str, event: EventData, request: Request, edit_key: str | None = None) -> ShareResponse:
    links = build_calendar_links(event)
    return ShareResponse(
        short_id=short_id,
        share_url=f"{_get_public_base_url(request)}/e/{short_id}",
        event=event,
        google_calendar_url=links.google_calendar_url,
        outlook_calendar_url=links.outlook_calendar_url,
        edit_key=edit_key,
    )


def _feed_response(token: str, request: Request) -> FeedResponse:
    base = _get_public_base_url(request)
    feed_url = f"{base}/feed/{token}.ics"
    webcal_url = "webcal://" + feed_url.split("://", 1)[1]
    return FeedResponse(
        token=token,
        feed_url=feed_url,
        webcal_url=webcal_url,
        google_subscribe_url=f"https://calendar.google.com/calendar/r?cid={quote(webcal_url, safe='')}",
    )


# ---------- simple in-memory rate limit for the only paid endpoint ----------

_RATE_BUCKETS: dict[str, deque] = defaultdict(deque)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_rate_limit(request: Request) -> None:
    limit = int(os.getenv("PARSE_RATE_LIMIT_PER_MIN", "8") or 8)
    if limit <= 0:
        return
    now = time.monotonic()
    bucket = _RATE_BUCKETS[_client_ip(request)]
    while bucket and now - bucket[0] > 60:
        bucket.popleft()
    if len(bucket) >= limit:
        wait = int(60 - (now - bucket[0])) + 1
        raise HTTPException(status_code=429, detail=f"解析太頻繁了，請 {wait} 秒後再試（每分鐘上限 {limit} 次）。")
    bucket.append(now)


# ---------- pages ----------

def _render_page(title: str, description: str, url: str) -> HTMLResponse:
    page = TEMPLATE_PATH.read_text(encoding="utf-8")
    meta = (
        f'<meta property="og:title" content="{html.escape(title)}" />\n'
        f'  <meta property="og:description" content="{html.escape(description)}" />\n'
        f'  <meta property="og:type" content="website" />\n'
        f'  <meta property="og:url" content="{html.escape(url)}" />\n'
        f'  <meta name="description" content="{html.escape(description)}" />'
    )
    page = page.replace("<!--OG_META-->", meta)
    return HTMLResponse(page)


@app.get("/", include_in_schema=False)
def serve_index(request: Request) -> HTMLResponse:
    return _render_page(
        "揪活動｜貼上活動文案，一鍵加入行事曆",
        "貼上 IG、Threads、LINE 活動公告或海報截圖，自動整理成行事曆活動，還能丟進群組讓朋友一起加入。",
        _get_public_base_url(request) + "/",
    )


@app.get("/e/{short_id}", include_in_schema=False)
def serve_share_page(short_id: str, request: Request) -> HTMLResponse:
    event = get_shared_event(short_id)
    url = f"{_get_public_base_url(request)}/e/{short_id}"
    if not event:
        return _render_page("揪活動｜找不到這個活動", "這個分享連結可能打錯了。", url)
    start = parse_taipei_datetime(event.start_time)
    when = f"{start.month}/{start.day}（{WEEKDAY_ZH[start.weekday()][-1]}）{start.strftime('%H:%M')}"
    desc = f"🗓 {when}" + (f"　📍 {event.location}" if event.location else "") + "｜點開一鍵加入你的行事曆"
    return _render_page(f"{event.title}", desc, url)


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def service_worker() -> FileResponse:
    return FileResponse(
        BASE_DIR / "static" / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


# ---------- API ----------

@app.get("/api/health")
def health_check() -> dict:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    configured = bool(api_key and api_key != "your_gemini_api_key_here")
    return {
        "status": "ok",
        "model": (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip(),
        "fallback_model": (os.getenv("GEMINI_FALLBACK_MODEL") or "gemini-3.5-flash-lite").strip(),
        "gemini_configured": configured,
        "supports_image": True,
        "database": backend_name(),
    }


@app.post("/api/parse", response_model=ParseResponse)
def parse_event(payload: ParseRequest, request: Request) -> ParseResponse:
    _check_rate_limit(request)
    try:
        event, debug = parse_event_with_gemini(
            text=payload.text,
            reminder_minutes=payload.reminder_minutes,
            image_base64=payload.image_base64,
            image_mime=payload.image_mime,
        )
    except LLMConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LLMQuotaError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"AI 回傳格式異常或輸入有誤：{exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Gemini API 解析失敗：{exc}") from exc

    links = build_calendar_links(event)
    return ParseResponse(
        event=event,
        google_calendar_url=links.google_calendar_url,
        outlook_calendar_url=links.outlook_calendar_url,
        debug=debug,
    )


@app.post("/api/links", response_model=CalendarLinks)
def refresh_calendar_links(event: EventData) -> CalendarLinks:
    return _validate_event(event)


@app.post("/api/ics")
def download_ics(event: EventData) -> Response:
    _validate_event(event)
    return _ics_response(generate_ics_bytes(event), event.title)


@app.post("/api/share", response_model=ShareResponse)
def create_share_link(payload: ShareRequest, request: Request) -> ShareResponse:
    event = EventData(**payload.model_dump(exclude={"feed_token"}))
    _validate_event(event)
    short_id, edit_key = save_shared_event_with_key(event)
    if payload.feed_token:
        add_event_to_feed(payload.feed_token, short_id)
    return _share_response(short_id, event, request, edit_key=edit_key)


@app.put("/api/events/{short_id}", response_model=ShareResponse)
def edit_shared_event(
    short_id: str,
    event: EventData,
    request: Request,
    x_edit_key: str = Header(default=""),
) -> ShareResponse:
    _validate_event(event)
    if not update_shared_event(short_id, x_edit_key, event):
        raise HTTPException(status_code=403, detail="沒有這個活動的修改權限（只有建立者可以修改）。")
    return _share_response(short_id, event, request, edit_key=x_edit_key)


@app.get("/api/events/{short_id}", response_model=ShareResponse)
def fetch_shared_event(short_id: str, request: Request, view: int = 0) -> ShareResponse:
    event = get_shared_event(short_id, count_view=bool(view))
    if not event:
        raise HTTPException(status_code=404, detail="找不到這筆分享活動，可能連結有誤。")
    return _share_response(short_id, event, request)


@app.get("/api/events/{short_id}/stats")
def fetch_event_stats(short_id: str) -> dict:
    if not get_shared_event(short_id):
        raise HTTPException(status_code=404, detail="找不到這筆分享活動。")
    return {"short_id": short_id, "views": get_view_count(short_id)}


@app.get("/api/events/{short_id}/ics")
def download_shared_ics(short_id: str, request: Request) -> Response:
    event = get_shared_event(short_id)
    if not event:
        raise HTTPException(status_code=404, detail="找不到這筆分享活動。")
    share_url = f"{_get_public_base_url(request)}/e/{short_id}"
    return _ics_response(generate_ics_bytes(event, uid_seed=short_id, share_url=share_url), event.title)


@app.get("/api/events/{short_id}/qr.svg")
def shared_event_qr(short_id: str, request: Request) -> Response:
    if not get_shared_event(short_id):
        raise HTTPException(status_code=404, detail="找不到這筆分享活動。")
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(
        f"{_get_public_base_url(request)}/e/{short_id}",
        image_factory=qrcode.image.svg.SvgPathImage,
        box_size=12,
        border=2,
    )
    buf = io.BytesIO()
    img.save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


# ---------- personal subscription feed ----------

@app.post("/api/feed", response_model=FeedResponse)
def new_feed(request: Request) -> FeedResponse:
    return _feed_response(create_feed(), request)


@app.get("/api/feed/{token}", response_model=FeedListResponse)
def get_feed(token: str, request: Request) -> FeedListResponse:
    if not feed_exists(token):
        raise HTTPException(status_code=404, detail="找不到這個訂閱日曆。")
    base = _get_public_base_url(request)
    items = [
        FeedEventItem(short_id=sid, share_url=f"{base}/e/{sid}", event=ev) for sid, ev in list_feed_events(token)
    ]
    return FeedListResponse(**_feed_response(token, request).model_dump(), events=items)


@app.post("/api/feed/{token}/events/{short_id}")
def add_to_feed(token: str, short_id: str) -> dict:
    if not add_event_to_feed(token, short_id):
        raise HTTPException(status_code=404, detail="找不到訂閱日曆或活動。")
    return {"ok": True}


@app.delete("/api/feed/{token}/events/{short_id}")
def remove_from_feed(token: str, short_id: str) -> dict:
    if not remove_event_from_feed(token, short_id):
        raise HTTPException(status_code=404, detail="這個活動不在你的訂閱日曆裡。")
    return {"ok": True}


@app.get("/feed/{token}.ics", include_in_schema=False)
def subscription_feed(token: str, request: Request) -> Response:
    if not feed_exists(token):
        raise HTTPException(status_code=404, detail="找不到這個訂閱日曆。")
    content = generate_feed_ics_bytes(list_feed_events(token), base_url=_get_public_base_url(request))
    return _ics_response(content, "我的社群活動", inline=True)
