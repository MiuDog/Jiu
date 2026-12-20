from __future__ import annotations

import base64
import json
import os
import re
import time
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from app.date_rules import find_date_hints, mentions_evening
from app.schemas import DateCheck, EventData, ExtractedEventLLM, LLMDebugInfo

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
WEEKDAY_ZH = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
URL_PATTERN = re.compile(r"https?://[^\s<>\"'\]）】》,，。]+")
DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"


class LLMConfigError(RuntimeError):
    """Raised when Gemini API key is missing or invalid."""


class LLMQuotaError(RuntimeError):
    """Raised when Gemini returns 429 / quota exhausted."""


class LLMUnavailableError(RuntimeError):
    """Raised when Gemini stays unavailable after retries and fallback."""


def _is_valid_http_url(url: Optional[str]) -> bool:
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc) and "." in parsed.netloc


def _extract_first_url_from_text(text: str) -> str:
    match = URL_PATTERN.search(text or "")
    if not match:
        return ""
    candidate = match.group(0).rstrip(".,;:!?)")
    return candidate if _is_valid_http_url(candidate) else ""


def _parse_iso_minute(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    cleaned = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.replace(tzinfo=TAIPEI_TZ)
        except ValueError:
            continue
    return None


def _check_and_correct_date(
    start_dt: datetime,
    end_dt: Optional[datetime],
    source_text: str,
    llm_phrase: Optional[str],
    now_taipei: datetime,
    warnings: list[str],
) -> tuple[datetime, Optional[datetime], DateCheck]:
    """Cross-check Gemini's date against deterministic rules (no extra API call)."""
    hints = find_date_hints(source_text, now_taipei.date())
    llm_date = start_dt.date()
    if not hints:
        return start_dt, end_dt, DateCheck(status="no_hint", llm_date=llm_date.isoformat())

    weekday_names = "一二三四五六日"
    for h in hints:
        if h.weekday_conflict:
            warnings.append(
                f"公告寫「{h.phrase}」，但 {h.resolved.isoformat()} 其實是星期{weekday_names[h.resolved.weekday()]}，"
                "日期和星期對不上，建議跟主辦方確認。"
            )

    matching = [h for h in hints if h.resolved == llm_date]
    if matching:
        return start_dt, end_dt, DateCheck(
            status="verified",
            phrase=matching[0].phrase,
            rule_date=llm_date.isoformat(),
            llm_date=llm_date.isoformat(),
        )

    # Prefer the hint that matches the phrase Gemini said it used.
    chosen = None
    if llm_phrase:
        phrase_hints = find_date_hints(llm_phrase, now_taipei.date())
        if phrase_hints:
            chosen = next((h for h in hints if h.resolved == phrase_hints[0].resolved), None)
    if chosen is None and len({h.resolved for h in hints}) == 1:
        chosen = hints[0]

    if chosen is None:
        warnings.append(
            "文案中出現多個日期（"
            + "、".join(f"{h.phrase}→{h.resolved.isoformat()}" for h in hints[:4])
            + f"），AI 判定活動日為 {llm_date.isoformat()}，請再確認一次。"
        )
        return start_dt, end_dt, DateCheck(status="mismatch", llm_date=llm_date.isoformat())

    shift = chosen.resolved - llm_date
    new_start = start_dt + timedelta(days=shift.days)
    new_end = end_dt + timedelta(days=shift.days) if end_dt else None
    warnings.append(
        f"日期校正：AI 推算「{chosen.phrase}」為 {llm_date.isoformat()}，"
        f"依日期規則重新計算應為 {chosen.resolved.isoformat()}，已自動修正。"
    )
    return new_start, new_end, DateCheck(
        status="corrected",
        phrase=chosen.phrase,
        rule_date=chosen.resolved.isoformat(),
        llm_date=llm_date.isoformat(),
    )


def postprocess_extracted_event(
    extracted: ExtractedEventLLM,
    raw_text: str,
    now_taipei: datetime,
    reminder_minutes: int,
) -> tuple[EventData, list[str]]:
    event, warnings, _ = postprocess_with_checks(extracted, raw_text, now_taipei, reminder_minutes)
    return event, warnings


def postprocess_with_checks(
    extracted: ExtractedEventLLM,
    raw_text: str,
    now_taipei: datetime,
    reminder_minutes: int,
) -> tuple[EventData, list[str], Optional[DateCheck]]:
    """Deterministic validation: date cross-check, default duration, URL check, past-date guard."""
    warnings: list[str] = []
    source_text = "\n".join(t for t in (raw_text, extracted.poster_text or "") if t)

    title = (extracted.title or "").strip() or "未命名社群活動"
    start_dt = _parse_iso_minute(extracted.start_time)
    end_dt = _parse_iso_minute(extracted.end_time)
    date_check: Optional[DateCheck] = None

    if extracted.missing_date_warning or start_dt is None:
        fallback_start = (now_taipei + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        if start_dt is None:
            start_dt = fallback_start
            end_dt = None
        warnings.append("文案中未找到明確日期或時間，已先暫填時間，請在下方手動修改。")
    else:
        start_dt, end_dt, date_check = _check_and_correct_date(
            start_dt, end_dt, source_text, extracted.date_phrase, now_taipei, warnings
        )
        if mentions_evening(source_text) and start_dt.hour < 12 and start_dt.hour != 0:
            warnings.append(
                f"文案提到「晚上／下午」，但開始時間為 {start_dt.strftime('%H:%M')}，請確認是否應為 {start_dt.hour + 12}:{start_dt.strftime('%M')}。"
            )
        if start_dt < now_taipei - timedelta(hours=1):
            warnings.append("解析出的活動時間已經過去，請確認日期是否正確（可能是舊貼文）。")

    if end_dt is None or end_dt <= start_dt:
        end_dt = start_dt + timedelta(hours=2)
        warnings.append("文案未提及結束時間，已依預設規則補齊 2 小時。")

    url = (extracted.url or "").strip()
    if url and not _is_valid_http_url(url):
        warnings.append(f"AI 擷取的連結格式不完整（{url}），已自動略過。")
        url = ""
    if url and raw_text and url not in raw_text and _extract_first_url_from_text(raw_text):
        # Gemini sometimes "tidies" a URL; prefer the literal one from the post.
        literal = _extract_first_url_from_text(raw_text)
        if literal.rstrip("/") != url.rstrip("/"):
            warnings.append("AI 回傳的連結與原文不一致，已改用原文中的網址。")
            url = literal
    if not url:
        url = _extract_first_url_from_text(source_text)

    # Posts often carry two links (meeting + signup form). Keep every link the AI didn't pick.
    notes = (extracted.notes or "").strip()
    extra_urls = []
    for m in URL_PATTERN.finditer(source_text):
        candidate = m.group(0).rstrip(".,;:!?)")
        if (
            _is_valid_http_url(candidate)
            and candidate.rstrip("/") != url.rstrip("/")
            and candidate not in notes
            and candidate not in extra_urls
        ):
            extra_urls.append(candidate)
    if extra_urls:
        notes = (notes + "\n" if notes else "") + "其他連結：" + " ".join(extra_urls)

    event = EventData(
        title=title[:200],
        start_time=start_dt.strftime("%Y-%m-%dT%H:%M"),
        end_time=end_dt.strftime("%Y-%m-%dT%H:%M"),
        location=(extracted.location or "").strip()[:300],
        url=url[:1000],
        notes=notes[:2000],
        reminder_minutes=reminder_minutes,
    )
    return event, warnings, date_check


def _build_prompt(text: str, now_taipei: datetime, has_image: bool) -> str:
    weekday = WEEKDAY_ZH[now_taipei.weekday()]
    anchor_str = f"{now_taipei.strftime('%Y-%m-%d')}（{weekday}）{now_taipei.strftime('%H:%M')} (Asia/Taipei)"
    source = "活動海報／貼文截圖（見附圖）" if has_image else "社群活動文案"
    lines = [
        f"你是精準的台灣社群活動解析助手。請把以下{source}轉成 JSON。",
        f"當前基準時間：{anchor_str}",
        "規則：",
        "1. 「這週X／下週X／明天／後天」以基準時間推算實際 YYYY-MM-DD（一週從星期一開始）。",
        "2. 晚上 7 點＝19:00；只有日期沒有時間時，start_time 設為該日 09:00 並將 missing_date_warning 設為 true。",
        "3. 未寫結束時間則 end_time 為 null。",
        "4. 報名表單或線上會議網址完整填入 url；date_phrase 照抄原文描述日期的字詞。",
        "5. title 精簡，攜帶物品等提醒放 notes。",
    ]
    if has_image:
        lines.append("6. 圖片中的文字請轉錄重點到 poster_text。")
    if text.strip():
        lines.append(f"\n{'使用者補充文字' if has_image else '原始文案'}：\n{text.strip()}")
    return "\n".join(lines)


def _classify_error(exc: Exception) -> str:
    msg = f"{type(exc).__name__} {exc}".lower()
    if "429" in msg or "resource_exhausted" in msg or "quota" in msg:
        return "quota"
    if "api key" in msg or "api_key" in msg or "permission_denied" in msg or "401" in msg or "403" in msg:
        return "auth"
    if any(k in msg for k in ("503", "500", "unavailable", "overloaded", "timeout", "deadline", "connect")):
        return "transient"
    return "other"


def _call_gemini(client, model_name: str, contents, schema) -> object:
    from google.genai import types

    return client.models.generate_content(
        model=model_name,
        contents=contents,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.1,
        ),
    )


def parse_event_with_gemini(
    text: str,
    reminder_minutes: int = 60,
    now_taipei: Optional[datetime] = None,
    image_base64: Optional[str] = None,
    image_mime: Optional[str] = None,
) -> tuple[EventData, LLMDebugInfo]:
    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise LLMConfigError(
            "尚未設定 GEMINI_API_KEY。請至 Google AI Studio 申請免費金鑰，並寫入專案根目錄的 .env 檔案。"
        )

    from google import genai
    from google.genai import types

    primary = (os.getenv("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    fallback = (os.getenv("GEMINI_FALLBACK_MODEL") or DEFAULT_FALLBACK_MODEL).strip()
    now_dt = now_taipei or datetime.now(TAIPEI_TZ)
    anchor_display = f"{now_dt.strftime('%Y-%m-%d %H:%M')} ({WEEKDAY_ZH[now_dt.weekday()]}, Asia/Taipei)"

    has_image = bool(image_base64)
    prompt = _build_prompt(text, now_dt, has_image)
    contents: list = []
    if has_image:
        try:
            image_bytes = base64.b64decode(image_base64, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise ValueError("圖片資料無法解碼，請重新上傳。") from exc
        contents.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime or "image/jpeg"))
    contents.append(prompt)

    client = genai.Client(api_key=api_key)
    plan = [primary, primary] + ([fallback] if fallback and fallback != primary else [])
    response = None
    used_model = primary
    attempts = 0
    started = time.perf_counter()
    last_exc: Optional[Exception] = None
    for idx, model_name in enumerate(plan):
        attempts += 1
        try:
            response = _call_gemini(client, model_name, contents, ExtractedEventLLM)
            used_model = model_name
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            kind = _classify_error(exc)
            if kind == "quota":
                raise LLMQuotaError("Gemini 免費額度暫時用完（429），請等 1 分鐘後再試。") from exc
            if kind == "auth":
                raise LLMConfigError("GEMINI_API_KEY 無效或沒有權限，請重新確認金鑰。") from exc
            if kind != "transient":
                if model_name != primary:
                    # Fallback model itself is misconfigured/retired: report the original outage.
                    break
                raise
            if idx < len(plan) - 1:
                time.sleep(0.8 * (idx + 1))
    if response is None:
        raise LLMUnavailableError(f"Gemini 服務暫時忙碌，已重試 {attempts} 次仍失敗：{last_exc}")

    latency_ms = int((time.perf_counter() - started) * 1000)
    raw_text_json = response.text or "{}"
    parsed_dict = json.loads(raw_text_json)
    extracted = ExtractedEventLLM.model_validate(parsed_dict)

    event, warnings, date_check = postprocess_with_checks(
        extracted=extracted,
        raw_text=text,
        now_taipei=now_dt,
        reminder_minutes=reminder_minutes,
    )
    if used_model != primary:
        warnings.insert(0, f"主要模型忙碌，本次改用備援模型 {used_model} 完成解析。")

    usage = getattr(response, "usage_metadata", None)
    debug = LLMDebugInfo(
        model=used_model,
        input_mode="image" if has_image else "text",
        anchor_datetime=anchor_display,
        raw_json=json.dumps(parsed_dict, ensure_ascii=False, indent=2),
        prompt_tokens=getattr(usage, "prompt_token_count", None) if usage else None,
        output_tokens=getattr(usage, "candidates_token_count", None) if usage else None,
        total_tokens=getattr(usage, "total_token_count", None) if usage else None,
        latency_ms=latency_ms,
        attempts=attempts,
        date_check=date_check,
        warnings=warnings,
    )
    return event, debug
