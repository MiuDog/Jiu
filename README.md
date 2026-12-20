# 揪活動：社群活動文案一鍵轉行事曆

TAICA 生成式 AI 期末專案。把 IG／Threads／LINE 上的活動公告（**文字或海報截圖**）丟進來，透過**單次 Google Gemini API 呼叫**整理成活動，再由**確定性程式**重新核對日期，最後一鍵加入 Google／Apple／Outlook 行事曆，或用短網址丟進群組揪朋友。

| 問題 | 揪活動的做法 |
| --- | --- |
| 在哪裡操作？ | 響應式網頁：手機、電腦打開網址就能用；手機可「加入主畫面」變成 App（PWA），Android 還能從 IG／LINE 直接「分享」到揪活動 |
| 電腦關機還能用嗎？ | 可以。部署在 Render 雲端主機，不依賴個人電腦 |
| 提醒誰發？ | 寫進行事曆活動本身（`.ics` 的 `VALARM`），由手機行事曆原生通知，網站休眠也不會漏 |
| AI 算錯日期怎麼辦？ | 後端用規則重算「下週三」「12/5（六）」等字詞，不一致就自動修正並提示 |

## 功能

- **兩種輸入**：貼文字，或上傳／拖曳／Ctrl+V 貼上海報截圖（Gemini 多模態，仍只呼叫 1 次）
- **日期規則校正**：今天／明天／後天、這週／下週／下下週X、M/D、M月D日、跨年；另外檢查「1/7（三）」這種日期和星期是否對得上
- **其他防呆**：沒寫結束時間補 2 小時、沒寫日期暫填並提示、「晚上 7 點」被寫成 07:00 會提示、已經過去的日期會提示、AI 改寫過的網址改用原文、多個連結時其餘連結保留在備註
- **可編輯預覽**：每一欄都能改，撕頁式日曆預覽即時更新，含倒數天數
- **匯出**：Google 日曆、Outlook 網頁版、`.ics`（含提醒）
- **群組分享**：短網址 `/e/{id}`、QR Code、傳到 LINE、系統分享選單；分享連結在 LINE 會顯示活動標題與時間的預覽卡片；建立者改內容後可「更新分享內容」，朋友看到的是新版本；顯示有幾人打開過
- **個人訂閱日曆**：免帳號，產生專屬 `webcal://` 訂閱網址；存進來的活動自動出現在手機行事曆，修改也會同步
- **穩定性**：主要模型 503 時自動重試，再改用備援模型；429 額度用完顯示友善訊息；每個 IP 每分鐘限制解析次數以保護免費額度

## 本機啟動（Windows）

```powershell
python -m venv .venv
```
```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```
複製 `.env.example` 為 `.env`，填入 [Google AI Studio](https://aistudio.google.com/apikey) 的金鑰（`BASE_URL` 本機請留空）。
```powershell
.venv\Scripts\python -m uvicorn app.main:app --reload
```
打開 `http://127.0.0.1:8000`。

## 雲端部署（Render + Neon）

1. 上傳到 GitHub（`.env` 已被 `.gitignore` 排除）。
2. 到 [Neon](https://neon.tech) 建立免費專案，複製連線字串（`postgresql://...?sslmode=require`）。
3. Render → New → Blueprint，選這個 repo（會讀 `render.yaml`）。
4. 在 Render 的 Environment 填入：
   - `GEMINI_API_KEY`
   - `DATABASE_URL`：Neon 的連線字串
   - `BASE_URL`：Render 給的網址（例如 `https://social-event-calendar.onrender.com`）
5. 部署完成後打開 `/api/health`，`"database": "postgres"` 代表已連上雲端資料庫。

有設定 `DATABASE_URL` 時，分享連結和訂閱日曆存在 Neon，Render 主機休眠或重新部署都不會遺失；沒設定時改用本機 SQLite（開發與測試用）。

> Render 免費方案閒置約 15 分鐘會休眠，下次開啟需等 30 秒至 1 分鐘。

## 測試與評測

```powershell
.venv\Scripts\python -m pytest -q
```
32 個自動化測試，Gemini 以假物件取代，不花額度（設定 `DATABASE_URL` 時改對 PostgreSQL 執行）：日期規則、校正邏輯、重試與備援、429、限流、分享編輯權限、訂閱日曆、QR、PWA。

```powershell
.venv\Scripts\python scripts\run_eval.py
```
用真實 Gemini 跑 10 則貼文（約 10 次 API 呼叫），輸出 [docs/eval_report.md](docs/eval_report.md)。

## API 一覽

| 方法 | 路徑 | 說明 |
| --- | --- | --- |
| POST | `/api/parse` | 文字或圖片 → 活動（唯一呼叫 AI 的地方） |
| POST | `/api/links`、`/api/ics` | 產生行事曆連結／下載 `.ics` |
| POST | `/api/share` | 建立分享短網址，回傳 `edit_key` |
| PUT | `/api/events/{id}` | 用 `X-Edit-Key` 修改已分享活動 |
| GET | `/api/events/{id}`、`/ics`、`/qr.svg`、`/stats` | 分享活動資料、檔案、QR、瀏覽數 |
| POST | `/api/feed` | 建立個人訂閱日曆 |
| GET／POST／DELETE | `/api/feed/{token}`、`/api/feed/{token}/events/{id}` | 列出／加入／移除 |
| GET | `/feed/{token}.ics` | 訂閱用的行事曆 Feed |

簡報可用的設計說明、調整過程與反思整理在 [docs/簡報素材.md](docs/簡報素材.md)。
