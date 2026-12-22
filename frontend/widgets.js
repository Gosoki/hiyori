"use strict";

// Bottom-bar widgets: 為替 exchange rate, 祝日 holiday countdown, 新番 anime.

// ---- exchange rate ---------------------------------------------------------
let lastFx = null;
async function loadFx() {
  try {
    const fx = await (await fetch("/api/fx")).json();
    if (fx && fx.rate) { lastFx = fx; renderFx(fx); }
  } catch (_) { /* keep last */ }
}
function fxFmt(v) { return v.toFixed(3).replace(/\.?0+$/, ""); }   // 3 decimals, trim trailing zeros
// If the converted amount's integer part is < 1, scale BOTH sides ×10 until it's ≥ 1.
function fxPair(fromLabel, toLabel, rate) {
  let n = 1, val = rate;
  while (val < 1 && n < 1e6) { n *= 10; val = rate * n; }
  return `${n}${fromLabel} = <span class="fx-n">${fxFmt(val)}</span>${toLabel}`;
}
function renderFx(fx) {
  const body = document.getElementById("fx-body");
  if (!body) return;
  if (!fx || !fx.rate) { body.innerHTML = '<span class="slot-dim">—</span>'; return; }
  body.innerHTML =                            // one direction per line
    `<div class="fx-line">${fxPair(fx.baseLabel, fx.quoteLabel, fx.rate)}</div>` +
    `<div class="fx-line">${fxPair(fx.quoteLabel, fx.baseLabel, 1 / fx.rate)}</div>`;
}

// ---- next Japanese holiday countdown (3rd line under the fx rates) ----------
let lastHoliday = null;
async function loadHoliday() {
  try {
    const list = await (await fetch("/api/holiday")).json();
    if (!Array.isArray(list) || !list.length) return;          // keep last-good on empty
    const changed = JSON.stringify(list) !== JSON.stringify(lastHoliday);
    lastHoliday = list;
    renderHoliday(list);
    if (changed && lastWeather) renderWeather(lastWeather);    // the weekly strip marks holidays
  } catch (_) { /* keep last */ }
}

function renderHoliday(list) {
  // English: hide just the 祝日/Holiday title label; the countdown line still shows.
  const titleEl = document.querySelector("#holiday-cell .slot-title");
  if (titleEl) titleEl.style.display = lang === "en" ? "none" : "";
  const el = document.getElementById("holiday-line");
  if (!el) return;
  const today = jstDateISO();
  const next = (list || []).find((h) => h.date >= today);   // day count is computed here, always current
  if (!next) { el.textContent = ""; return; }
  const days = Math.round((Date.parse(next.date) - Date.parse(today)) / 86400000);
  const nm = `<span class="hl-name" lang="ja">${escapeHtml(next.name)}</span>`;   // bold red, spaces around
  const n = `<span class="hl-n">${days}</span>`;
  // Name always last: on a narrow tablet the line's ellipsis eats the tail of a
  // long name (勤労感謝の日 → 勤労感…), never the day count.
  if (lang === "ja") el.innerHTML = days === 0 ? `本日は ${nm}` : `あと ${n} 日 ${nm}`;
  else if (lang === "en") el.innerHTML = days === 0 ? `Today: ${nm}` : `${n} days to ${nm}`;
  else el.innerHTML = days === 0 ? `本日は ${nm}` : `${n} 天后 ${nm}`;
}

// ---- anime schedule (今夜の放送) -------------------------------------------
let lastAnime = null;
let lastAnimeDay = null;   // JST date of the last successful fetch, to detect a midnight rollover
async function loadAnime() {
  try {
    const list = await (await fetch("/api/anime")).json();
    // non-empty only: an empty list just means the backend hasn't recovered from a
    // Jikan outage yet — don't wipe a list we're already showing
    if (Array.isArray(list) && list.length) {
      const changed = JSON.stringify(list) !== JSON.stringify(lastAnime);
      lastAnime = list;
      // After a JST day-roll, the backend may still serve yesterday's list for a
      // few minutes. Only accept the fetch as "today's" when the content actually
      // changed — otherwise keep lastAnimeDay stale so the 10-min tick retries.
      if (changed || !lastAnimeDay || lastAnimeDay === jstDateISO()) lastAnimeDay = jstDateISO();
      renderAnime(list);
    }
  } catch (_) { /* keep last */ }
}

const ANIME_ON_AIR_MIN = 30;   // a show stays listed this long after it starts

function renderAnime(list) {
  const body = document.getElementById("anime-body");
  if (!body) return;
  let items = Array.isArray(list) ? list : [];
  // Only what is still to come (or on air: an episode runs ~30 min). The list runs
  // 00:00–29:59, and its 00:00–05:59 shows already aired last night as 24:00+ —
  // left in, they filled all 9 cells until noon and tonight's never showed.
  const now = jstMinutes() - ANIME_ON_AIR_MIN;
  const minutes = (a) => { const [h, m] = String(a.time).split(":").map(Number); return h * 60 + m; };
  const any = items.length > 0;
  items = items.filter((a) => !(minutes(a) < now));          // unparsable time: keep it
  // "all aired" and "no schedule yet" are not the same thing
  if (!items.length) { paintAnime(body, `<span class="slot-dim">${t(any ? "animeDone" : "comingSoon")}</span>`); return; }
  const shown = items.slice(0, 9);              // fixed 3-column grid, chronological (backend already sorted)
  const rows = Math.ceil(shown.length / 3);     // ≤3 rows; fewer rows → more lines/cell
  body.style.setProperty("--a-lines", rows <= 1 ? 3 : rows === 2 ? 2 : 1);
  const onAir = (a) => minutes(a) <= now + ANIME_ON_AIR_MIN;
  paintAnime(body, shown
    .map((a) => `<div class="a-cell${onAir(a) ? " on-air" : ""}"><span class="a-t">${escapeHtml(a.time)}</span> ${escapeHtml(a.title)}</div>`)
    .join(""));
}

let animeHtml = null;      // renderAnime runs every minute; most minutes change nothing
function paintAnime(body, html) {
  if (html === animeHtml) return;
  animeHtml = html;
  body.innerHTML = html;
}
