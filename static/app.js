"use strict";

const SAMPLE_POSTS = {
  lecture:
    "【資科系學會講座】下週三晚上 19:00 在大仁樓 201 教室，邀請學長回來分享實習面試經驗！線上同步直播連結：https://meet.google.com/abc-defg-hij ，報名表單請見留言區，記得自備環保杯喔～",
  party:
    "🔥 吉他社期末草地音樂會暨烤肉聚會！\n這週六下午 17:30 ~ 21:00 在學生活動中心前草坪舉行，免費入場還有飲料暢飲！\n報名表單：https://forms.gle/example12345\n小提醒：晚上風大記得帶薄外套。",
  date:
    "📢 AI 繪圖工作坊開放報名\n報名截止：12/28\n活動日期：1/7（四）14:00-17:00\n地點：圖書館 B1 創客空間\n名額 30 人，報名 👉 https://forms.gle/workshop2027\n請自備筆電與充電器",
  missing:
    "各位社員好～期末社大準備要舉辦啦，地點暫定在綜合大樓 305，詳情之後會再公告，大家記得把時間留出來喔！",
};

const WEEKDAYS = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
const LS = { feed: "jiu.feedToken", keys: "jiu.editKeys" };
const MAX_IMAGE_EDGE = 1600;

const $ = (id) => document.getElementById(id);

const state = {
  mode: "text",
  image: null, // { base64, mime, name }
  record: null, // { short_id, edit_key, share_url } for the event shown in the editor
  dirty: false,
  feed: null,
};

/* ---------- small utilities ---------- */

function showToast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add("hidden"), 2600);
}

function showError(msg) {
  const box = $("global-alert");
  if (!msg) return box.classList.add("hidden");
  box.textContent = msg;
  box.classList.remove("hidden");
  box.scrollIntoView({ behavior: "smooth", block: "center" });
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  let data = null;
  try {
    data = await res.json();
  } catch (_) {
    /* non-JSON body */
  }
  if (!res.ok) {
    let detail = data && data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => (d.msg || "").replace(/^Value error, /, "")).join("；");
    const err = new Error(detail || `伺服器錯誤（${res.status}）`);
    err.status = res.status;
    throw err;
  }
  return data;
}

async function copyText(text, okMsg) {
  // Clipboard access differs per browser / in-app webview (LINE, IG); never let it break the flow.
  try {
    await navigator.clipboard.writeText(text);
    showToast(okMsg);
    return true;
  } catch (_) {
    /* fall through */
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    if (ok) {
      showToast(okMsg);
      return true;
    }
  } catch (_) {
    /* fall through */
  }
  showToast("瀏覽器不允許自動複製，請長按連結手動複製");
  return false;
}

function parseLocal(str) {
  // "YYYY-MM-DDTHH:MM" interpreted as Asia/Taipei wall time.
  const [d, t] = str.split("T");
  const [y, m, day] = d.split("-").map(Number);
  const [hh, mm] = (t || "00:00").split(":").map(Number);
  return { y, m, day, hh, mm, date: new Date(Date.UTC(y, m - 1, day, hh - 8, mm)) };
}

function taipeiToday() {
  const now = new Date(Date.now() + 8 * 3600 * 1000);
  return Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
}

function countdownLabel(startStr, endStr) {
  const s = parseLocal(startStr);
  const e = parseLocal(endStr);
  const now = Date.now();
  if (e.date.getTime() < now) return { text: "已結束", cls: "is-past" };
  if (s.date.getTime() <= now) return { text: "進行中", cls: "is-soon" };
  const days = Math.round((Date.UTC(s.y, s.m - 1, s.day) - taipeiToday()) / 86400000);
  if (days === 0) {
    const hrs = Math.max(1, Math.round((s.date.getTime() - now) / 3600000));
    return { text: `今天，再 ${hrs} 小時`, cls: "is-soon" };
  }
  if (days === 1) return { text: "明天", cls: "is-soon" };
  return { text: `還有 ${days} 天`, cls: "" };
}

function timeRange(startStr, endStr) {
  const s = parseLocal(startStr);
  const e = parseLocal(endStr);
  const hm = (p) => `${String(p.hh).padStart(2, "0")}:${String(p.mm).padStart(2, "0")}`;
  if (startStr.slice(0, 10) === endStr.slice(0, 10)) return `${hm(s)} – ${hm(e)}`;
  return `${hm(s)} – ${e.m}/${e.day} ${hm(e)}`;
}

function reminderLabel(min) {
  min = Number(min) || 0;
  if (!min) return "不提醒";
  if (min % 1440 === 0) return `活動前 ${min / 1440} 天，由手機行事曆通知`;
  if (min % 60 === 0) return `活動前 ${min / 60} 小時，由手機行事曆通知`;
  return `活動前 ${min} 分鐘，由手機行事曆通知`;
}

function renderSheet(ev, prefix) {
  // prefix "pv" (editor preview) or "sv" (shared page)
  const s = parseLocal(ev.start_time);
  const weekday = WEEKDAYS[new Date(Date.UTC(s.y, s.m - 1, s.day)).getUTCDay()];
  $(`${prefix}-month`).textContent = `${s.y} 年 ${s.m} 月`;
  $(`${prefix}-day`).textContent = s.day;
  $(`${prefix}-weekday`).textContent = weekday;
  const cd = countdownLabel(ev.start_time, ev.end_time);
  const cdEl = $(`${prefix}-countdown`);
  cdEl.textContent = cd.text;
  cdEl.className = `pv-countdown ${cd.cls}`;
}

/* ---------- storage ---------- */

function getEditKeys() {
  try {
    return JSON.parse(localStorage.getItem(LS.keys) || "{}");
  } catch (_) {
    return {};
  }
}
function rememberEditKey(shortId, key) {
  const keys = getEditKeys();
  keys[shortId] = key;
  localStorage.setItem(LS.keys, JSON.stringify(keys));
}

/* ---------- health ---------- */

async function checkHealth() {
  const badge = $("model-badge");
  try {
    const data = await api("/api/health");
    if (data.gemini_configured) {
      badge.classList.add("ok");
      $("model-badge-text").textContent = data.model;
    } else {
      badge.classList.add("warn");
      $("model-badge-text").textContent = "未設定 API 金鑰";
    }
  } catch (_) {
    badge.classList.add("warn");
    $("model-badge-text").textContent = "離線";
  }
}

/* ---------- input: text / image ---------- */

function setMode(mode) {
  state.mode = mode;
  const isText = mode === "text";
  $("tab-text").classList.toggle("is-active", isText);
  $("tab-image").classList.toggle("is-active", !isText);
  $("tab-text").setAttribute("aria-selected", String(isText));
  $("tab-image").setAttribute("aria-selected", String(!isText));
  $("pane-text").classList.toggle("hidden", !isText);
  $("pane-image").classList.toggle("hidden", isText);
}

function updateCharCount() {
  $("char-count").textContent = `${$("post-input").value.length} / 4000`;
}

function loadImageFile(file) {
  if (!file) return;
  if (!/^image\/(png|jpeg|webp)$/.test(file.type)) {
    showError("圖片只支援 JPG、PNG、WebP。");
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(1, MAX_IMAGE_EDGE / Math.max(img.width, img.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(img.width * scale);
      canvas.height = Math.round(img.height * scale);
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      const dataUrl = canvas.toDataURL("image/jpeg", 0.85);
      state.image = { base64: dataUrl.split(",")[1], mime: "image/jpeg", name: file.name || "貼上的圖片" };
      $("image-preview").src = dataUrl;
      $("image-preview").classList.remove("hidden");
      document.querySelector(".dz-empty").classList.add("hidden");
      $("image-remove-btn").classList.remove("hidden");
      const kb = Math.round((state.image.base64.length * 3) / 4 / 1024);
      $("image-meta").textContent = `${canvas.width}×${canvas.height}，約 ${kb} KB`;
      showError("");
    };
    img.onerror = () => showError("這張圖片讀不出來，換一張試試。");
    img.src = reader.result;
  };
  reader.readAsDataURL(file);
}

function clearImage() {
  state.image = null;
  $("image-input").value = "";
  $("image-preview").classList.add("hidden");
  $("image-preview").removeAttribute("src");
  document.querySelector(".dz-empty").classList.remove("hidden");
  $("image-remove-btn").classList.add("hidden");
  $("image-meta").textContent = "";
}

/* ---------- editor ---------- */

function formEvent() {
  return {
    title: $("ev-title").value.trim() || "未命名活動",
    start_time: $("ev-start").value,
    end_time: $("ev-end").value,
    location: $("ev-location").value.trim(),
    url: $("ev-url").value.trim(),
    notes: $("ev-notes").value.trim(),
    reminder_minutes: parseInt($("ev-reminder").value, 10) || 0,
  };
}

function fillForm(ev) {
  $("ev-title").value = ev.title;
  $("ev-start").value = ev.start_time;
  $("ev-end").value = ev.end_time;
  $("ev-location").value = ev.location;
  $("ev-url").value = ev.url;
  $("ev-notes").value = ev.notes;
  const sel = $("ev-reminder");
  if (![...sel.options].some((o) => o.value === String(ev.reminder_minutes))) {
    sel.add(new Option(`活動前 ${ev.reminder_minutes} 分鐘`, String(ev.reminder_minutes)));
  }
  sel.value = String(ev.reminder_minutes);
}

function validateForm() {
  const ev = formEvent();
  const err = $("form-error");
  const endInput = $("ev-end");
  let msg = "";
  if (!ev.start_time || !ev.end_time) msg = "開始和結束時間都要填。";
  else if (ev.end_time <= ev.start_time) msg = "結束時間要比開始時間晚。";
  else if (ev.url && !/^https?:\/\/[^\s.]+\.[^\s]+/i.test(ev.url)) msg = "連結要以 http:// 或 https:// 開頭。";
  endInput.classList.toggle("is-invalid", msg.startsWith("結束"));
  err.textContent = msg;
  err.classList.toggle("hidden", !msg);
  ["google-cal-btn", "download-ics-btn", "share-btn", "mb-google", "mb-ics", "mb-share"].forEach((id) => {
    const el = $(id);
    el.toggleAttribute("aria-disabled", !!msg);
    el.style.pointerEvents = msg ? "none" : "";
    el.style.opacity = msg ? "0.5" : "";
  });
  return !msg;
}

function renderPreview() {
  const ev = formEvent();
  if (!ev.start_time || !ev.end_time) return;
  renderSheet(ev, "pv");
  $("pv-title").textContent = ev.title;
  $("pv-time").textContent = timeRange(ev.start_time, ev.end_time);
  $("pv-location").textContent = ev.location || "未提供";
  $("pv-url-row").classList.toggle("hidden", !ev.url);
  $("pv-url").href = ev.url || "#";
  $("pv-url").textContent = ev.url;
  $("pv-notes-row").classList.toggle("hidden", !ev.notes);
  $("pv-notes").textContent = ev.notes;
  $("pv-reminder").textContent = reminderLabel(ev.reminder_minutes);
  const open = $("ev-url-open");
  open.classList.toggle("hidden", !/^https?:\/\//i.test(ev.url));
  open.href = ev.url || "#";
}

let linkTimer = null;
function onFormChange() {
  const ok = validateForm();
  renderPreview();
  if (state.record) {
    state.dirty = true;
    $("dirty-bar").classList.remove("hidden");
  }
  clearTimeout(linkTimer);
  if (!ok) return;
  linkTimer = setTimeout(async () => {
    try {
      const data = await api("/api/links", { method: "POST", body: JSON.stringify(formEvent()) });
      setCalendarLinks(data.google_calendar_url, data.outlook_calendar_url);
    } catch (_) {
      /* validation already shown inline */
    }
  }, 250);
}

function setCalendarLinks(google, outlook) {
  $("google-cal-btn").href = google;
  $("mb-google").href = google;
  $("outlook-cal-btn").href = outlook;
}

/* ---------- parse ---------- */

let loadingTicker = null;
function setLoading(on) {
  const btn = $("parse-btn");
  btn.disabled = on;
  btn.textContent = on ? "整理中…" : "整理成行事曆活動";
  $("loading-state").classList.toggle("hidden", !on);
  if (on) {
    $("empty-state").classList.add("hidden");
    $("result-section").classList.add("hidden");
    const t0 = performance.now();
    const steps = ["AI 正在讀公告", "推算日期中", "整理地點與連結"];
    loadingTicker = setInterval(() => {
      const s = (performance.now() - t0) / 1000;
      $("loading-timer").textContent = `${s.toFixed(1)}s`;
      $("loading-text").textContent = steps[Math.min(steps.length - 1, Math.floor(s / 1.6))];
    }, 100);
    if (window.innerWidth < 960) $("loading-state").scrollIntoView({ behavior: "smooth", block: "start" });
  } else {
    clearInterval(loadingTicker);
  }
}

async function handleParse() {
  const text = state.mode === "text" ? $("post-input").value.trim() : $("image-note").value.trim();
  if (state.mode === "text" && !text) return showError("先貼上活動文案，或點一個範例試試。");
  if (state.mode === "image" && !state.image) return showError("先選一張海報或貼文截圖。");
  showError("");
  setLoading(true);
  const hadResult = !$("result-section").classList.contains("hidden");
  try {
    const body = { text, reminder_minutes: parseInt($("ev-reminder").value, 10) || 60 };
    if (state.mode === "image") {
      body.image_base64 = state.image.base64;
      body.image_mime = state.image.mime;
    }
    const data = await api("/api/parse", { method: "POST", body: JSON.stringify(body) });
    showResult(data);
  } catch (err) {
    setLoading(false);
    $(hadResult ? "result-section" : "empty-state").classList.remove("hidden");
    showError(err.message || "解析失敗，請稍後再試。");
    return;
  }
  setLoading(false);
}

function showResult(data) {
  state.record = null;
  state.dirty = false;
  $("share-result").classList.add("hidden");
  $("dirty-bar").classList.add("hidden");

  fillForm(data.event);
  validateForm();
  renderPreview();
  setCalendarLinks(data.google_calendar_url, data.outlook_calendar_url);

  const warnings = data.debug.warnings || [];
  const wb = $("warning-box");
  if (warnings.length) {
    wb.innerHTML = "<ul></ul>";
    warnings.forEach((w) => {
      const li = document.createElement("li");
      li.textContent = w;
      wb.firstChild.appendChild(li);
    });
    wb.classList.remove("hidden");
  } else {
    wb.classList.add("hidden");
  }

  const dc = data.debug.date_check;
  const dcEl = $("date-check");
  dcEl.className = "date-check";
  if (dc && dc.status === "verified") {
    dcEl.textContent = `日期已核對：「${dc.phrase}」＝ ${dc.rule_date}`;
  } else if (dc && dc.status === "corrected") {
    dcEl.textContent = `日期已修正：「${dc.phrase}」應為 ${dc.rule_date}（AI 原本算成 ${dc.llm_date}）`;
    dcEl.classList.add("is-fixed");
  } else if (dc && dc.status === "mismatch") {
    dcEl.textContent = "公告裡有好幾個日期，請確認是不是這一天";
    dcEl.classList.add("is-unsure");
  } else {
    dcEl.textContent = "";
  }
  dcEl.classList.toggle("hidden", !dcEl.textContent);

  const d = data.debug;
  $("dbg-model").textContent = d.model;
  $("dbg-mode").textContent = d.input_mode === "image" ? "海報截圖（多模態）" : "純文字";
  $("dbg-anchor").textContent = d.anchor_datetime;
  $("dbg-tokens").textContent =
    d.total_tokens != null ? `輸入 ${d.prompt_tokens ?? "-"}／輸出 ${d.output_tokens ?? "-"}／共 ${d.total_tokens}` : "無統計";
  $("dbg-latency").textContent = d.latency_ms != null ? `${(d.latency_ms / 1000).toFixed(2)} 秒（呼叫 ${d.attempts} 次）` : "-";
  $("dbg-datecheck").textContent = dc ? dc.status : "-";
  $("dbg-json").textContent = d.raw_json;

  $("empty-state").classList.add("hidden");
  $("result-section").classList.remove("hidden");
  const sheet = $("event-sheet");
  sheet.classList.remove("is-new");
  void sheet.offsetWidth;
  sheet.classList.add("is-new");
  $("mobile-bar").classList.remove("hidden");
  document.body.classList.add("has-mobile-bar");
  if (window.innerWidth < 960) $("result-section").scrollIntoView({ behavior: "smooth", block: "start" });
  showToast("整理好了，確認一下內容");
}

/* ---------- ics ---------- */

async function handleDownloadIcs() {
  if (!validateForm()) return;
  const ev = formEvent();
  try {
    const res = await fetch("/api/ics", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ev),
    });
    if (!res.ok) throw new Error((await res.json()).detail || "無法產生 .ics");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${ev.title.slice(0, 30) || "event"}.ics`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast("已下載 .ics，打開就能加入行事曆");
  } catch (err) {
    showError(`下載失敗：${err.message}`);
  }
}

/* ---------- share & save ---------- */

async function ensureFeed() {
  if (state.feed) return state.feed;
  const token = localStorage.getItem(LS.feed);
  if (token) {
    try {
      state.feed = await api(`/api/feed/${encodeURIComponent(token)}`);
      return state.feed;
    } catch (err) {
      if (err.status !== 404) throw err;
      localStorage.removeItem(LS.feed);
    }
  }
  state.feed = await api("/api/feed", { method: "POST" });
  localStorage.setItem(LS.feed, state.feed.token);
  return state.feed;
}

async function ensureRecord() {
  if (state.record && !state.dirty) return state.record;
  if (state.record && state.dirty) return updateRecord();
  const data = await api("/api/share", { method: "POST", body: JSON.stringify(formEvent()) });
  state.record = { short_id: data.short_id, edit_key: data.edit_key, share_url: data.share_url };
  rememberEditKey(data.short_id, data.edit_key);
  return state.record;
}

async function updateRecord() {
  const r = state.record;
  const data = await api(`/api/events/${r.short_id}`, {
    method: "PUT",
    headers: { "X-Edit-Key": r.edit_key },
    body: JSON.stringify(formEvent()),
  });
  state.dirty = false;
  $("dirty-bar").classList.add("hidden");
  setCalendarLinks(data.google_calendar_url, data.outlook_calendar_url);
  refreshMine();
  return r;
}

function showSharePanel(r) {
  $("share-url-input").value = r.share_url;
  $("open-share-btn").href = r.share_url;
  const ev = formEvent();
  const s = parseLocal(ev.start_time);
  const msg = `${ev.title}\n${s.m}/${s.day} ${timeRange(ev.start_time, ev.end_time)}${ev.location ? "｜" + ev.location : ""}\n點連結一鍵加入行事曆：${r.share_url}`;
  $("line-share-btn").href = `https://line.me/R/share?text=${encodeURIComponent(msg)}`;
  $("line-share-btn").dataset.msg = msg;
  $("native-share-btn").classList.toggle("hidden", !navigator.share);
  $("share-qr").src = `/api/events/${r.short_id}/qr.svg`;
  $("share-result").classList.remove("hidden");
  loadShareStats(r.short_id);
}

async function loadShareStats(shortId) {
  try {
    const s = await api(`/api/events/${shortId}/stats`);
    $("share-stats").textContent = s.views ? `已經有 ${s.views} 人打開過這個連結` : "還沒有人打開，傳出去吧";
  } catch (_) {
    $("share-stats").textContent = "";
  }
}

async function handleShare() {
  if (!validateForm()) return;
  const btns = [$("share-btn"), $("mb-share")];
  btns.forEach((b) => (b.disabled = true));
  try {
    const r = await ensureRecord();
    showSharePanel(r);
    $("share-result").scrollIntoView({ behavior: "smooth", block: "nearest" });
    await copyText(r.share_url, "分享連結已複製，貼到群組就好");
  } catch (err) {
    showError(`產生分享連結失敗：${err.message}`);
  } finally {
    btns.forEach((b) => (b.disabled = false));
  }
}

async function handleSaveMine() {
  if (!validateForm()) return;
  try {
    const feed = await ensureFeed();
    const r = await ensureRecord();
    await api(`/api/feed/${feed.token}/events/${r.short_id}`, { method: "POST" });
    await refreshMine();
    showSharePanel(r);
    showToast("已存到你的訂閱日曆");
    if (!localStorage.getItem("jiu.subscribedHint")) {
      localStorage.setItem("jiu.subscribedHint", "1");
      openMine();
    }
  } catch (err) {
    showError(`存檔失敗：${err.message}`);
  }
}

/* ---------- my calendar drawer ---------- */

function openMine() {
  $("mine-drawer").classList.add("is-open");
  $("mine-drawer").setAttribute("aria-hidden", "false");
  $("mine-backdrop").classList.remove("hidden");
  refreshMine();
  $("close-mine-btn").focus();
}
function closeMine() {
  $("mine-drawer").classList.remove("is-open");
  $("mine-drawer").setAttribute("aria-hidden", "true");
  $("mine-backdrop").classList.add("hidden");
}

async function refreshMine() {
  const token = localStorage.getItem(LS.feed);
  $("mine-setup").classList.toggle("hidden", !!token);
  $("mine-ready").classList.toggle("hidden", !token);
  if (!token) return;
  try {
    state.feed = await api(`/api/feed/${encodeURIComponent(token)}`);
  } catch (err) {
    if (err.status === 404) {
      localStorage.removeItem(LS.feed);
      state.feed = null;
      return refreshMine();
    }
    return;
  }
  const f = state.feed;
  $("feed-webcal-btn").href = f.webcal_url;
  $("feed-google-btn").href = f.google_subscribe_url;
  $("feed-url-input").value = f.feed_url;

  const list = $("mine-list");
  list.innerHTML = "";
  f.events.forEach((item) => {
    const ev = item.event;
    const s = parseLocal(ev.start_time);
    const past = parseLocal(ev.end_time).date.getTime() < Date.now();
    const li = document.createElement("li");
    li.className = `mine-item${past ? " is-past" : ""}`;
    li.innerHTML = `
      <div class="mine-date"><b></b><span></span></div>
      <div class="mine-info"><a target="_blank" rel="noopener"></a><span></span></div>
      <button type="button" class="btn btn-quiet btn-sm">移除</button>`;
    li.querySelector(".mine-date b").textContent = s.day;
    li.querySelector(".mine-date span").textContent = `${s.m} 月`;
    const a = li.querySelector(".mine-info a");
    a.textContent = ev.title;
    a.href = item.share_url;
    li.querySelector(".mine-info span").textContent = `${timeRange(ev.start_time, ev.end_time)}${ev.location ? "｜" + ev.location : ""}`;
    li.querySelector("button").addEventListener("click", async () => {
      try {
        await api(`/api/feed/${f.token}/events/${item.short_id}`, { method: "DELETE" });
        showToast("已從訂閱日曆移除");
        refreshMine();
      } catch (err) {
        showError(err.message);
      }
    });
    list.appendChild(li);
  });
  $("mine-empty").classList.toggle("hidden", f.events.length > 0);
  const upcoming = f.events.filter((i) => parseLocal(i.event.end_time).date.getTime() >= Date.now()).length;
  $("mine-count").textContent = upcoming;
  $("mine-count").classList.toggle("hidden", upcoming === 0);
}

/* ---------- shared page ---------- */

async function loadSharedEventPage(shortId) {
  $("creator-view").classList.add("hidden");
  $("shared-view").classList.remove("hidden");
  try {
    const data = await api(`/api/events/${encodeURIComponent(shortId)}?view=1`);
    const ev = data.event;
    document.title = `${ev.title}｜揪活動`;
    renderSheet(ev, "sv");
    $("shared-title").textContent = ev.title;
    $("shared-time").textContent = timeRange(ev.start_time, ev.end_time);
    $("shared-location").textContent = ev.location || "未提供";
    $("shared-url-row").classList.toggle("hidden", !ev.url);
    $("shared-url").href = ev.url || "#";
    $("shared-url").textContent = ev.url;
    $("shared-notes-row").classList.toggle("hidden", !ev.notes);
    $("shared-notes").textContent = ev.notes;
    $("shared-reminder").textContent = reminderLabel(ev.reminder_minutes);
    $("shared-google-btn").href = data.google_calendar_url;
    $("shared-outlook-btn").href = data.outlook_calendar_url;
    $("shared-ics-btn").href = `/api/events/${encodeURIComponent(shortId)}/ics`;
    $("shared-copy-btn").addEventListener("click", () => copyText(data.share_url, "連結已複製"));
    $("shared-save-btn").addEventListener("click", async () => {
      try {
        const feed = await ensureFeed();
        await api(`/api/feed/${feed.token}/events/${shortId}`, { method: "POST" });
        showToast("已存到你的訂閱日曆");
        openMine();
      } catch (err) {
        showError(err.message);
      }
    });
  } catch (err) {
    $("shared-title").textContent = "找不到這個活動";
    $("sv-day").textContent = "?";
    showError(err.message || "這個分享連結可能打錯了。");
  }
}

/* ---------- bindings ---------- */

function bind() {
  $("tab-text").addEventListener("click", () => setMode("text"));
  $("tab-image").addEventListener("click", () => setMode("image"));
  $("post-input").addEventListener("input", updateCharCount);
  $("post-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) handleParse();
  });

  $("paste-btn").addEventListener("click", async () => {
    try {
      $("post-input").value = await navigator.clipboard.readText();
      updateCharCount();
      showToast("已貼上");
    } catch (_) {
      showToast("瀏覽器不讓網頁讀剪貼簿，請長按輸入框貼上");
    }
  });
  $("clear-btn").addEventListener("click", () => {
    $("post-input").value = "";
    updateCharCount();
    showError("");
  });

  document.querySelectorAll(".chip[data-sample]").forEach((btn) =>
    btn.addEventListener("click", () => {
      setMode("text");
      $("post-input").value = SAMPLE_POSTS[btn.dataset.sample] || "";
      updateCharCount();
      showError("");
    })
  );

  const dz = $("dropzone");
  $("image-input").addEventListener("change", (e) => loadImageFile(e.target.files[0]));
  ["dragenter", "dragover"].forEach((t) =>
    dz.addEventListener(t, (e) => {
      e.preventDefault();
      dz.classList.add("is-over");
    })
  );
  ["dragleave", "drop"].forEach((t) => dz.addEventListener(t, () => dz.classList.remove("is-over")));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    loadImageFile(e.dataTransfer.files[0]);
  });
  $("image-remove-btn").addEventListener("click", () => {
    clearImage();
    $("image-input").click();
  });
  document.addEventListener("paste", (e) => {
    const item = [...(e.clipboardData?.items || [])].find((i) => i.type.startsWith("image/"));
    if (!item) return;
    e.preventDefault();
    setMode("image");
    loadImageFile(item.getAsFile());
    showToast("已貼上圖片");
  });

  $("parse-btn").addEventListener("click", handleParse);
  $("download-ics-btn").addEventListener("click", handleDownloadIcs);
  $("mb-ics").addEventListener("click", handleDownloadIcs);
  $("share-btn").addEventListener("click", handleShare);
  $("mb-share").addEventListener("click", handleShare);
  $("save-mine-btn").addEventListener("click", handleSaveMine);
  $("copy-share-btn").addEventListener("click", () => copyText($("share-url-input").value, "已複製"));
  $("native-share-btn").addEventListener("click", () => {
    navigator.share({ title: formEvent().title, text: $("line-share-btn").dataset.msg }).catch(() => {});
  });
  $("update-share-btn").addEventListener("click", async () => {
    if (!validateForm()) return;
    try {
      await updateRecord();
      showToast("已更新，朋友重新打開就會看到新內容");
    } catch (err) {
      showError(err.message);
    }
  });

  ["ev-title", "ev-start", "ev-end", "ev-location", "ev-url", "ev-notes", "ev-reminder"].forEach((id) =>
    $(id).addEventListener("input", onFormChange)
  );

  $("open-mine-btn").addEventListener("click", openMine);
  $("close-mine-btn").addEventListener("click", closeMine);
  $("mine-backdrop").addEventListener("click", closeMine);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeMine();
  });
  $("create-feed-btn").addEventListener("click", async () => {
    try {
      await ensureFeed();
      await refreshMine();
      showToast("訂閱日曆建立好了");
    } catch (err) {
      showError(err.message);
    }
  });
  $("copy-feed-btn").addEventListener("click", () => copyText($("feed-url-input").value, "訂閱網址已複製"));
}

/* ---------- init ---------- */

function init() {
  bind();
  checkHealth();
  refreshMine();
  updateCharCount();

  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

  const shareMatch = location.pathname.match(/^\/e\/([a-zA-Z0-9_-]+)$/);
  if (shareMatch) return loadSharedEventPage(shareMatch[1]);

  // Android "share to" (Web Share Target) or ?text= links.
  const params = new URLSearchParams(location.search);
  const incoming = [params.get("title"), params.get("text"), params.get("url")].filter(Boolean).join("\n").trim();
  if (incoming) {
    $("post-input").value = incoming.slice(0, 4000);
    updateCharCount();
    history.replaceState(null, "", "/");
    handleParse();
  }
}

init();
