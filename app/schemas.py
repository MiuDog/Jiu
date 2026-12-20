from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, model_validator

ALLOWED_IMAGE_MIME = ("image/jpeg", "image/png", "image/webp")
MAX_IMAGE_BASE64_CHARS = 6_000_000  # ~4.5 MB binary


class ExtractedEventLLM(BaseModel):
    """Structured Output schema enforced on Gemini API."""

    title: str = Field(
        ...,
        description="簡潔明確的活動標題，去除過多口語贅詞或表情符號。",
    )
    start_time: Optional[str] = Field(
        default=None,
        description="活動開始時間，格式必須為 YYYY-MM-DDTHH:MM（24小時制，台灣時間）。若文案完全沒提到日期或時間請填 null。",
    )
    end_time: Optional[str] = Field(
        default=None,
        description="活動結束時間，格式必須為 YYYY-MM-DDTHH:MM（24小時制，台灣時間）。若文案未提及結束時間請填 null，勿自行猜測。",
    )
    location: Optional[str] = Field(
        default=None,
        description="活動實體地點（如大仁樓 201 教室）或線上平台名稱（如 Google Meet）。若未提及請填 null。",
    )
    url: Optional[str] = Field(
        default=None,
        description="文案中最主要的報名表單或線上會議完整網址（需以 http:// 或 https:// 開頭）。若無網址請填 null。",
    )
    notes: Optional[str] = Field(
        default=None,
        description="重要提醒事項、攜帶物品、其他連結或補充說明。若無請填 null。",
    )
    missing_date_warning: bool = Field(
        default=False,
        description="若文案中缺少明確日期或時間資訊，設為 true，否則設為 false。",
    )
    date_phrase: Optional[str] = Field(
        default=None,
        description="文案中用來描述活動日期的原始字詞（例如「下週三」「12/5」「明天」），照抄原文，沒有則填 null。",
    )
    poster_text: Optional[str] = Field(
        default=None,
        description="僅在輸入為圖片（海報／截圖）時，逐字轉錄圖中與活動有關的文字（150 字以內）；純文字輸入請填 null。",
    )


class ParseRequest(BaseModel):
    text: str = Field(default="", max_length=4000, description="原始社群活動文案")
    image_base64: Optional[str] = Field(
        default=None,
        max_length=MAX_IMAGE_BASE64_CHARS,
        description="活動海報或貼文截圖（base64，不含 data: 前綴）",
    )
    image_mime: Optional[str] = Field(default=None, description="image/jpeg、image/png 或 image/webp")
    reminder_minutes: int = Field(default=60, ge=0, le=10080, description="行前提醒分鐘數（0 代表不提醒）")

    @model_validator(mode="after")
    def _need_text_or_image(self) -> "ParseRequest":
        if not self.text.strip() and not self.image_base64:
            raise ValueError("請提供活動文案文字或海報截圖其中一項。")
        if self.image_base64 and (self.image_mime or "") not in ALLOWED_IMAGE_MIME:
            raise ValueError("圖片格式僅支援 JPG、PNG、WebP。")
        return self


class EventData(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    start_time: str = Field(..., description="YYYY-MM-DDTHH:MM (Asia/Taipei)")
    end_time: str = Field(..., description="YYYY-MM-DDTHH:MM (Asia/Taipei)")
    location: str = Field(default="", max_length=300)
    url: str = Field(default="", max_length=1000)
    notes: str = Field(default="", max_length=2000)
    reminder_minutes: int = Field(default=60, ge=0, le=10080)


class ShareRequest(EventData):
    feed_token: Optional[str] = Field(default=None, max_length=64, description="若提供，同時加入此個人訂閱日曆")


class DateCheck(BaseModel):
    status: str = Field(description="verified / corrected / mismatch / no_hint")
    phrase: Optional[str] = None
    rule_date: Optional[str] = None
    llm_date: Optional[str] = None


class LLMDebugInfo(BaseModel):
    model: str
    input_mode: str = "text"
    anchor_datetime: str
    raw_json: str
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    latency_ms: Optional[int] = None
    attempts: int = 1
    date_check: Optional[DateCheck] = None
    warnings: list[str] = Field(default_factory=list)


class CalendarLinks(BaseModel):
    google_calendar_url: str
    outlook_calendar_url: str


class ParseResponse(BaseModel):
    event: EventData
    google_calendar_url: str
    outlook_calendar_url: str
    debug: LLMDebugInfo


class ShareResponse(BaseModel):
    short_id: str
    share_url: str
    event: EventData
    google_calendar_url: str
    outlook_calendar_url: str
    edit_key: Optional[str] = None


class FeedResponse(BaseModel):
    token: str
    feed_url: str
    webcal_url: str
    google_subscribe_url: str


class FeedEventItem(BaseModel):
    short_id: str
    share_url: str
    event: EventData


class FeedListResponse(FeedResponse):
    events: list[FeedEventItem]
