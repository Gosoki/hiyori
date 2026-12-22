"use strict";

// The earthquake takeover screen: live events over the WebSocket, the 🗾 browse
// list, the per-device 震度 threshold, and the feed-health badge.

// ---- earthquake ------------------------------------------------------------
const overlay = document.getElementById("quake-overlay");
let quakeHideTimer = null, quakeTickTimer = null, quakeIdleTimer = null, currentQuakeKey = null;
const MANUAL_IDLE_MS = 60 * 1000;   // auto-return a manually-opened 🗾 overlay to the dashboard if left untouched
const CANCELLED_MS = 10 * 1000;     // how long a retracted alarm says so before the screen closes
let manualMode = false, shownEvent = null;
let recentQuakes = [];   // last N 地震情報 for the 🗾 browse list
let recentCount = 5;     // N, from /api/config (EARTHQUAKE_RECENT_COUNT) — kept in step with the backend
const dismissed = new Map();        // event base → severityRank when it was closed by hand
let quakeSession = 0;               // one takeover: its map frame only ever widens
let quakeWhole = false;             // the map shows the whole country instead of the quake's surroundings

const $q = (id) => document.getElementById(id);
const quakeUp = () => !overlay.classList.contains("hidden");

// Key by the quake itself, not the bulletin — dismissing one bulletin then also
// dismisses the same quake's follow-up reports (第2報, 詳報…). A 地震情報 is keyed by
// its origin time; an EEW by its eventId, because JMA revises an EEW's origin time
// between serials and a キャンセル報 keyed by time would never find the 第1報 it
// retracts. Mirrors quake_key / _event_base in backend/earthquake.py.
const quakeKey = (ev) => (ev && (ev.kind === "eew" ? (ev.id || ev.originTime) : (ev.originTime || ev.id))) || "";
const eventBase = (ev) => ev.kind + ":" + quakeKey(ev);
// Two 地震情報 with one key can still be two quakes: the key is only a minute. Mirrors
// _another_quake in backend/earthquake.py.
function anotherQuake(a, b) {
  const [p, q] = [a, b].map((e) => e.hypocenter || {});
  const measured = (h) => !h.fromEew && typeof h.latitude === "number" && typeof h.longitude === "number" && Math.abs(h.latitude) < 90;
  if (measured(p) && measured(q)) {
    const east = Math.abs(p.longitude - q.longitude) % 360;
    return Math.abs(p.latitude - q.latitude) >= 3 || Math.min(east, 360 - east) >= 4;
  }
  const [m, n] = [a, b].map((e) => (e.regions || []).map((r) => r.name));
  return m.length > 0 && n.length > 0 && !m.some((name) => n.includes(name));
}
// `ev` reports on the quake that `up` shows: the same screen goes on. The backend names
// the EEW a 地震情報 belongs to (eewId).
const sameQuake = (ev, up) => (eventBase(ev) === eventBase(up) && (ev.kind === "eew" || !anotherQuake(ev, up)))
  || (ev.kind === "quake" && up.kind === "eew" && !!ev.eewId && ev.eewId === quakeKey(up));

function scaleClass(s) { return SCALE_CLASS[s] || "i1"; }   // SCALE_CLASS: core.js
function quakeScale(ev) {
  const s = Number(ev && ev.maxScale);
  if (Number.isFinite(s) && s >= 0) return s;
  // unknown intensity: an early EEW fails safe (show it — every second counts);
  // but a 551 with -1 (震源に関する情報 carries no intensity) must NOT bypass the
  // per-device threshold — it stays in the 🗾 list only.
  return ev && ev.kind === "eew" ? 999 : -1;
}

// A tsunami WARNING must not depend on how hard the floor shook here: the classic
// shape is moderate local 震度 with a catastrophic wave (2011: 震度4 in much of
// Tohoku's coast under a 大津波警報). It bypasses the per-device threshold; an
// advisory (注意報) does not. `tsunamiAlarm` is the backend's verdict: every report
// issued while a warning stands repeats it, so without that each small aftershock
// would take the screen for hours.
const TSUNAMI_TAKEOVER = new Set(["Warning", "MajorWarning"]);
const tsunamiAlarm = (ev) => !!ev && (typeof ev.tsunamiAlarm === "boolean" ? ev.tsunamiAlarm : TSUNAMI_TAKEOVER.has(ev.tsunami));
// An EEW 警報 (P2P's are all 警報; a Wolfx 予報 carries warn:false) always shows.
const isWarning = (ev) => !!ev && ev.kind === "eew" && ev.warn !== false;
function mustTakeOver(ev) {
  return tsunamiAlarm(ev) || isWarning(ev) || quakeScale(ev) >= (minScale || 0);
}
// How "serious" a bulletin is, for the dismiss rule: the raw 震度 (-1 unknown) plus
// a big step for a tsunami warning. A dismissed event stays closed for follow-ups
// of the same or lower rank only — an EEW whose 第2報 escalates 震度3 → 6弱, or a
// 地震情報 that gains a 津波警報, is new information and reopens the screen. A 警報
// outranks any 予報, so a dismissed 予報 never holds back its quake's 警報.
function severityRank(ev) {
  const s = Number(ev && ev.maxScale);
  return (Number.isFinite(s) && s >= 0 ? s : -1)
    + (tsunamiAlarm(ev) ? (ev.tsunamiGrade === "MajorWarning" ? 2000 : 1000) : 0)
    + (isWarning(ev) ? 100 : 0);
}
// May another quake's report cover the one a takeover is showing? The strongest live
// picture stays; what is about to shake beats what already has. Mirrors _supersedes
// in backend/earthquake.py, which decides the same for a tablet that reconnects.
function outranks(ev, up) {
  if (isWarning(ev) !== isWarning(up) && ev.kind === "eew" && up.kind === "eew") return isWarning(ev);
  if (isWarning(up) || (ev.kind === "eew" && up.kind === "eew")) return quakeScale(ev) > quakeScale(up);
  if (tsunamiAlarm(up) && !tsunamiAlarm(ev) && !isWarning(ev)) return false;
  return tsunamiAlarm(ev) || quakeScale(ev) >= quakeScale(up);
}

function formatDepth(km) {
  if (km === null || km === undefined || km < 0) return t("unknown");
  if (km === 0) return t("veryShallow");
  return km + "km";
}
function formatMag(m) {
  if (m === null || m === undefined || m < 0) return t("unknown");
  return "M" + (Number.isInteger(m) ? m.toFixed(1) : m);
}
function quakeDate(s) {
  const d = new Date(String(s || "").replace(/\//g, "-").replace(" ", "T"));
  return isNaN(d.getTime()) ? null : d;
}
function formatOrigin(s) {
  if (!s) return "—";
  const d = quakeDate(s);
  if (!d) return s;
  return new Intl.DateTimeFormat(locale, {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(d);
}

// A real earthquake/EEW arrived: take over the screen and auto-hide after the hold.
function handleQuake(ev) {
  if (!ev || !ev.kind) return;
  const up = quakeUp() && !manualMode ? shownEvent : null;   // what a takeover is showing now
  if (ev.cancelled) {
    // a cancel only ends the event it refers to — not an unrelated takeover
    // that happens to be on screen, and never a manual 🗾 browse session
    if (up && eventBase(up) === eventBase(ev)) showCancelled();
    return;
  }
  if (ev.kind === "quake") noteRecentQuake(ev);
  const key = [ev.kind, ev.id, ev.bulletin, tsunamiAlarm(ev) ? ev.tsunamiGrade : ""].join(":");
  if (up && sameQuake(ev, up)) {
    // Its own next report, whatever this device's threshold: what is on the screen must
    // not stay out of date. Only news worth a takeover starts the hold afresh, though —
    // not a replay after a reconnect, not a forecast revised down.
    const news = key !== currentQuakeKey && mustTakeOver(ev);
    showQuakeLayout(ev);
    currentQuakeKey = key;
    if (news && holdMs(ev) > quakeEnd - Date.now()) scheduleHide(ev);   // never cut short by a late copy
    return;
  }
  if (!mustTakeOver(ev)) return;                   // below this device's 震度 threshold → 🗾 list only
  if (up && !outranks(ev, up)) return;
  if (!manualMode && dismissed.has(eventBase(ev)) && severityRank(ev) <= dismissed.get(eventBase(ev))) return;  // user closed this one
  dismissed.delete(eventBase(ev));
  manualMode = false;
  quakeSession++;
  quakeWhole = false;
  $q("quake-recent").classList.add("hidden");      // live takeover: no list
  showQuakeLayout(ev);
  currentQuakeKey = key;
  scheduleHide(ev);
}

// Keep the browse list fresh, newest quake first (a late report of an older one must
// not jump to the top). Someone looking at it right now sees the change at once.
function noteRecentQuake(ev) {
  recentQuakes = [ev, ...recentQuakes.filter((e) => !sameQuake(ev, e))]
    .sort((a, b) => String(b.originTime || "").localeCompare(String(a.originTime || ""))).slice(0, recentCount);
  if (manualMode && quakeUp()) {
    if (shownEvent && sameQuake(ev, shownEvent)) { shownEvent = ev; renderQuake(ev); }
    renderRecentList();
    markRecent(recentQuakes.findIndex((e) => shownEvent && sameQuake(e, shownEvent)));
  }
}

// ✕ sits exactly where 🗾 is, so one spot opens and closes the quake screen. 🗾's
// place depends on the header (a live alert banner pushes it down, sizes are
// clamp()ed), so measure it rather than mirror it in CSS.
function alignQuakeClose() {
  if (!quakeUp()) return;
  const tb = $q("quake-toggle").getBoundingClientRect();
  if (!tb.width) return;                           // not laid out: keep the CSS position
  const btn = $q("quake-close"), zoom = $q("quake-zoom");
  // …but never over the panel's title: under a banner of two or three lines 🗾 sits lower
  // than the panel can reach.
  const css = getComputedStyle(document.querySelector(".quake-panel"));
  const panelTop = window.innerHeight * (1 - parseFloat(css.maxHeight) / 100) - parseFloat(css.bottom);
  const r = btn.offsetWidth / 2, top = Math.max(0, Math.min(tb.top + tb.height / 2 - r, panelTop - r * 2 - 4));
  btn.style.top = top + "px";
  const right = Math.max(0, window.innerWidth - (tb.left + tb.width / 2) - r);
  btn.style.right = right + "px";
  zoom.style.top = top + "px";                     // beside it: below would be the panel's place
  zoom.style.right = right + r * 2.3 + "px";
}
window.addEventListener("resize", () => { alignQuakeClose(); if (quakeUp()) paintQuakeMap(); });

function showQuakeLayout(ev) {
  shownEvent = ev || null;
  overlay.classList.remove("hidden");              // first: the map frames itself on what is laid out
  alignQuakeClose();
  overlay.classList.toggle("is-eew", !!ev && ev.kind === "eew");
  overlay.classList.toggle("is-warning", isWarning(ev));
  overlay.classList.toggle("is-live", !!ev);   // system takeover (not a 🗾 browse): caution-tape frame
  $q("quake-toggle").classList.add("active");
  if (ev) $q("quake-foot").classList.remove("hidden");   // the panel at its full height: the map is framed around it
  if (ev) renderQuake(ev); else renderEmptyQuake();
  // a system takeover is about the quake alone: no rain (and none left over from a 🗾 browse)
  if (ev) stopQuakeRain(); else startQuakeRain();
  if (ev) closeLink();   // and nothing left running under it (the link page would outlast the hold)
}

// The alarm was withdrawn: say so for a moment. A red screen that merely vanishes
// leaves everyone wondering whether to keep hiding under the table.
function showCancelled() {
  overlay.classList.remove("is-eew", "is-warning");
  $q("quake-banner").className = "quake-banner cancelled";
  $q("quake-sub").textContent = t("eewCancelled");
  $q("quake-serial").textContent = "";
  setQuakeWave(null);
  currentQuakeKey = null;
  shownEvent = null;                               // retracted: the next alarm has nothing to outrank
  scheduleHide({ holdFor: CANCELLED_MS / 1000 });
}

// Idle timer for a manually-opened overlay: return to the dashboard if untouched,
// so a stray tap on the wall tablet doesn't hide the info screen indefinitely.
function armManualIdle() {
  clearTimeout(quakeIdleTimer);
  quakeIdleTimer = setTimeout(closeQuake, MANUAL_IDLE_MS);
}

// Manual button (🗾): open the earthquake layout on demand, or close it.
function toggleQuakeLayout() {
  if (quakeUp()) { closeQuake(); return; }
  dismissed.clear();                  // user wants to look; allow live events again
  manualMode = true;
  quakeWhole = true;                  // the country first, with its rain; a quake picked from the list zooms in
  stopQuakeCountdown();
  loadRecentQuakes();                 // on-demand refresh so the browse list is current when opened
  if (recentQuakes.length) {
    renderRecentList();
    $q("quake-recent").classList.remove("hidden");
    selectRecent(0);                  // show the newest, list lets you pick others
  } else {
    $q("quake-recent").classList.add("hidden");
    showQuakeLayout(null);            // nothing recorded yet -> empty state
  }
  armManualIdle();
}

// Build the tappable list of recent quakes (manual browse mode only).
function renderRecentList() {
  const el = $q("quake-recent");
  const add = (parent, tag, cls, text) => {
    const e = document.createElement(tag);
    e.className = cls;
    if (text !== undefined) e.textContent = text;
    parent.appendChild(e);
    return e;
  };
  el.innerHTML = "";
  add(el, "div", "rq-title", t("recentList"));
  recentQuakes.forEach((ev, i) => {
    const h = ev.hypocenter || {};
    const item = add(el, "div", "rq-item");
    add(item, "span", "r-badge " + (ev.maxScale > 0 ? scaleClass(ev.maxScale) : "i0"), ev.maxIntensity || "—");
    const txt = add(item, "div", "rq-text");
    add(txt, "div", "rq-place", h.name || "—");
    add(txt, "div", "rq-time", formatOrigin(ev.originTime));
    if (h.magnitude >= 0) add(item, "span", "rq-mag", formatMag(h.magnitude));
    item.onclick = () => { quakeWhole = false; selectRecent(i); };
  });
}
function markRecent(i) {
  document.querySelectorAll("#quake-recent .rq-item").forEach((el, k) => el.classList.toggle("active", k === i));
}

// Show recent quake i and highlight its list row.
function selectRecent(i) {
  const ev = recentQuakes[i];
  if (!ev) return;
  shownEvent = ev;
  overlay.classList.remove("hidden");
  alignQuakeClose();
  overlay.classList.remove("is-eew", "is-warning", "is-live");
  $q("quake-toggle").classList.add("active");
  markRecent(i);
  renderQuake(ev);
  armManualIdle();   // each interaction resets the auto-close countdown
  startQuakeRain();
}

// The map (or its button) was tapped: the quake's surroundings ⇄ the whole country.
function toggleQuakeZoom() {
  if (!shownEvent) return;
  quakeWhole = !quakeWhole;
  paintQuakeMap();
  if (manualMode) armManualIdle();
}

$q("quake-map").onclick = toggleQuakeZoom;
// map.js, once its data is in: only now is it known which area this city lies in
$q("quake-map").addEventListener("mapready", () => { if (shownEvent) { renderHere(shownEvent); paintQuakeMap(); } });
$q("quake-zoom").onclick = toggleQuakeZoom;

// Close the earthquake screen (✕ or 🗾). Dismissing a live event keeps it closed
// (so the 60 s poll won't immediately reopen it) until a new quake or manual reopen.
function closeQuake() {
  if (shownEvent && !manualMode) {
    dismissed.set(eventBase(shownEvent), severityRank(shownEvent));
    if (dismissed.size > 8) dismissed.delete(dismissed.keys().next().value);
  }
  hideQuake();
}

function renderEmptyQuake() {
  $q("quake-banner").className = "quake-banner report";
  $q("quake-title").textContent = t("quakeInfo");
  $q("quake-sub").textContent = t("noQuake");
  $q("quake-serial").textContent = "";
  setQuakeBadge(null);
  $q("quake-caption").textContent = t("maxIntensity");
  ["q-epicenter", "q-mag", "q-depth", "q-origin"].forEach((id) => { $q(id).textContent = "—"; });
  ["q-tsunami", "q-here", "q-forecast"].forEach((id) => $q(id).classList.add("hidden"));
  $q("quake-regions").innerHTML = "";
  $q("quake-zoom").classList.add("hidden");
  setQuakeWave(null);
  paintQuakeMap();
}

// "6弱" as a big 6 and a small 弱: the digit is what must read across the room
function setQuakeBadge(ev) {
  const el = $q("quake-badge"), label = (ev && ev.maxIntensity) || "";
  el.className = "intensity-badge " + (ev && ev.maxScale > 0 ? scaleClass(ev.maxScale) : "i0");
  el.textContent = label.slice(0, 1) || "—";
  if (label.length > 1) {
    const s = document.createElement("small");
    s.textContent = label.slice(1);
    el.appendChild(s);
  }
}

// Own keys only: an upstream value like "constructor" would print a function's source.
const ownText = (map, key) => (Object.prototype.hasOwnProperty.call(map, key) && map[key]) || "";

function renderQuake(ev) {
  const isEew = ev.kind === "eew", hypo = ev.hypocenter || {};
  // a 予報 (Wolfx) is not a warning: don't word or colour it like one
  $q("quake-banner").className = "quake-banner " + (isWarning(ev) ? "warning" : isEew ? "forecast" : "report");
  $q("quake-title").textContent = isEew ? t("eew") : t("quakeInfo");
  $q("quake-serial").textContent = isEew && ev.report
    ? t("eewReport").replace("{n}", ev.report) + (ev.final ? " " + t("eewFinal") : "") : "";
  $q("quake-sub").textContent = isEew ? t(isWarning(ev) ? "eewSub" : "eewForecastSub") : (ev.issueLabel || "");

  setQuakeBadge(ev);
  $q("quake-caption").textContent = t(isEew ? "maxPredicted" : "maxIntensity");
  $q("q-epicenter").textContent = hypo.name || "—";
  $q("q-estimated").classList.toggle("hidden", !hypo.fromEew);     // from the EEW, not measured yet
  $q("q-mag").textContent = formatMag(hypo.magnitude);
  $q("q-depth").textContent = formatDepth(hypo.depth);
  $q("q-origin").textContent = manualMode ? formatOrigin(ev.originTime)
    : (String(ev.originTime || "").match(/\d\d:\d\d/) || ["—"])[0];       // a takeover is about just now: no date

  // tsunami (earthquake reports only, when info exists). The grade in force comes from
  // 気象庁's 津波予報; without it a report only says that one is out.
  const tsu = isEew ? "" : ownText(t("tsunamiGrade"), ev.tsunamiGrade) || ownText(t("tsunamiMap"), ev.tsunami);
  $q("q-tsunami").textContent = tsu;
  $q("q-tsunami").className = "q-tsunami " + (!tsu ? "hidden"
    : ev.tsunamiGrade === "MajorWarning" ? "major" : ev.tsunamiGrade === "Watch" || ev.tsunami === "Watch" ? "watch"
    : ev.tsunamiGrade || TSUNAMI_TAKEOVER.has(ev.tsunami) ? "warning" : "calm");

  // the forecast this report answers, when it was another one
  const was = !isEew && ev.forecast && ev.forecast !== ev.maxIntensity ? ev.forecast : "";
  $q("q-forecast").textContent = was ? t("wasForecast").replace("{s}", was) : "";
  $q("q-forecast").classList.toggle("hidden", !was);

  renderQuakeRegions(ev);
  $q("quake-zoom").classList.remove("hidden");
  setQuakeWave(manualMode ? null : ev);
  paintQuakeMap();
  renderHere(ev);
}

// 各地の震度 — prefectures grouped by intensity level (report style)
function renderQuakeRegions(ev) {
  const regions = $q("quake-regions");
  regions.innerHTML = "";
  const groups = {};
  (ev.regions || []).forEach((r) => {
    if (!r || !r.label) return;
    (groups[r.scale] = groups[r.scale] || { label: r.label, names: [] }).names.push(r.name);
  });
  Object.keys(groups).map(Number).sort((a, b) => b - a).forEach((scale) => {
    const g = groups[scale];
    const row = document.createElement("div");
    row.className = "shindo-group";
    const b = document.createElement("span");
    b.className = "r-badge " + scaleClass(scale);
    b.textContent = g.label;
    const names = document.createElement("span");
    names.className = "shindo-names";
    names.textContent = g.names.join("　");
    row.appendChild(b); row.appendChild(names);
    regions.appendChild(row);
  });
}

// ---- this tablet's own city --------------------------------------------------
function quakeHome() {
  const c = cities.find((it) => it && it.id === cityId);
  return c && Number.isFinite(c.lat) && Number.isFinite(c.lon) ? c : null;
}
// Its 震度 as {scale, label}, or null when the report does not say.
function hereScale(ev, c) {
  const area = c && window.QuakeMap && window.QuakeMap.areaAt ? window.QuakeMap.areaAt(c.lat, c.lon) : "";
  const hit = area && (ev.areas || []).find((a) => a && a.name === area);
  return hit ? { scale: hit.scale, label: SCALE_LABEL[hit.scale] || "" } : null;
}
function renderHere(ev) {
  const el = $q("q-here"), c = quakeHome(), hit = hereScale(ev, c);
  el.classList.toggle("hidden", !hit || !hit.label);
  if (!hit) return;
  $q("q-here-name").textContent = `${c.name} ${t(ev.kind === "eew" ? "herePredicted" : "hereFelt")}`;
  $q("q-here-badge").className = "r-badge " + scaleClass(hit.scale);
  $q("q-here-badge").textContent = hit.label;
}

function paintQuakeMap() {
  if (!window.QuakeMap || !quakeUp()) return;
  const ev = shownEvent, c = quakeHome(), here = ev && hereScale(ev, c);
  window.QuakeMap.paint(!ev ? { whole: true, home: c } : {
    areas: ev.areas, regions: ev.regions, hypo: ev.hypocenter,
    // this city belongs in the frame while the shaking is on its way, or if it felt it
    home: c && { lat: c.lat, lon: c.lon, name: c.name, show: !manualMode && (quakeArriveAt !== null || !!here && here.scale >= 20) },
    whole: quakeWhole, session: manualMode ? null : quakeSession, insets: quakeInsets(),
  });
  const zoom = $q("quake-zoom");
  zoom.classList.toggle("zoomed", !quakeWhole);
  zoom.setAttribute("aria-label", t(quakeWhole ? "zoomIn" : "zoomOut"));
}

// The part of the screen the panel and the list cover: the map keeps the quake clear of it.
function quakeInsets() {
  const W = overlay.clientWidth, H = overlay.clientHeight, list = $q("quake-recent"), gap = 12;
  const p = document.querySelector("#quake-overlay .quake-panel").getBoundingClientRect();
  const l = list.classList.contains("hidden") ? null : list.getBoundingClientRect();
  if (!W || !p.width) return {};
  return W > H ? { right: W - p.left + gap, left: l ? l.right + gap : 0 }
               : { bottom: H - p.top + gap, top: l ? l.bottom + gap : 0 };
}

// ---- the waves on their way ----------------------------------------------------
// ev.wave (backend/travel.py) carries how long ago the quake struck as a duration, so
// the countdown runs on performance.now() and a wrong tablet clock cannot spoil it.
let quakeArriveAt = null;           // performance.now() of the S wave at this city, or null
function setQuakeWave(ev) {
  const w = ev && ev.wave, h = ev && ev.hypocenter;
  const started = w && Number.isFinite(w.age) ? performance.now() - w.age * 1000 : null;
  const s = started !== null && w.arrive ? w.arrive[cityId] : undefined;
  quakeArriveAt = Number.isFinite(s) ? started + s * 1000 : null;
  if (window.QuakeMap && window.QuakeMap.setWave) {
    window.QuakeMap.setWave(started === null ? null
      : { lat: h && h.latitude, lon: h && h.longitude, km: w.km, p: w.p, s: w.s, started });
  }
  tickArrival();
}
const ARRIVED_MS = 20 * 1000;       // "it is here" stays this long
function tickArrival() {
  const el = $q("q-arrival"), left = quakeArriveAt === null ? null : quakeArriveAt - performance.now();
  const show = left !== null && (left > 0 || left > -ARRIVED_MS && !!shownEvent && shownEvent.kind === "eew");
  el.classList.toggle("hidden", !show);
  if (!show) return;
  const sec = Math.ceil(left / 1000);
  el.classList.toggle("arrived", sec <= 0);
  const c = quakeHome();
  setText($q("q-arrival-label"), `${c ? c.name : ""} ${t(sec > 0 ? "arrivesIn" : "arrived")}`.trim());
  setText($q("q-arrival-sec"), sec > 0 ? String(sec) : "");
  setText($q("q-arrival-unit"), sec > 0 ? t("seconds") : "");
}
function setText(el, s) { if (el.textContent !== s) el.textContent = s; }

// ---- the hold --------------------------------------------------------------
// ev.holdFor is a duration, so it runs on this tablet's clock however wrong that is
// (expiresAt, the server's epoch, only for a server that does not send it).
const holdMs = (ev) => Math.max(0, ev.holdFor ? ev.holdFor * 1000 : ev.expiresAt * 1000 - Date.now()) || 0;
let quakeEnd = 0;                   // when the screen now up will close
function scheduleHide(ev) {
  stopQuakeCountdown();
  const hold = holdMs(ev), end = quakeEnd = Date.now() + hold, bar = $q("quake-bar");
  let shown = null;
  const tick = () => {
    tickArrival();
    const left = Math.max(0, Math.round((end - Date.now()) / 1000));
    if (left === shown) return;                    // four ticks a second for the arrival; this moves once
    shown = left;
    setText($q("quake-remaining"), `${t("remaining")} ${left}s`);
    bar.style.transform = `scaleX(${(left * 1000 / (hold || 1)).toFixed(3)})`;
    if (left <= 0) hideQuake();
  };
  tick();
  $q("quake-foot").classList.remove("hidden");
  quakeTickTimer = setInterval(tick, 250);
  quakeHideTimer = setTimeout(hideQuake, hold);
}
// A manual browse has no hold; a live event supersedes any browse auto-close.
function stopQuakeCountdown() {
  clearTimeout(quakeHideTimer);
  clearInterval(quakeTickTimer);
  clearTimeout(quakeIdleTimer);
  $q("quake-foot").classList.add("hidden");
}

function hideQuake() {
  stopQuakeCountdown();
  overlay.classList.add("hidden");
  overlay.classList.remove("is-eew", "is-warning", "is-live");
  $q("quake-recent").classList.add("hidden");
  $q("quake-toggle").classList.remove("active");
  currentQuakeKey = null;
  manualMode = false;
  shownEvent = null;
  setQuakeWave(null);
  stopQuakeRain();
}

// ---- rain outlook over the quake map ---------------------------------------
// While a 🗾 browse is up (never on a system takeover), the next hours of 降水短時間予報 loop over the map in
// JMA's own colours (/api/radar/quake; the backend stitches one image per hour). Optional by
// design: it is asked for only after the quake is painted, a failure leaves the
// screen as it was, and one fetch serves the whole time the overlay stays open —
// switching quakes or list entries keeps the layers and the one timer chain.
// Images load one frame ahead of the loop (QuakeMap.loadRain), never all at once:
// the loop waits for a slow frame rather than flood the connections the quake
// screen's own requests need.
const QUAKE_RAIN_FRAME_MS = 800;   // per frame
const QUAKE_RAIN_HOLD_MS = 2000;   // the last frame stays this long before the loop restarts
const QUAKE_RAIN_IMAGE = /^\/api\/radar\/outlook\/(none|immed)\/\d{14}\/\d{14}\.png$/;
let quakeRainFrames = [], quakeRainIdx = 0, quakeRainTimer = null;
let quakeRainAsked = false;        // a fetch is out or its frames are laid, for this opening
let quakeRainSeq = 0;              // bumped by every stop: a late response for a closed overlay is dropped
let quakeRainNext = null;          // the next frame's image load (QuakeMap.loadRain)

async function startQuakeRain() {
  if (quakeRainAsked || !window.QuakeMap || !window.QuakeMap.setRain || !window.QuakeMap.loadRain) return;
  quakeRainAsked = true;
  const seq = quakeRainSeq;
  const d = await getJson("/api/radar/quake", null);
  if (seq !== quakeRainSeq || overlay.classList.contains("hidden")) return;
  // only a well-formed image of our own outlook route ever becomes an image href
  const box = d && Array.isArray(d.box) && d.box.length === 4 && d.box.every(Number.isFinite)
    && d.box[0] < d.box[2] && d.box[1] < d.box[3] ? d.box : null;
  const frames = box && Array.isArray(d.frames)
    ? d.frames.filter((f) => f && typeof f.time === "string" && typeof f.image === "string"
                             && QUAKE_RAIN_IMAGE.test(f.image)) : [];
  if (!frames.length) return;
  try {
    window.QuakeMap.setRain(frames, box);
  } catch (_) {
    stopQuakeRain();
    return;
  }
  quakeRainFrames = frames;
  await window.QuakeMap.loadRain(0);
  if (seq !== quakeRainSeq) return;
  showQuakeRainFrame(0);
  scheduleQuakeRainStep();
}

function showQuakeRainFrame(i) {
  quakeRainIdx = i;
  window.QuakeMap.showRain(i);
  const f = quakeRainFrames[i];
  // rounded up: the 10-minute run is a little older than "now", and rounding to
  // nearest would label its last frame and the hourly run's first one alike
  const ahead = Math.max(1, Math.ceil((Date.parse(f.time) - Date.now()) / 3600000));
  const el = document.getElementById("quake-rain");
  el.textContent = `${t("quakeRain")} +${ahead}h ${radarClock(f.time)}`;   // radarClock: radar.js
  el.classList.remove("hidden");
}

// The one timer chain: every start/stop/step clears it before re-arming. The
// next frame's image starts loading now; the step shows it once the delay is up
// AND they have loaded (or failed).
function scheduleQuakeRainStep() {
  clearTimeout(quakeRainTimer);
  const last = quakeRainFrames.length - 1;
  quakeRainNext = last > 0 ? window.QuakeMap.loadRain((quakeRainIdx + 1) % quakeRainFrames.length) : null;
  quakeRainTimer = last > 0
    ? setTimeout(quakeRainStep, quakeRainIdx === last ? QUAKE_RAIN_HOLD_MS : QUAKE_RAIN_FRAME_MS) : null;
}
function quakeRainStep() {
  const seq = quakeRainSeq, next = (quakeRainIdx + 1) % quakeRainFrames.length;
  clearTimeout(quakeRainTimer);
  quakeRainTimer = null;
  Promise.resolve(quakeRainNext).then(() => {
    if (seq !== quakeRainSeq || quakeRainTimer !== null) return;   // stopped, or another step got there first
    showQuakeRainFrame(next);
    scheduleQuakeRainStep();
  });
}

// Stop the loop and drop every rain layer: a hidden overlay holds no timer and no images.
function stopQuakeRain() {
  quakeRainSeq++;
  clearTimeout(quakeRainTimer);
  quakeRainTimer = null;
  quakeRainFrames = [];
  quakeRainIdx = 0;
  quakeRainNext = null;
  quakeRainAsked = false;
  const el = document.getElementById("quake-rain");
  el.textContent = "";
  el.classList.add("hidden");
  if (window.QuakeMap && window.QuakeMap.clearRain) window.QuakeMap.clearRain();
}

// Seed / refresh the recent-quakes list so 🗾 always has something to browse.
// While the 🗾 browser is open the refresh has to repaint, otherwise the
// on-demand fetch that toggleQuakeLayout() fires is fetched and then thrown away.
async function loadRecentQuakes() {
  try {
    const list = await (await fetch("/api/earthquake/recent")).json();
    if (!Array.isArray(list) || !list.length) return;
    const wasShowing = shownEvent;                           // keep the user's pick selected
    recentQuakes = list;
    if (!manualMode || overlay.classList.contains("hidden")) return;
    const i = recentQuakes.findIndex((e) => wasShowing && sameQuake(e, wasShowing));
    renderRecentList();
    document.getElementById("quake-recent").classList.remove("hidden");
    selectRecent(i >= 0 ? i : 0);
  } catch (_) { /* ignore */ }
}

async function pollQuake() {
  try {
    const ev = await (await fetch("/api/earthquake/current")).json();
    // the server's active() already filters expired events by ITS clock — comparing
    // its epoch against the tablet clock here would mis-drop alerts on a skewed tablet
    // Not one that is about to end anyway: this tablet's own countdown may have run out
    // a moment before the server's, and the screen would come back for a second.
    if (ev && ev.kind && !(ev.holdFor < 5)) handleQuake(ev);
  } catch (_) { /* ignore */ }
}

// ---- feed health -----------------------------------------------------------
// Every backend failure path degrades to last-good data, so a dead upstream looks
// exactly like a quiet one from here. Poll /api/health and mark the 🗾 button when
// the live quake feed is down — the one outage worth noticing from across a room.
let quakeFeedState = "ok";   // "ok" | "fallback" (JMA polling) | "down" (no source)
async function pollHealth() {
  const h = await getJson("/api/health", null);
  if (!h) {
    // Backend unreachable. Say so on the badge, but leave every panel's state
    // alone: the "データを取得できません" placeholder set while the backend was
    // still answering must not revert to "取得中…" now that it is gone.
    quakeFeedState = "down";
    setFeedBadge();
    return;
  }
  const q = h.quake || null;
  quakeFeedState = !q ? "down" : q.connected ? "ok" : q.fallbackActive ? "fallback" : "down";
  setFeedBadge();
  markStalePanels(h);
  checkBuild(h.build);                             // the server was upgraded → reload (app.js)
}

// The badge reflects the worst of two links: the backend's P2P feed, and THIS
// tablet's socket to the backend. A tablet whose WebSocket is down gets no push
// at all — for an EEW that is the whole product — even while the backend is fine.
function setFeedBadge() {
  const btn = document.getElementById("quake-toggle");
  if (!btn) return;
  const state = quakeFeedState === "ok" && !wsOpen ? "nolink" : quakeFeedState;
  btn.classList.toggle("feed-degraded", state === "fallback");
  btn.classList.toggle("feed-down", state === "down" || state === "nolink");
  btn.title = t(state === "ok" ? "feedOk" : state === "fallback" ? "feedFallback"
             : state === "nolink" ? "feedNoLink" : "feedDown");
}

// A panel that never received data sits on "データ取得中…" forever. After the
// backend has told us that feed is actually failing, that placeholder is a lie —
// say so instead. We do NOT fabricate a card with "—" in every slot: an empty
// shape that looks like real data is worse than an honest empty state.
//
// A panel that HAS data but whose feed stopped updating hours ago is the other
// lie: it looks exactly like a quiet day. /api/health judges that age (`stale`,
// three missed refreshes); here the panel is dimmed and labelled. The data stays
// — last-good is the whole design — but the viewer can tell it is old.
const STALE_PANELS = {            // feed name in /api/health → the panel(s) it fills
  "weather":    () => [document.getElementById("today"), document.getElementById("weekly")],
  "weather.hourly": () => document.getElementById("hourly"),
  "news.ai":    () => document.getElementById("news-ai").closest(".news-col"),
  "news.japan": () => document.getElementById("news-japan").closest(".news-col"),
  "fx":         () => document.getElementById("fx-body").closest(".info-cell"),
  "holiday":    () => document.getElementById("holiday-cell"),
  "anime":      () => document.getElementById("anime-body").closest(".anime-panel"),
};
function markStalePanels(health) {
  const down = new Set((health && health.degraded) || []);
  const loading = document.querySelector("#today .loading");
  if (loading && !lastWeather) {
    loading.textContent = t(down.has("weather") ? "noDataError" : "noData");
    loading.classList.toggle("is-error", down.has("weather"));
  }
  const feeds = (health && health.feeds) || {};
  Object.keys(STALE_PANELS).forEach((name) => {
    const stale = !!(feeds[name] && feeds[name].stale);
    [].concat(STALE_PANELS[name]()).forEach((el) => {
      if (!el) return;
      el.classList.toggle("is-stale", stale);
      if (stale) el.setAttribute("data-stale", t("stale")); else el.removeAttribute("data-stale");
    });
  });
}

// ---- WebSocket -------------------------------------------------------------
// The server sends {"type":"ping"} every 10 s. A browser cannot notice a half-open
// socket on its own (Wi-Fi blip, AP reboot: readyState stays OPEN, nothing ever
// arrives — including the next EEW), so the watchdog below treats three missed
// pings as dead and reconnects; the server replays any active event on connect.
let ws = null, wsOpen = false, wsLastMsg = 0, wsWasConnected = false;
const WS_STALE_MS = 3 * 10 * 1000;
// Reconnect quickly, but not at a fixed 3 s forever: a weekend backend outage
// would be ~60k attempts per tablet. Doubling up to 20 s keeps the worst-case
// delay small (the 60 s poll and the replay-on-connect cover the gap anyway).
const WS_RETRY_MIN_MS = 3000, WS_RETRY_MAX_MS = 20000;
let wsRetryMs = WS_RETRY_MIN_MS;
function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const sock = new WebSocket(`${proto}://${location.host}/ws`);
  ws = sock;
  wsLastMsg = Date.now();
  sock.onopen = () => {
    wsLastMsg = Date.now();
    wsOpen = true;
    wsRetryMs = WS_RETRY_MIN_MS;
    setFeedBadge();
    if (wsWasConnected) { loadRecentQuakes(); loadNews(); loadWarnings(); }   // pushes sent during the gap are gone
    wsWasConnected = true;
  };
  sock.onmessage = (e) => {
    wsLastMsg = Date.now();
    try {
      const m = JSON.parse(e.data);
      if (m.type === "earthquake") handleQuake(m.event);
      else if (m.type === "alerts") {             // severe alerts changed: the banner at once, the rows as they load
        renderAlertBanner(m.items);
        loadNews();
      }
      else if (m.type === "warnings") loadWarnings();   // 気象警報 changed for some city
    } catch (_) { /* ignore */ }
  };
  sock.onclose = () => {
    if (ws !== sock) return;                       // superseded by the watchdog; it already reconnected
    wsOpen = false;
    setFeedBadge();
    setTimeout(connectWS, wsRetryMs);
    wsRetryMs = Math.min(wsRetryMs * 2, WS_RETRY_MAX_MS);
  };
  sock.onerror = () => { try { sock.close(); } catch (_) {} };
}
function watchWS() {
  if (!ws || ws.readyState !== 1) return;          // connecting/closing: onclose handles it
  if (Date.now() - wsLastMsg < WS_STALE_MS) return;
  const dead = ws;                                 // silent for 3 pings: assume half-open
  ws = null;
  wsOpen = false;
  dead.onclose = null; dead.onmessage = null; dead.onerror = null;
  try { dead.close(); } catch (_) { /* already gone */ }
  connectWS();                                     // don't wait for the close handshake
}
