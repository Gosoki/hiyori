"use strict";

// Shell: settings panel, fullscreen, event wiring, and boot. Loaded LAST — this is
// the only module with top-level code that runs, so every function it calls is
// already defined by the time init() executes.

document.querySelectorAll("[data-icon]").forEach((el) => { el.innerHTML = uiIcon(el.dataset.icon); });

// ---- settings panel --------------------------------------------------------
function buildLangOptions() {
  const wrap = document.getElementById("lang-options");
  wrap.innerHTML = "";
  Object.keys(window.I18N).forEach((code) => {
    const b = document.createElement("button");
    b.textContent = window.I18N[code]._label;
    if (code === lang) b.classList.add("active");
    b.onclick = () => {
      lang = code;
      localStorage.setItem("lang", code);
      applyI18n();
      buildLangOptions();
    };
    wrap.appendChild(b);
  });
}

function buildCityOptions() {
  const wrap = document.getElementById("city-options");
  wrap.innerHTML = "";
  cities.forEach((c) => {
    const b = document.createElement("button");
    b.textContent = c.name;
    if (c.id === cityId) b.classList.add("active");
    b.onclick = () => {
      if (c.id === cityId) return;
      cityId = c.id;
      localStorage.setItem("city", c.id);
      buildCityOptions();
      switchCity();
    };
    wrap.appendChild(b);
  });
}

function buildAiOptions() {
  const wrap = document.getElementById("aisrc-options");
  wrap.innerHTML = "";
  aiSources.forEach((s) => {
    const b = document.createElement("button");
    b.textContent = s.name;
    if (s.id === aiSrc) b.classList.add("active");
    b.onclick = () => {
      if (s.id === aiSrc) return;
      aiSrc = s.id;
      localStorage.setItem("aiSrc", s.id);
      buildAiOptions();
      resetAiColumn(s.lang);   // placeholder in the new language, not the old source's headlines
      loadNews();       // switch immediately
    };
    wrap.appendChild(b);
  });
}

// Full-screen 震度 threshold (per device): quakes below this stay in the 🗾 list only.
// Three sensible presets — but EARTHQUAKE_MIN_SCALE can be set to any JMA code, and
// a value that isn't offered here would leave the panel with NOTHING highlighted
// while still being in force. Whatever is actually in effect always gets a button.
const THRESHOLDS = [{ scale: 30, label: "3+" }, { scale: 40, label: "4+" }, { scale: 45, label: "5弱+" }];
function thresholdOptions() {
  const opts = THRESHOLDS.slice();
  if (minScale && !opts.some((t) => t.scale === minScale)) {
    opts.push({ scale: minScale, label: (SCALE_LABEL[minScale] || minScale) + "+" });
    opts.sort((a, b) => a.scale - b.scale);
  }
  return opts;
}

function buildThresholdOptions() {
  const wrap = document.getElementById("threshold-options");
  if (!wrap) return;
  wrap.innerHTML = "";
  thresholdOptions().forEach((th) => {
    const b = document.createElement("button");
    b.textContent = th.label;
    if (th.scale === minScale) b.classList.add("active");
    b.onclick = () => {
      minScale = th.scale;
      localStorage.setItem("minScale", th.scale);
      buildThresholdOptions();
    };
    wrap.appendChild(b);
  });
}

// ---- night dimming (per device) --------------------------------------------
// A wall screen in a bedroom or hallway is a lamp at night. Between 23:00 and
// 06:00 JST dim the dashboard panels; the earthquake takeover and the alert banner
// are exempt (see style.css) — an alert is always full brightness.
const NIGHT_FROM = 23, NIGHT_TO = 6;
let nightDim = localStorage.getItem("nightDim") === "1";
function applyNightDim() {
  const h = jstHour();
  document.body.classList.toggle("night", nightDim && (h >= NIGHT_FROM || h < NIGHT_TO));
}
function buildNightOption() {
  const btn = document.getElementById("night-btn");
  if (!btn) return;
  btn.textContent = `${t("nightDim")}：${t(nightDim ? "on" : "off")}`;
  btn.classList.toggle("active", nightDim);
}
document.getElementById("night-btn").onclick = () => {
  nightDim = !nightDim;
  localStorage.setItem("nightDim", nightDim ? "1" : "0");
  buildNightOption();
  applyNightDim();
  armSettingsIdle();
};

// ---- custom link (per device) ----------------------------------------------
// One page of the household's own (e.g. a home-control panel) behind a top-bar
// button, framed full screen. Icon = that site's /favicon.ico, a link sign if it has none.
// The overlay sits below the quake overlay and closes itself like the radar —
// clicks inside a cross-origin frame never reach us, so it is time since opening.
const LINK_IDLE_MS = 5 * 60 * 1000;
let linkIdleTimer = null;
function validLink(s) {
  try {
    const u = new URL(String(s).trim());
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : "";
  } catch (_) { return ""; }
}
// this device's own link wins; empty → the backend default (/api/config customLink)
let localLink = validLink(localStorage.getItem("customLink") || "");
let defaultLink = "";
let customLink = localLink;
function applyCustomLink() {
  customLink = localLink || defaultLink;
  linkInput.placeholder = defaultLink || "http://…";
  const btn = document.getElementById("link-btn");
  const ico = document.getElementById("link-ico");
  btn.classList.toggle("hidden", !customLink);
  if (!customLink) return;
  btn.title = new URL(customLink).host;
  const src = new URL("/favicon.ico", customLink).href;
  if (ico.getAttribute("src") === src) return;      // keep the fallback if it already failed
  document.getElementById("link-fallback").classList.add("hidden");
  ico.classList.remove("hidden");
  ico.src = src;
}
document.getElementById("link-ico").onerror = () => {
  document.getElementById("link-ico").classList.add("hidden");
  document.getElementById("link-fallback").classList.remove("hidden");
};
function openLink() {
  if (!customLink) return;
  document.getElementById("link-frame").src = customLink;
  document.getElementById("link-overlay").classList.remove("hidden");
  clearTimeout(linkIdleTimer);
  linkIdleTimer = setTimeout(closeLink, LINK_IDLE_MS);
}
function closeLink() {
  clearTimeout(linkIdleTimer);
  document.getElementById("link-overlay").classList.add("hidden");
  document.getElementById("link-frame").src = "about:blank";   // unload it: no background polling
}
const linkInput = document.getElementById("link-input");
linkInput.value = localLink;
linkInput.addEventListener("input", () => { linkInput.classList.remove("invalid"); armSettingsIdle(); });
linkInput.addEventListener("change", () => {
  const raw = linkInput.value.trim(), url = validLink(raw);
  if (raw && !url) { linkInput.classList.add("invalid"); return; }   // not saved
  localLink = url;
  if (url) localStorage.setItem("customLink", url); else localStorage.removeItem("customLink");
  linkInput.value = url;
  applyCustomLink();
});
applyCustomLink();

// ---- settings --------------------------------------------------------------
// A stray tap on the wall opens this; nobody closes it. So: it closes itself after
// a minute untouched, a tap on the dark backdrop closes it, and (style.css) it
// sits BELOW the earthquake overlay — a forgotten settings panel must never dim
// an EEW.
const SETTINGS_IDLE_MS = 60 * 1000;
let settingsIdleTimer = null;
function armSettingsIdle() {
  clearTimeout(settingsIdleTimer);
  settingsIdleTimer = setTimeout(closeSettings, SETTINGS_IDLE_MS);
}
function openSettings() {
  document.getElementById("settings-overlay").classList.remove("hidden");
  armSettingsIdle();
}
function closeSettings() {
  clearTimeout(settingsIdleTimer);
  document.getElementById("settings-overlay").classList.add("hidden");
}
document.getElementById("settings-overlay").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeSettings();   // tapped the backdrop, not the card
  else armSettingsIdle();                              // any interaction keeps it open a while longer
});

// ---- upgrades --------------------------------------------------------------
// A wall page stays open for months, so after a deploy it would keep running the old
// frontend against the new backend. /api/health carries the build of the frontend on
// disk: once it differs from the one this page booted with, reload — but never under
// an open overlay (an earthquake first of all), and not out of an API fullscreen,
// which a page cannot re-enter without a tap: there a chip asks for that tap.
let bootBuild = "";
function reloadPage() { location.reload(); }
function checkBuild(build) {
  if (!bootBuild) bootBuild = build || "";       // /api/config failed at boot: the first answer is the baseline
  if (!build || build === bootBuild) return;
  const busy = ["quake", "radar", "link", "settings", "sheet"]
    .some((n) => !document.getElementById(n + "-overlay").classList.contains("hidden"));
  if (busy) return;                              // asked again with the next health poll
  if (!isFullscreen()) { reloadPage(); return; }
  updateReady = true;
  renderChips();
}

// ---- fullscreen ------------------------------------------------------------
function isFullscreen() {
  return !!(document.fullscreenElement || document.webkitFullscreenElement);
}
function updateFullscreenBtn() {
  const btn = document.getElementById("fullscreen-btn");
  if (btn) btn.textContent = t(isFullscreen() ? "exitFullscreen" : "fullscreen");
}
function toggleFullscreen() {
  try {
    if (isFullscreen()) {
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      if (exit) { const p = exit.call(document); if (p && p.catch) p.catch(() => {}); }
    } else {
      const el = document.documentElement;
      const req = el.requestFullscreen || el.webkitRequestFullscreen;
      if (req) { const p = req.call(el); if (p && p.catch) p.catch(() => {}); }
    }
  } catch (_) { /* Fullscreen API unavailable (locked-down webview) */ }
}
document.getElementById("fullscreen-btn").onclick = toggleFullscreen;
document.getElementById("time").onclick = toggleFullscreen;   // tap the clock to toggle fullscreen
document.addEventListener("fullscreenchange", updateFullscreenBtn);
document.addEventListener("webkitfullscreenchange", updateFullscreenBtn);
document.getElementById("city").onclick = openSettings;
document.getElementById("city").onkeydown = (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openSettings(); }
};
document.getElementById("settings-close").onclick = closeSettings;
document.getElementById("quake-toggle").onclick = toggleQuakeLayout;
document.getElementById("quake-close").onclick = closeQuake;
document.getElementById("today").onclick = openRadar;   // only the today card: the rest of the panel is too easy to brush
document.getElementById("radar-close").onclick = closeRadar;
document.getElementById("link-btn").onclick = openLink;
document.getElementById("link-close").onclick = closeLink;
document.getElementById("sheet-overlay").onclick = closeSheet;

// ---- init ------------------------------------------------------------------
async function init() {
  // The clock needs nothing from the backend: paint it before the first request,
  // so a slow or dead server never leaves a wall clock reading --:--.
  startClock();
  minuteHooks.push(applyNightDim, renderChips);      // "in 20 min" counts down between polls
  minuteHooks.push(() => updateNewsAges());
  minuteHooks.push(() => { if (lastAnime) renderAnime(lastAnime); });          // drop what has aired, mark what is on
  minuteHooks.push((now) => { if (now.getMinutes() === 0) loadHourly(); });    // 今 moves on with the hour
  dayHooks.push(() => { if (lastHoliday) renderHoliday(lastHoliday); });   // "N days" is wrong from 00:00 until its own hourly poll
  // Midnight moves the date on the today card; ask until the forecast under it has followed.
  dayHooks.push(() => startColdStartRetry([{
    has: () => !!(lastWeather && (lastWeather.weekly || [])[0] && lastWeather.weekly[0].date > jstDateISO()),
    load: loadWeather,
  }], 2 * 1000, "weather-day"));
  dayHooks.push(() => {
    // A new broadcast day: yesterday's line-up must not linger as "today's". The
    // backend refuses to serve it past midnight; drop ours too and re-ask on a
    // short schedule until Jikan has answered for the new day.
    lastAnime = null; lastAnimeDay = null;
    renderAnime([]);
    startColdStartRetry([{ has: () => !!(lastAnime && lastAnime.length), load: loadAnime }],
                        5 * 1000, "anime-day");   // named: tonight's chain replaces last night's
  });
  // Back from sleep or a hidden tab: whatever is on screen is from before.
  wakeHooks.push(watchWS, pollQuake, pollHealth, loadRecentQuakes, applyNightDim);
  wakeHooks.push(loadWeather, loadHourly, loadWarnings, loadRain, () => loadNews(), loadFx, loadHoliday, loadAnime);
  const [cfg, cityList, aiList] = await Promise.all([
    getJson("/api/config", {}),
    getJson("/api/cities", []),
    getJson("/api/ai-sources", []),
  ]);
  if (!lang) lang = cfg.language || "ja";
  if (!window.I18N[lang]) lang = "ja";
  if (!cityId) cityId = cfg.city || "tokyo";
  if (!aiSrc) aiSrc = cfg.aiSource || "cn";
  if (!minScale) minScale = cfg.minScale || 30;
  if (cfg.recentCount > 0) recentCount = cfg.recentCount;
  bootBuild = cfg.build || "";
  defaultLink = validLink(cfg.customLink || "");
  applyCustomLink();
  cities = Array.isArray(cityList) ? cityList : [];
  aiSources = Array.isArray(aiList) ? aiList : [];

  applyI18n();
  showCity();
  buildLangOptions();
  buildCityOptions();
  buildAiOptions();
  buildThresholdOptions();
  buildNightOption();
  applyNightDim();
  loadWeather();
  loadHourly();
  loadWarnings();
  loadRain();
  loadNews();
  loadFx();
  loadAnime();
  loadHoliday();
  if (window.QuakeMap) window.QuakeMap.init("quake-map");   // preload map in background
  loadRecentQuakes();
  pollQuake();
  pollHealth();
  connectWS();

  setInterval(loadWeather, 10 * 60 * 1000);
  setInterval(loadHourly, 10 * 60 * 1000);   // the backend cuts the strip per request; see also the hour hook above
  setInterval(loadWarnings, 5 * 60 * 1000);  // a change is pushed over the WebSocket; this is the fallback
  setInterval(loadRain, 5 * 60 * 1000);      // the nowcast is 5-minutely
  setInterval(loadNews, 5 * 60 * 1000);
  setInterval(loadFx, 60 * 60 * 1000);       // upstream rates only change ~daily
  setInterval(loadHoliday, 60 * 60 * 1000);   // hourly; re-count days across midnight
  setInterval(loadAnime, 60 * 60 * 1000);   // hourly fetch
  setInterval(() => {
    if (!lastAnime || !lastAnime.length ||                            // still empty (Jikan outage) → retry soon
        (lastAnimeDay && jstDateISO() !== lastAnimeDay)) loadAnime(); // JST day rolled over → refetch
  }, 10 * 60 * 1000);
  observeNewsLists();   // re-fit whenever a news list's height changes (weather render, orientation…)
  setInterval(pollQuake, 60 * 1000);            // WS delivers instantly; this is only the fallback (90s hold still caught)
  setInterval(pollHealth, 2 * 60 * 1000);       // badge + stale marks; the backend's own fallback threshold is 5 min, so nothing here moves faster
  setInterval(() => renderAlertBanner(lastBannerItems), 60 * 1000);   // let a banner age out between news polls
  setInterval(loadRecentQuakes, 15 * 60 * 1000); // WS keeps the list live; 🗾 open + WS-reconnect also refresh it
  setInterval(watchWS, 5 * 1000);               // reconnect a half-open socket (see quake.js)
  startColdStartRetry([                         // until each panel has painted once (see core.js)
    ...cityPanels,
    { has: () => !!(lastNews && (lastNews.japan || []).length), load: loadNews },     // the AI column has its own retry (aiPending)
    { has: () => !!lastFx, load: loadFx },
    { has: () => !!lastHoliday, load: loadHoliday },
    { has: () => !!(lastAnime && lastAnime.length), load: loadAnime },
  ]);
}

init();
