"use strict";

// 天気: the chips beside the city name (警報 / rain soon), the today card, the weekly
// strip and the met.no hourly strip.

// ---- weather ---------------------------------------------------------------
// Rebuilding the card and the weekly strip blanks and re-lays them out for a frame;
// doing that every 10 minutes for a forecast that has not changed is a visible blink,
// and the reflow of this auto-height row re-fits both news columns for nothing.
// Compare the payload (minus the backend's `updated` stamp, which changes on every
// fetch) and skip the DOM work when it is the same.
let lastWeatherKey = "", lastHourlyKey = "";
function weatherKey(data) { return JSON.stringify({ ...data, updated: undefined }); }

async function loadWeather() {
  const want = cityId;   // discard the response if the user switched city mid-flight
  try {
    const data = await (await fetch("/api/weather?city=" + encodeURIComponent(cityId || ""))).json();
    if (want !== cityId) return;
    if (!(data && data.today)) return;
    const key = weatherKey(data);
    lastWeather = data;
    if (key === lastWeatherKey) return;   // same forecast → leave the DOM alone
    renderWeather(data);
    if (lastHourly) renderHourly(lastHourly);   // its 今 shows the same observation
    lastWeatherKey = key;
  } catch (_) { /* keep last */ }
}

// Temperatures from the hourly strip that still belong to TODAY (JST). The strip
// carries only an hour-of-day and runs past midnight, so the wrap is where the
// hour stops increasing.
function hourlyTempsUntilMidnight() {
  const out = [];
  let prev = -1;
  for (const h of Array.isArray(lastHourly) ? lastHourly : []) {
    if (h.hour <= prev) break;              // hour went backwards -> past midnight
    prev = h.hour;
    if (h.temp !== null && h.temp !== undefined) out.push(h.temp);
  }
  return out;
}

const isNum = (v) => typeof v === "number" && Number.isFinite(v);
// how much a 降水確率 should stand out: anything but 0 is coloured, more so the likelier it is
const popClass = (pop) => (pop >= 50 ? "pop-hi" : pop >= 30 ? "pop-mid" : pop > 0 ? "pop-lo" : "pop-0");
const WIND_WORTH_SAYING = 5;   // m/s; below this it is just weather

// The header, the banner and the warnings sheet all read this label, so it follows the
// city itself — not the arrival of that city's forecast, which may take a while.
function showCity(fallback) {
  const el = document.getElementById("city");
  const name = (cities.find((c) => c.id === cityId) || {}).name || fallback;
  if (!name || el.textContent === name) return;
  el.textContent = name;
  fitChips();                                    // they share the left half with it
  renderAlertBanner(lastBannerItems);
}

// Another city was picked: everything on screen is the old one's — wrong here, not
// merely old. The two strips only turn invisible, so the row keeps its height.
function switchCity() {
  lastWeather = lastHourly = null;
  lastWeatherKey = lastHourlyKey = "";
  lastWarnings = []; lastRain = []; warningsUnknown = 0; warningsLoaded = false;
  document.getElementById("today").innerHTML = `<div class="loading" data-i18n="noData">${escapeHtml(t("noData"))}</div>`;
  ["weekly", "hourly"].forEach((id) => document.getElementById(id).classList.add("other-city"));
  showCity();
  renderChips();
  renderAlertBanner(lastBannerItems);
  loadWeather();
  loadHourly();
  loadWarnings();
  loadRain();
  startColdStartRetry(cityPanels, 5 * 1000, "city");
}
const cityPanels = [
  { has: () => !!lastWeather, load: loadWeather },
  { has: () => !!lastHourly, load: loadHourly },
  { has: () => warningsLoaded, load: loadWarnings },
];

function renderWeather(data) {
  showCity(data.city);
  const temp = (v) => (v === null || v === undefined ? "--" : v + "°");   // today card keeps the °
  const tempN = (v) => (v === null || v === undefined ? "--" : String(v)); // weekly: no ° (renders inconsistently across systems)

  const today = data.today || {};
  // Last resort only: JMA drops today's high/low from its forecast around 17:00 JST,
  // and the backend's memo of them is empty if it booted after that. Fall back to
  // the hourly strip — but ONLY its remaining-today points. The strip rolls a full
  // 24h forward, so using all of it would put tomorrow's afternoon peak on today's
  // card (observed: 35° at 19:00 on a day whose real high was 34°).
  let tMax = today.tempMax, tMin = today.tempMin;
  if (tMax == null || tMin == null) {
    const hs = hourlyTempsUntilMidnight();
    if (hs.length) {
      if (tMax == null) tMax = Math.max(...hs);
      if (tMin == null) tMin = Math.min(...hs);
    }
  }
  // What the AMeDAS station reads right now; without one the high/low take its place.
  const now = today.now && isNum(today.now.temp) ? today.now : null;
  const air = [];
  if (now && isNum(now.humidity)) air.push(`${t("humidity")} ${Math.round(now.humidity)}%`);
  if (now && isNum(now.wind) && now.wind >= WIND_WORTH_SAYING) air.push(`${t("wind")} ${Math.round(now.wind)}m`);
  const pops = (Array.isArray(today.pops) ? today.pops : []).filter((p) => p && isNum(p.pop));
  document.getElementById("today").innerHTML =
    `<div class="t-date"><span id="today-date">${formatDateOnly()}</span>` +
    `<span id="today-wd" class="t-wd">${formatWeekday()}</span></div>` +
    `<div class="t-main${now ? "" : " no-now"}">` +
      `<div class="t-icon">${wxIcon(today.icon)}</div>` +
      (now ? `<div class="t-now">${now.temp.toFixed(1).replace(/\.\d$/, `<span class="dec">$&</span>`)}<span class="deg">°</span></div>` : "") +
      `<div class="t-side">` +
        `<div class="t-temps"><span class="hi">${temp(tMax)}</span><span class="t-sep"> / </span><span class="lo">${temp(tMin)}</span></div>` +
        air.map((s) => `<div class="t-air">${escapeHtml(s)}</div>`).join("") +
      `</div>` +
    `</div>` +
    `<div class="t-text" lang="ja">${String(today.text || "").split(" ").map((s) => `<span>${escapeHtml(s)}</span>`).join(" ")}</div>` +
    (pops.length
      ? `<div class="t-pops">${uiIcon("umbrella")}` + pops.map((p) =>
          `<div class="t-pop ${popClass(p.pop)}"><span class="p-h">${Number(p.from)}–${Number(p.to)}</span>` +
          `<span class="p-v">${p.pop}%</span></div>`).join("") + `</div>`
      : isNum(today.pop) ? `<div class="t-pops">${uiIcon("umbrella")}<div class="t-pop ${popClass(today.pop)}">` +
          `<span class="p-v">${today.pop}%</span></div></div>` : "");

  const weekly = document.getElementById("weekly");
  weekly.innerHTML = "";
  weekly.classList.remove("other-city");
  const holidays = new Set((Array.isArray(lastHoliday) ? lastHoliday : []).map((h) => h.date));
  (data.weekly || []).slice(0, 7).forEach((d) => {
    const info = weekdayInfo(d.date, d.weekday, d.md);
    const off = info.dow === 0 || holidays.has(d.date);        // a holiday is red like a Sunday, Saturday or not
    const el = document.createElement("div");
    el.className = "day" + (off ? " is-sun" : info.dow === 6 ? " is-sat" : "");
    el.innerHTML =
      `<div class="d-wd">${info.wd}</div>` +
      `<div class="d-md">${info.md}</div>` +
      `<div class="d-icon">${wxIcon(d.icon)}</div>` +
      `<div class="d-temps"><span class="hi">${tempN(d.tempMax)}</span>` +
      `<span class="d-sep"> / </span><span class="lo">${tempN(d.tempMin)}</span></div>` +
      (isNum(d.pop) ? `<div class="d-pop ${popClass(d.pop)}">${d.pop}%</div>` : "");
    weekly.appendChild(el);
  });
}

// ---- hourly strip (met.no) --------------------------------------------------
async function loadHourly() {
  const want = cityId;
  try {
    const list = await (await fetch("/api/weather/hourly?city=" + encodeURIComponent(cityId || ""))).json();
    if (want !== cityId) return;
    if (Array.isArray(list) && list.length) {   // empty = backend cold start during outage; keep last-good
      lastHourly = list;
      const key = JSON.stringify(list);
      if (key === lastHourlyKey) return;        // unchanged strip → no DOM churn
      lastHourlyKey = key;
      renderHourly(list);
      // if the today card is missing its high/low, re-render now that hourly is in
      const td = lastWeather && lastWeather.today;
      if (td && (td.tempMax === null || td.tempMax === undefined || td.tempMin === null || td.tempMin === undefined)) {
        renderWeather(lastWeather);
      }
    }
  } catch (_) { /* keep last */ }
}

// A smooth line through evenly spaced points that never overshoots them (monotone
// cubic): a dip the forecast does not have must not appear between two hours.
function smoothPath(pts) {
  const n = pts.length, slope = [], tan = [];
  for (let i = 0; i < n - 1; i++) slope.push((pts[i + 1][1] - pts[i][1]) / (pts[i + 1][0] - pts[i][0]));
  for (let i = 0; i < n; i++) {
    const a = slope[i - 1], b = slope[i];
    tan.push(a === undefined ? b || 0 : b === undefined ? a : a * b <= 0 ? 0 : 2 * a * b / (a + b));
  }
  let d = `M${pts[0][0]} ${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < n - 1; i++) {
    const [x0, y0] = pts[i], [x1, y1] = pts[i + 1], k = (x1 - x0) / 3;
    d += `C${(x0 + k).toFixed(1)} ${(y0 + tan[i] * k).toFixed(1)} ${(x1 - k).toFixed(1)} ${(y1 - tan[i + 1] * k).toFixed(1)} ${x1} ${y1.toFixed(1)}`;
  }
  return d;
}

const CURVE_LOW = 0.1, CURVE_SPAN = 0.42;   // the line keeps to this part of its band; the numbers sit above it
const RAIN_FULL_MM = 10;                    // a point's rain that fills the bar (square-root scale)

// Rows of one grid: hour, icon, the temperature line with its numbers, and rain bars
// (that row only exists when something falls). Everything is placed once and static.
function renderHourly(list) {
  const el = document.getElementById("hourly");
  el.textContent = "";
  el.classList.remove("other-city");
  const hours = (Array.isArray(list) ? list : []).filter((h) => h);
  if (!hours.length) return;
  const obs = lastWeather && lastWeather.today && lastWeather.today.now;
  const temps = hours.map((h, i) => (i === 0 && obs && isNum(obs.temp) ? Math.round(obs.temp) : isNum(h.temp) ? h.temp : null));
  const known = temps.filter((v) => v !== null);
  const lo = Math.min(...known), hi = Math.max(...known), range = Math.max(hi - lo, 4);   // 1° of change is not a mountain
  const level = (v) => CURVE_LOW + CURVE_SPAN * ((v - lo) / range);
  const wet = hours.some((h) => Number(h.precip) > 0);
  el.style.gridTemplateColumns = `repeat(${hours.length}, minmax(0, 1fr))`;
  el.classList.toggle("is-dry", !wet);

  const put = (cls, col, row, html = "") => {
    const c = document.createElement("div");
    c.className = cls;
    c.style.gridColumn = col;
    c.style.gridRow = row;
    c.innerHTML = html;
    el.appendChild(c);
    return c;
  };
  hours.forEach((h, i) => {
    put("h-bg" + (i === 0 ? " now" : "") + (h.night ? " night" : ""), i + 1, "1 / -1");
  });
  if (known.length > 1) {
    const pts = temps.map((v, i) => (v === null ? null : [i * 100 + 50, 100 - level(v) * 100])).filter(Boolean);
    const line = smoothPath(pts), W = hours.length * 100;
    put("h-line", "1 / -1", 3,
      `<svg viewBox="0 0 ${W} 100" preserveAspectRatio="none" aria-hidden="true">` +
      `<path class="h-area" d="${line}L${pts[pts.length - 1][0]} 100L${pts[0][0]} 100Z"/><path class="h-curve" d="${line}"/></svg>`);
  }
  hours.forEach((h, i) => {
    put("hour-time" + (i === 0 ? " now" : ""), i + 1, 1, i === 0 ? t("now") : Number(h.hour) + t("hourUnit"));
    put("hour-icon", i + 1, 2, wxIcon(h.icon));
    const v = temps[i];
    const cell = put("hour-band", i + 1, 3,
      `<span class="hour-temp${v === hi && hi > lo ? " hi" : v === lo && hi > lo ? " lo" : ""}">${v === null ? "--" : v}</span>`);
    if (v !== null) cell.firstChild.style.bottom = `${(level(v) * 100).toFixed(1)}%`;   // no ° (see weekly)
    if (wet) {
      const mm = Number(h.precip);
      const rain = put("hour-precip", i + 1, 4, mm > 0 ? `<span>${mm}<i>mm</i></span><b></b>` : "");
      // of what the number above the bar leaves
      if (mm > 0) rain.lastChild.style.height = `calc((100% - 1.4em) * ${Math.min(1, Math.sqrt(mm / RAIN_FULL_MM)).toFixed(2)})`;
    }
  });
}

// ---- 気象警報・注意報, and rain within the hour ----------------------------------
// The chips beside the city name: what a glance at the wall should warn about before
// leaving the house. A Level 4–5 warning additionally takes the banner (news.js).
let warningsUnknown = 0;      // answers in a row that said "no idea"
let warningsLoaded = false;   // …and whether there has been a real one yet
let lastRain = [];            // [{ts, mm}] over the city: observed, then +10 … +60 min
let updateReady = false;      // set by checkBuild (app.js) when it may not reload by itself

async function loadWarnings() {
  const want = cityId;
  const d = await getJson("/api/weather/warnings?city=" + encodeURIComponent(cityId || ""), null);
  if (want !== cityId || !d) return;            // no answer: the feed badge already says so
  if (d.known) {
    warningsUnknown = 0;
    warningsLoaded = true;
    lastWarnings = (Array.isArray(d.items) ? d.items : []).filter((w) => w && w.name);
  } else if (++warningsUnknown >= 2) {          // once is a cold start; then old warnings are not to be trusted
    lastWarnings = [];
  }
  renderChips();
  renderAlertBanner(lastBannerItems);
}

async function loadRain() {
  const want = cityId;
  const list = await getJson("/api/weather/rain?city=" + encodeURIComponent(cityId || ""), null);
  if (want !== cityId || !Array.isArray(list)) return;
  lastRain = list.filter((p) => p && isNum(p.ts) && isNum(p.mm));
  renderChips();
}

const warningName = (w) => (w.leveled ? `レベル${w.level}` : "") + w.name;

// {key, n} for the chip, or null. JMA's lightest class (<1 mm/h) often never reaches
// the ground, so on its own it only counts when it lasts two steps.
function rainOutlook(points, nowSec) {
  const ahead = points.filter((p) => p.ts > nowSec);
  if (!ahead.length || nowSec - points[0].ts > 40 * 60) return null;
  const past = points.filter((p) => p.ts <= nowSec);
  const cur = past.length ? past[past.length - 1] : points[0];
  const min = (p) => Math.max(5, Math.round((p.ts - nowSec) / 300) * 5);
  if (cur.mm > 0) {
    const stop = ahead.findIndex((p, i) => p.mm === 0 && (!ahead[i + 1] || ahead[i + 1].mm === 0));
    return stop < 0 ? { key: "rainOn" } : { key: "rainStops", n: min(ahead[stop]) };
  }
  const start = ahead.findIndex((p, i) => p.mm >= 1 || (p.mm > 0 && ahead[i + 1] && ahead[i + 1].mm > 0));
  if (start < 0) return null;
  const n = min(ahead[start]);
  return n <= 5 ? { key: "rainSoon" } : { key: "rainIn", n };
}

let chips = [];                 // what renderChips last painted, most important first
function renderChips() {
  const el = document.getElementById("chips");
  if (!el) return;
  chips = [];
  const rain = rainOutlook(lastRain, Date.now() / 1000);
  const rainChip = rain && { cls: "c-rain", icon: "umbrella", text: t(rain.key).replace("{n}", rain.n), tap: openRadar };
  const severe = lastWarnings.filter((w) => w.level >= 3), advisory = lastWarnings.filter((w) => w.level < 3);
  const warn = (w) => ({ cls: "c-warn lv" + Math.min(5, Math.max(2, Number(w.level) || 2)), text: warningName(w), ja: true, tap: openWarnings });
  chips.push(...severe.map(warn));
  if (updateReady) chips.push({ cls: "c-update", text: t("newVersion"), tap: reloadPage });
  if (rainChip) chips.push(rainChip);
  chips.push(...advisory.map(warn));
  if (warningsUnknown >= 2) chips.push({ cls: "c-unknown", text: t("warnUnknown") });
  const key = JSON.stringify(chips.map((c) => [c.cls, c.text]));
  if (el.dataset.key === key) return;            // same chips → leave the DOM alone (this runs every minute)
  el.dataset.key = key;
  el.textContent = "";
  chips.forEach((c) => {
    const b = chipEl(c, c.tap ? "button" : "span");
    if (c.tap) b.onclick = c.tap;
    el.appendChild(b);
  });
  fitChips();
}

function chipEl(c, tag) {
  const b = document.createElement(tag);
  b.className = "chip " + c.cls;
  if (c.ja) b.lang = "ja";
  b.innerHTML = (c.icon ? uiIcon(c.icon) : "") + `<span>${escapeHtml(c.text)}</span>`;
  return b;
}

// The clock stays dead centre, so the chips get what is left of their half: drop from
// the end (least severe) and say how many are missing.
function fitChips() {
  const el = document.getElementById("chips");
  if (!el) return;
  const old = el.querySelector(".c-more");
  if (old) old.remove();
  const all = Array.from(el.children);
  all.forEach((c) => c.classList.remove("hidden", "squeeze"));
  const tooWide = () => el.scrollWidth > el.clientWidth;
  if (!tooWide()) return;
  if (all.length > 1) {
    const more = document.createElement("button");
    more.className = "chip c-more";
    more.onclick = openWarnings;
    el.appendChild(more);
    for (let n = 1; n < all.length && tooWide(); n++) {
      all[all.length - n].classList.add("hidden");
      more.textContent = "+" + n;
    }
  }
  if (tooWide()) all[0].classList.add("squeeze");      // the one that stays: shortened, but never 「+N」 cut off
}
window.addEventListener("resize", fitChips);

// Every chip, not just the warnings: 「+N」 leads here too, and what it hides may be the rain.
function openWarnings() {
  const body = document.createElement("div");
  body.className = "sheet-chips";
  chips.forEach((c) => {
    const reload = c.tap === reloadPage;         // the one chip with a use in here; the rest is to be read
    const b = chipEl(c, reload ? "button" : "span");
    if (reload) b.onclick = reloadPage;
    body.appendChild(b);
  });
  const city = document.getElementById("city").textContent;
  openSheet({ title: lastWarnings.length ? `${city} ${t("warningsTitle")}` : city, body, meta: "気象庁" });
}
