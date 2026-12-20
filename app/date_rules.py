"""Deterministic relative-date rules used to double-check the LLM's date arithmetic.

LLMs are good at reading messy copy but occasionally miscount weekdays
("下週三" landing on the wrong Wednesday). These rules recompute every date
expression we can recognise in the post, so the backend can verify — and when
unambiguous, correct — the date returned by Gemini without a second API call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

WEEKDAY_CHARS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "七": 6}

_WEEK_WORD = r"(?:週|周|禮拜|星期)"
_REL_WEEK = re.compile(rf"(下下|下個?|這個?|本|今)\s*{_WEEK_WORD}\s*([一二三四五六日天七])")
_REL_DAY = re.compile(r"(大後天|後天|明天|明晚|明早|今天|今晚|今早)")
_MONTH_DAY = re.compile(
    r"(?<![\d/])(?:(20\d{2})\s*[/.\-年]\s*)?(\d{1,2})\s*(?:/|月)\s*(\d{1,2})\s*(?:日|號)?(?![\d/])"
    r"(?:\s*[（(]\s*(?:週|周|星期|禮拜)?\s*([一二三四五六日天])\s*[)）])?"
)
_EVENING = re.compile(r"(晚上|下午|傍晚|今晚|明晚|夜間)")

_REL_DAY_OFFSET = {
    "今天": 0, "今晚": 0, "今早": 0,
    "明天": 1, "明晚": 1, "明早": 1,
    "後天": 2,
    "大後天": 3,
}


@dataclass(frozen=True)
class DateHint:
    phrase: str
    resolved: date
    stated_weekday: int | None = None  # weekday written next to the date, e.g. 1/7（三）

    @property
    def weekday_conflict(self) -> bool:
        return self.stated_weekday is not None and self.stated_weekday != self.resolved.weekday()


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def find_date_hints(text: str, anchor: date) -> list[DateHint]:
    """Return every date expression found in *text*, resolved against *anchor*."""
    hints: list[DateHint] = []
    seen: set[tuple[str, date]] = set()

    def add(phrase: str, resolved: date, stated_weekday: int | None = None) -> None:
        key = (phrase, resolved)
        if key not in seen:
            seen.add(key)
            hints.append(DateHint(phrase=phrase, resolved=resolved, stated_weekday=stated_weekday))

    for m in _REL_WEEK.finditer(text):
        prefix, day_char = m.group(1), m.group(2)
        weeks = 2 if prefix == "下下" else 1 if prefix.startswith("下") else 0
        add(m.group(0), _monday(anchor) + timedelta(weeks=weeks, days=WEEKDAY_CHARS[day_char]))

    for m in _REL_DAY.finditer(text):
        add(m.group(0), anchor + timedelta(days=_REL_DAY_OFFSET[m.group(1)]))

    for m in _MONTH_DAY.finditer(text):
        year_s, month_s, day_s = m.group(1), m.group(2), m.group(3)
        month, day = int(month_s), int(day_s)
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        year = int(year_s) if year_s else anchor.year
        try:
            resolved = date(year, month, day)
        except ValueError:
            continue
        # "1/5" written in late December means next January.
        if not year_s and (anchor - resolved).days > 60:
            try:
                resolved = date(year + 1, month, day)
            except ValueError:
                continue
        weekday_char = m.group(4)
        add(m.group(0).strip(), resolved, WEEKDAY_CHARS[weekday_char] if weekday_char else None)

    return hints


def mentions_evening(text: str) -> bool:
    return bool(_EVENING.search(text))
