"""Run the 10 evaluation posts through the real Gemini API and write docs/eval_report.md.

Usage:  python scripts/run_eval.py        (needs GEMINI_API_KEY in .env; ~10 API calls)
Compares the raw LLM date with the date after deterministic rule checking.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from app.llm_service import TAIPEI_TZ, parse_event_with_gemini  # noqa: E402

SPACING_SECONDS = 7  # stay under the free-tier requests-per-minute limit


def main() -> None:
    spec = json.loads((ROOT / "scripts" / "eval_cases.json").read_text(encoding="utf-8"))
    anchor = datetime.strptime(spec["anchor"], "%Y-%m-%dT%H:%M").replace(tzinfo=TAIPEI_TZ)
    rows, totals = [], {"n": 0, "raw_start": 0, "final_start": 0, "end": 0, "end_n": 0,
                        "loc": 0, "loc_n": 0, "url": 0, "url_n": 0, "tokens": [], "latency": []}

    for i, case in enumerate(spec["cases"]):
        if i:
            time.sleep(SPACING_SECONDS)
        exp = case["expect"]
        try:
            event, dbg = parse_event_with_gemini(case["text"], 60, now_taipei=anchor)
        except Exception as exc:  # noqa: BLE001
            rows.append(f"| {case['id']} | {case['type']} | 呼叫失敗：{exc} | | | | | |")
            continue
        raw = json.loads(dbg.raw_json)
        totals["n"] += 1
        totals["tokens"].append(dbg.total_tokens or 0)
        totals["latency"].append(dbg.latency_ms or 0)

        if exp.get("missing_date"):
            ok_raw = bool(raw.get("missing_date_warning")) or not raw.get("start_time")
            ok_final = any("未找到明確日期" in w for w in dbg.warnings)
            start_cell = f"缺日期偵測 {'✅' if ok_final else '❌'}"
        else:
            raw_start = (raw.get("start_time") or "")[:16].replace(" ", "T")
            ok_raw = raw_start == exp["start"]
            ok_final = event.start_time == exp["start"]
            start_cell = f"{event.start_time.replace('T', ' ')} {'✅' if ok_final else '❌'}"
        totals["raw_start"] += ok_raw
        totals["final_start"] += ok_final

        end_cell = "—"
        if "end" in exp:
            totals["end_n"] += 1
            ok = event.end_time == exp["end"]
            totals["end"] += ok
            end_cell = f"{event.end_time[11:]} {'✅' if ok else '❌'}"
        loc_cell = "—"
        if "location" in exp:
            totals["loc_n"] += 1
            ok = exp["location"] in event.location
            totals["loc"] += ok
            loc_cell = f"{event.location} {'✅' if ok else '❌'}"
        url_cell = "—"
        if "url" in exp:
            totals["url_n"] += 1
            ok = event.url.rstrip("/") == exp["url"].rstrip("/")
            totals["url"] += ok
            in_notes = exp["url"] in event.notes
            totals["url_kept"] = totals.get("url_kept", 0) + (ok or in_notes)
            url_cell = "✅" if ok else ("⚠️ 主連結選了另一個，此連結保留在備註" if in_notes else f"❌ {event.url}")
        check = dbg.date_check.status if dbg.date_check else "-"
        rows.append(
            f"| {case['id']} | {case['type']} | {'✅' if ok_raw else '❌'} | {start_cell} | {end_cell} "
            f"| {loc_cell} | {url_cell} | {check} | {dbg.total_tokens} |"
        )
        print(case["id"], "ok" if ok_final else "MISS", event.start_time, check)

    pct = lambda a, b: f"{a}/{b}（{(a / b * 100 if b else 0):.0f}%）"  # noqa: E731
    n = totals["n"]
    avg_tokens = sum(totals["tokens"]) / max(1, n)
    avg_latency = sum(totals["latency"]) / max(1, n) / 1000
    report = [
        "# 解析準確率評測報告",
        "",
        f"- 執行時間：{datetime.now(TAIPEI_TZ).strftime('%Y-%m-%d %H:%M')}（台灣時間）",
        f"- 模型：`{dbg.model if n else '-'}`，每則貼文只呼叫 1 次 API",
        f"- {spec['anchor_note']}",
        "",
        "## 總結",
        "",
        "| 指標 | 結果 |",
        "| --- | --- |",
        f"| 開始日期時間（AI 原始輸出） | {pct(totals['raw_start'], n)} |",
        f"| 開始日期時間（加上日期規則校正後） | {pct(totals['final_start'], n)} |",
        f"| 結束時間（含自動補 2 小時） | {pct(totals['end'], totals['end_n'])} |",
        f"| 地點 | {pct(totals['loc'], totals['loc_n'])} |",
        f"| 連結（放在連結欄） | {pct(totals['url'], totals['url_n'])} |",
        f"| 連結（沒有遺漏，含保留在備註） | {pct(totals.get('url_kept', 0), totals['url_n'])} |",
        f"| 平均 Token／次 | {avg_tokens:.0f} |",
        f"| 平均回應時間 | {avg_latency:.2f} 秒 |",
        "",
        "## 逐筆結果",
        "",
        "| # | 情境 | AI 原始日期 | 最終開始時間 | 結束 | 地點 | 連結 | 日期檢查 | Token |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        *rows,
        "",
        "日期檢查：`verified`＝AI 日期與規則一致；`corrected`＝規則自動修正；`mismatch`＝多個日期無法判斷，提醒使用者；`no_hint`＝文案沒有可驗證的日期字詞。",
        "",
    ]
    out = ROOT / "docs" / "eval_report.md"
    out.write_text("\n".join(report), encoding="utf-8")
    print(f"\nreport -> {out}")


if __name__ == "__main__":
    main()
