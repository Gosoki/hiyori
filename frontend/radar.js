"use strict";

// 雨雲レーダー (tap the today card): a full-screen loop of the past hour of observed rain into the
// forecast (JMA ナウキャスト, then 降水短時間予報) over a dark base map, centred on
// this tablet's city. The backend picks the frames (/api/radar/frames) and stitches
// the tiles into one image per frame, so the page stays same-origin under the CSP
// and the tablet decodes a dozen pictures, not a few hundred tiles. Sits BELOW the
// earthquake overlay (style.css): a quake always covers it.

const radarOverlay = document.getElementById("radar-overlay");
const RADAR_FRAME_MS = 700;            // per frame
const RADAR_HOLD_MS = 2000;            // the last frame stays this long before the loop restarts
const RADAR_SEEK_MS = 8000;            // …and so does a frame picked on the time bar
const RADAR_IDLE_MS = 5 * 60 * 1000;   // a wall tablet must find its own way back to the dashboard
const RADAR_VIEW_STEP = 64;            // image sizes the backend makes: multiples of this…
const RADAR_VIEW_MAX = 2048;           // …up to this, either side (radar.VIEW_STEP / VIEW_MAX)
const RADAR_RETRY_MS = 3000;           // one delayed retry for an image that failed to load
const RADAR_WAIT_MS = 200;             // how often the loop looks whether the next image has arrived
const RADAR_LAYER = /^(nowc|rasrf)\/(none|immed)\/\d{14}\/\d{14}$/;   // a frame's `layer`
const RADAR_STALE_MS = 20 * 60 * 1000; // newest observation older than this → the list stopped updating upstream
let radarData = null;                  // validated /api/radar/frames response while open
let radarLayers = [];                  // one rain layer per frame, same order as radarData.frames
let radarIdx = 0, radarTimer = null, radarIdleTimer = null, radarResizeTimer = null;
let radarSeq = 0;                      // bumped by every open/close: a late response for an old session is dropped
let radarBuiltFor = "";                // "WxH" the layers were laid out for

const radarTimeFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
function radarClock(iso) {
  const d = new Date(iso);
  return isNaN(d.getTime()) ? String(iso || "").slice(11, 16) : radarTimeFmt.format(d);
}

// The backend stitches the tiles: one dark base image and one rain image per frame,
// each the viewport's size rounded up to RADAR_VIEW_STEP with the city at its centre.
// All requested now, ahead of the loop, which waits at a frame whose image is still on
// its way; centring the images on the viewport puts the city at its centre.
function buildRadar() {
  const map = document.getElementById("radar-map");
  clearRadarMap();
  radarLayers = [];
  const W = window.innerWidth, H = window.innerHeight;
  radarBuiltFor = W + "x" + H;
  const fit = (v) => Math.min(RADAR_VIEW_MAX, Math.max(RADAR_VIEW_STEP, Math.ceil(v / RADAR_VIEW_STEP) * RADAR_VIEW_STEP));
  const w = fit(W), h = fit(H);
  const view = `/api/radar/view/${encodeURIComponent(radarData.city)}/${w}x${h}/`;
  const layer = (cls, src) => {
    const img = document.createElement("img");
    img.className = "radar-layer " + cls;
    img.alt = "";
    img.width = w; img.height = h;
    img.style.left = Math.round((W - w) / 2) + "px";
    img.style.top = Math.round((H - h) / 2) + "px";
    // A failed image (502: a tile it needs could not be fetched) stays blank, not a
    // broken-image icon — but marked, so a rain frame with holes never passes for a
    // dry sky. A 502 is never cached, so one delayed retry can still fill it.
    img.onerror = () => {
      img.style.visibility = "hidden";
      img.dataset.failed = "1";
      if (radarLayers[radarIdx] === img) showRadarFrame(radarIdx);   // failed while on screen
      if (img.dataset.retried) return;
      img.dataset.retried = "1";
      setTimeout(() => {
        if (img.isConnected) img.src = img.src;      // closed / rebuilt meanwhile: drop it
      }, RADAR_RETRY_MS);
    };
    img.onload = () => {
      img.style.visibility = "";
      delete img.dataset.failed;
      img.dataset.loaded = "1";
      if (radarLayers[radarIdx] === img) showRadarFrame(radarIdx);
    };
    img.src = src;
    map.appendChild(img);
    return img;
  };
  layer("radar-base", view + "base.jpg");
  radarData.frames.forEach((f) => radarLayers.push(layer("radar-rain", view + f.layer + ".png")));
  const marker = document.createElement("div");
  marker.className = "radar-marker";
  marker.style.left = W / 2 + "px";
  marker.style.top = H / 2 + "px";
  map.appendChild(marker);
}

function showRadarFrame(i) {
  if (radarLayers[radarIdx]) radarLayers[radarIdx].classList.remove("on");
  radarIdx = i;
  radarLayers[i].classList.add("on");
  const f = radarData.frames[i], last = radarLayers.length - 1;
  document.getElementById("radar-time").textContent = radarClock(f.time);
  const kind = document.getElementById("radar-kind");
  const { failed: missing, loaded } = radarLayers[i].dataset;     // an empty map must not read as a dry sky
  kind.textContent = t(missing ? "noDataError" : !loaded ? "noData" : f.kind === "obs" ? "radarObs" : "radarFcst");
  kind.classList.toggle("fcst", !missing && !!loaded && f.kind !== "obs");
  kind.classList.toggle("err", !!missing);
  document.getElementById("radar-fill").style.width = (last ? i / last * 100 : 100) + "%";
}

// The one timer chain: every open/close/step clears it before re-arming, so it
// can never run twice.
function scheduleRadarStep(ms) {
  clearTimeout(radarTimer);
  const last = radarLayers.length - 1;
  radarTimer = last > 0 ? setTimeout(radarStep, ms || (radarIdx === last ? RADAR_HOLD_MS : RADAR_FRAME_MS)) : null;
}
function radarStep() {
  const next = (radarIdx + 1) % radarLayers.length;
  const { failed, loaded } = radarLayers[next].dataset;
  if (!failed && !loaded) { scheduleRadarStep(RADAR_WAIT_MS); return; }
  showRadarFrame(next);
  scheduleRadarStep();
}

function setRadarStatus(key) {
  const el = document.getElementById("radar-status");
  el.textContent = key ? t(key) : "";
  el.classList.toggle("hidden", !key);
  document.getElementById("radar-play").classList.toggle("hidden", !!key);
}

// ✕ sits exactly where 🗾 is, like the quake overlay's (same technique as alignQuakeClose in quake.js).
function alignRadarClose() {
  if (radarOverlay.classList.contains("hidden")) return;
  const tb = document.getElementById("quake-toggle").getBoundingClientRect();
  if (!tb.width) return;                           // not laid out: keep the CSS position
  const btn = document.getElementById("radar-close");
  const r = btn.offsetWidth / 2;
  btn.style.top = Math.max(0, tb.top + tb.height / 2 - r) + "px";
  btn.style.right = Math.max(0, window.innerWidth - (tb.left + tb.width / 2) - r) + "px";
}

// An <img> taken out of the page still finishes its download, and a dozen of them hold
// every connection the browser allows this host: measured with a slow 気象庁, the next
// /api request waited 2–12 s. Without its src the download is cancelled.
function clearRadarMap() {
  const map = document.getElementById("radar-map");
  map.querySelectorAll("img").forEach((img) => img.removeAttribute("src"));
  map.textContent = "";
}

// Stop everything and drop every <img>: a closed radar holds no timers and no images.
function resetRadar() {
  radarSeq++;
  clearTimeout(radarTimer); clearTimeout(radarIdleTimer); clearTimeout(radarResizeTimer);
  radarTimer = radarIdleTimer = radarResizeTimer = null;
  clearRadarMap();
  document.getElementById("radar-stale").classList.add("hidden");
  radarLayers = []; radarData = null; radarIdx = 0; radarBuiltFor = "";
}

async function openRadar() {
  resetRadar();
  const seq = radarSeq;
  radarOverlay.classList.remove("hidden");
  alignRadarClose();
  setRadarStatus("noData");
  radarIdleTimer = setTimeout(closeRadar, RADAR_IDLE_MS);
  const d = await getJson("/api/radar/frames?city=" + encodeURIComponent(cityId || ""), null);
  if (seq !== radarSeq) return;                    // closed (or reopened) while the request was out
  // only a well-formed layer of our own image route ever becomes an <img src>
  const frames = d && Array.isArray(d.frames)
    ? d.frames.filter((f) => f && typeof f.layer === "string" && RADAR_LAYER.test(f.layer)) : [];
  if (!frames.length || typeof d.city !== "string" || !d.city) {
    setRadarStatus("noDataError");
    return;
  }
  radarData = { city: d.city, frames };
  buildRadar();
  const last = frames.length - 1, now = Math.min(Math.max(Number(d.now) || 0, 0), last);
  document.getElementById("radar-now").style.left = (last ? now / last * 100 : 100) + "%";
  // The backend serves a last-good list for a while; say so once it is clearly old.
  // The overlay hides the dashboard clock, so HH:MM alone cannot tell the viewer.
  const newest = Date.parse(frames[now].time);
  document.getElementById("radar-stale").classList.toggle("hidden",
    !(Number.isFinite(newest) && Date.now() - newest > RADAR_STALE_MS));
  setRadarStatus(null);
  showRadarFrame(0);
  scheduleRadarStep();
}

// Drag or tap the time bar to look at one moment; the loop goes on after a while.
const radarBar = document.getElementById("radar-progress");
function seekRadar(e) {
  if (!radarLayers.length) return;
  const r = radarBar.getBoundingClientRect(), last = radarLayers.length - 1;
  const i = Math.round(Math.min(1, Math.max(0, (e.clientX - r.left) / (r.width || 1))) * last);
  if (i !== radarIdx) showRadarFrame(i);
  scheduleRadarStep(RADAR_SEEK_MS);
  clearTimeout(radarIdleTimer);
  radarIdleTimer = setTimeout(closeRadar, RADAR_IDLE_MS);
}
radarBar.addEventListener("pointerdown", (e) => {
  if (radarBar.setPointerCapture) radarBar.setPointerCapture(e.pointerId);   // a finger wanders off a thin bar
  seekRadar(e);
});
radarBar.addEventListener("pointermove", (e) => { if (e.buttons) seekRadar(e); });

function closeRadar() {
  resetRadar();
  radarOverlay.classList.add("hidden");
}

// New viewport (rotation, split screen): re-lay the tiles so the city stays centred
// and the screen stays covered. Debounced — a rotation fires several resizes.
window.addEventListener("resize", () => {
  if (radarOverlay.classList.contains("hidden")) return;
  alignRadarClose();
  clearTimeout(radarResizeTimer);
  radarResizeTimer = setTimeout(() => {
    if (!radarData || radarBuiltFor === window.innerWidth + "x" + window.innerHeight) return;
    const i = radarIdx;
    buildRadar();
    showRadarFrame(i);
  }, 200);
});
