"use strict";

// 主要ニュース + AI・テック columns, the fitting logic that hides a headline which
// would otherwise be clipped mid-line, the severe-alert banner, and the detail sheet
// a tapped headline opens.

// ---- news ------------------------------------------------------------------
let lastNewsText = "";   // raw response of the last render — skip DOM churn when unchanged
const NEWS_PENDING_MS = 4000, NEWS_PENDING_TRIES = 5;
let newsPendingTimer = null;
async function loadNews(tries = NEWS_PENDING_TRIES) {
  const want = aiSrc;   // discard the response if the user switched source mid-flight
  try {
    const txt = await (await fetch("/api/news?ai=" + encodeURIComponent(aiSrc || ""))).text();
    if (want !== aiSrc || !txt) return;
    const data = JSON.parse(txt);
    if (!data) return;
    // The backend is still asking a source nobody used before; its answer is seconds
    // away, not a whole poll interval.
    clearTimeout(newsPendingTimer);
    if (data.aiPending && tries > 0) newsPendingTimer = setTimeout(() => loadNews(tries - 1), NEWS_PENDING_MS);
    if (txt === lastNewsText) return;           // headlines unchanged → no re-render
    lastNews = data;
    renderNews(data);
    lastNewsText = txt;   // only after a clean render, or a render that threw would
                          // make every later poll short-circuit on "unchanged"
  } catch (_) { /* keep last */ }
}

function renderNews(data) {
  // per-column empty guard: a backend cold-started during an outage returns [] —
  // keep whatever the tablet is already showing instead of blanking the column
  const aiLang = (aiSources.find((s) => s.id === aiSrc) || {}).lang || "zh";
  if ((data.ai || []).length) fillNewsList("news-ai", data.ai, aiLang);
  // 【横幅和列表必须共用这一个 last-good 判断】分开写过一版：列表留着上一份好数据、
  // 横幅却按空响应清掉。后果是后端重启（或冷启动那几秒）会把一条【仍在生效的】
  // 津波警報 从所有平板上抹掉，而同一屏的新闻列表还好端端显示着 —— 这正是后端那边
  // 「一次抓取失败不能撤掉在生效的警报」同一个坑，只是发生在前端。
  if ((data.japan || []).length) {
    fillNewsList("news-japan", data.japan, "ja");   // 主要ニュース is always Japanese
    renderAlertBanner(data.japan.filter((it) => it && it.alert));
  }
}

// The user picked another AI source: the old source's headlines — in the old
// source's font — must not sit there looking current until the next poll lands
// (or forever, if the new source is still cold and returns []). Show the loading
// placeholder in the new language, and forget the "unchanged" fingerprint so the
// next response is rendered even if it happens to be byte-identical.
function resetAiColumn(contentLang) {
  const ul = document.getElementById("news-ai");
  if (!ul) return;
  ul.lang = contentLang || "";
  ul.innerHTML = "";
  const li = document.createElement("li");
  li.className = "loading";
  li.textContent = t("noData");
  ul.appendChild(li);
  lastNewsText = "";
  if (lastNews) lastNews = { ...lastNews, ai: [] };   // or a language switch would paint the old source back
}

// ---- severe-alert banner ---------------------------------------------------
// NERV items the backend flagged `banner` (津波警報 / 特別警報 / Jアラート…): the red
// line in the news column is invisible from across a room, so the newest one is
// also spread across the top of the dashboard. It clears by age — a warning stands
// for hours, not days — or when the backend stops pinning it. No ✕ on purpose: a
// dismissable multi-hour warning would just be re-dismissed by whoever walks past.
// A 危険警報 / 特別警報 for this tablet's own city (気象庁, by municipality) comes first:
// NERV's post names a prefecture at best, and it is the one that says "here".
const BANNER_MAX_AGE_MS = 3 * 60 * 60 * 1000;
let lastBannerItems = [];
function renderAlertBanner(items) {
  lastBannerItems = Array.isArray(items) ? items : [];
  const el = document.getElementById("alert-banner");
  if (!el) return;
  const now = Date.now();
  const live = lastBannerItems.filter((it) =>
    it && it.banner && it.title && (!it.ts || now - Number(it.ts) * 1000 < BANNER_MAX_AGE_MS));
  const here = lastWarnings.filter((w) => w.level >= 4).map(warningName);
  const lines = [];
  if (here.length) lines.push(`${document.getElementById("city").textContent} ${here.join("・")}`);
  if (live[0]) lines.push(live[0].title);
  const key = lines.join("\n");
  if (el.dataset.key !== key) {                  // called every minute: do not restart the pulse for nothing
    el.dataset.key = key;
    el.innerHTML = lines.length
      ? uiIcon("warn") + `<div>${lines.map((s) => `<div class="b-line">${escapeHtml(s)}</div>`).join("")}</div>` : "";
  }
  el.classList.toggle("hidden", !lines.length);
  const dash = document.getElementById("dashboard");
  if (dash) dash.classList.toggle("has-alert", !!lines.length);
}

function fillNewsList(id, items, contentLang) {
  const ul = document.getElementById(id);
  ul.lang = contentLang || "";       // pick the font by the content's language
  ul.innerHTML = "";
  items.forEach((it) => {
    const li = document.createElement("li");
    if (it.alert) { li.className = "n-alert"; li.lang = "ja"; li.innerHTML = uiIcon("warn"); }   // NERV alerts are Japanese
    const add = (cls, text) => {
      const s = document.createElement("span");
      s.className = cls;
      s.textContent = text;
      li.appendChild(s);
      return s;
    };
    add("n-title", it.title);
    if (it.source) add("n-src", it.source);
    if (Number(it.ts)) {
      const ago = add("n-ago", "");
      ago.dataset.ts = it.ts;
      ago.lang = lang || "ja";                   // the interface's words, not the column's
    }
    li.onclick = () => openNewsSheet(it, li.lang || contentLang);
    ul.appendChild(li);
  });
  updateNewsAges(ul);
  clampListToFit(ul);
}

const NEWS_FRESH_MS = 60 * 60 * 1000;            // younger than this: the age is highlighted
function updateNewsAges(root = document) {
  const now = Date.now();
  root.querySelectorAll(".n-ago").forEach((el) => {
    const text = agoText(el.dataset.ts, now);
    if (el.textContent === text) return;
    el.textContent = text;
    el.classList.toggle("fresh", now - Number(el.dataset.ts) * 1000 < NEWS_FRESH_MS);
  });
}

// ---- detail sheet ----------------------------------------------------------
// One headline in full — the columns cut long ones — with a QR code to read the
// article on a phone: a wall tablet in kiosk mode is no place to open a news site.
// Below the earthquake overlay; a tap anywhere closes it, and so does a minute.
const SHEET_IDLE_MS = 60 * 1000;
let sheetTimer = null;
function openSheet({ title, titleLang = "", body = null, meta = "", qr = "" }) {
  const head = document.getElementById("sheet-title");
  head.textContent = title;
  head.lang = titleLang;
  document.getElementById("sheet-body").replaceChildren(...(body ? [body] : []));
  document.getElementById("sheet-meta").textContent = meta;
  const box = document.getElementById("sheet-qr-box"), img = document.getElementById("sheet-qr");
  box.classList.toggle("hidden", !qr);
  img.onerror = () => box.classList.add("hidden");           // the headline has left the board meanwhile
  if (qr) img.src = "/api/news/qr.svg?u=" + encodeURIComponent(qr); else img.removeAttribute("src");
  document.getElementById("sheet-overlay").classList.remove("hidden");
  clearTimeout(sheetTimer);
  sheetTimer = setTimeout(closeSheet, SHEET_IDLE_MS);
}
function closeSheet() {
  clearTimeout(sheetTimer);
  document.getElementById("sheet-overlay").classList.add("hidden");
}
function openNewsSheet(it, contentLang) {
  const at = Number(it.ts) ? new Intl.DateTimeFormat(locale, {
    timeZone: "Asia/Tokyo", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(new Date(it.ts * 1000)) : "";
  openSheet({ title: it.title, titleLang: contentLang, qr: it.link || "",
              meta: [it.source, at, agoText(it.ts)].filter(Boolean).join(" ・ ") });
}

// Hide any trailing headline that can't fully fit (drop the partially-clipped last line).
function clampListToFit(ul) {
  if (!ul || ul.getBoundingClientRect().height < 4) return;
  const kids = Array.from(ul.children);
  kids.forEach((li) => { li.style.display = ""; });     // show all first
  const bottom = ul.getBoundingClientRect().bottom;     // ul height is fixed (flex:1), stable
  let clipped = false;
  kids.forEach((li) => {
    if (clipped) { li.style.display = "none"; return; }
    if (li.getBoundingClientRect().bottom > bottom + 0.5) { li.style.display = "none"; clipped = true; }
  });
}

// The news row is a 1fr grid track, so its height shifts as the weather panel
// (auto height) renders/updates. Re-clamp whenever a list's box actually changes.
let newsObserver;
function observeNewsLists() {
  if (newsObserver || !window.ResizeObserver) return;
  newsObserver = new ResizeObserver((entries) => {
    for (const e of entries) clampListToFit(e.target);
  });
  ["news-ai", "news-japan"].forEach((id) => {
    const ul = document.getElementById(id);
    if (ul) newsObserver.observe(ul);
  });
}
