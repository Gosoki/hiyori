"use strict";

// Every picture on the dashboard, drawn here instead of borrowed from the OS emoji
// font: that one looks different on each tablet, has no "cloudy night", and puts a
// photo-blue square where a quiet monochrome mark belongs. Flat shapes, no gradients
// or filters — static, cheap to raster, colours from style.css (--wx-*).

// ---- weather ---------------------------------------------------------------
// wxIcon(spec) draws the specs backend/weather.py writes:
//   "sun"        one kind
//   "sun+cloud"  A 時々/一時 B — one picture, the first kind dominant
//   "sun>rain"   A 後 B — two pictures with an arrow, the way 気象庁 draws it
const WX_CLOUD = "M17.5 48a11 11 0 0 1-1-22 15 15 0 0 1 28.7-3.4A12.8 12.8 0 0 1 46 48Z";

const wxAt = (x, y, k, inner) => `<g transform="translate(${x} ${y}) scale(${k})">${inner}</g>`;
function wxSun(cx, cy, r) {
  let rays = "";
  for (let i = 0; i < 8; i++) {
    const a = i * Math.PI / 4, p = (d) => `${(cx + Math.cos(a) * d).toFixed(1)} ${(cy + Math.sin(a) * d).toFixed(1)}`;
    rays += `M${p(r * 1.42)}L${p(r * 1.86)}`;
  }
  return `<path class="wx-ray" stroke-width="${(r * 0.3).toFixed(1)}" d="${rays}"/><circle class="wx-sun" cx="${cx}" cy="${cy}" r="${r}"/>`;
}
const wxMoon = (x, y, k) => wxAt(x, y, k, `<path class="wx-moon" d="M23 4A20 20 0 1 0 44 32 16.5 16.5 0 0 1 23 4Z"/>`);
const wxCloud = (x, y, k, dark) => wxAt(x, y, k, `<path class="wx-cloud${dark ? " dark" : ""}" d="${WX_CLOUD}"/>`);
// falling things hang under the cloud at the given x positions
const wxDrops = (xs, len, w) => `<path class="wx-drop" stroke-width="${w}" d="${
  xs.map((x, i) => { const y = 47 + (i % 2) * 3; return `M${x} ${y}l${(-len * 0.32).toFixed(1)} ${len}`; }).join("")}"/>`;
const wxFlake = (x, y, r) => `<path class="wx-flake" d="${[0, 1, 2].map((i) => {
  const a = i * Math.PI / 3 + Math.PI / 6, dx = (Math.cos(a) * r).toFixed(1), dy = (Math.sin(a) * r).toFixed(1);
  return `M${(x - dx).toFixed(1)} ${(y - dy).toFixed(1)}L${(x + +dx).toFixed(1)} ${(y + +dy).toFixed(1)}`;
}).join("")}"/>`;
const wxBolt = `<path class="wx-bolt" d="M35 37 24.5 51.5h7L27.5 62 41 46.5h-7.6L38.5 37Z"/>`;

const WX_FALL = {
  light: wxDrops([25, 38], 9, 3.6),
  rain: wxDrops([20, 31, 42], 10, 3.8),
  heavy: wxDrops([15, 24.5, 34, 43.5], 13, 4.2),
  storm: wxDrops([22, 32, 42], 11, 4) + `<path class="wx-wind" d="M4 52h11M2 58.5h10"/>`,
  snow: wxFlake(20, 54, 5) + wxFlake(32, 58, 5) + wxFlake(44, 54, 5),
  lightsnow: wxFlake(24, 55, 5) + wxFlake(39, 56, 5),
  blizzard: wxFlake(24, 54, 5) + wxFlake(41, 56, 5) + `<path class="wx-wind" d="M4 52h11M2 58.5h10"/>`,
  sleet: wxDrops([22], 10, 3.8) + wxFlake(39, 55, 5.5),
  thunder: wxBolt + wxDrops([19, 47], 9, 3.6),
};
const WX_FOG = `<path class="wx-fog" d="M10 20h34M18 30h38M8 40h36M20 50h32"/>`;

// One kind on its own, or as the dominant half of A+B: `sky` is the sun or moon to
// show behind the cloud, `light` says the fall is only occasional.
function wxOne(kind, sky, light) {
  const behind = sky === "sun" ? wxSun(43, 17, 8.5) : sky === "moon" ? wxMoon(31, -3, 0.72) : "";
  if (kind === "sun") return wxSun(32, 32, 14);
  if (kind === "moon") return wxMoon(3, 5, 1.08);
  if (kind === "fog") return WX_FOG;
  if (kind === "cloud") return behind + (sky ? wxCloud(1, 11, 0.98) : wxCloud(0, 2, 1.04));
  if (!WX_FALL[kind]) return "";
  const fall = light ? { rain: "light", snow: "lightsnow" }[kind] || kind : kind;
  return behind + wxCloud(2, sky ? 1 : -4, 0.94, !light) + WX_FALL[fall];
}

function wxPair(a, b) {
  const sky = [a, b].find((k) => k === "sun" || k === "moon");
  if (sky) {
    const other = a === sky ? b : a;
    // 晴時々曇: a big sun with a small cloud; 曇時々晴: the cloud in front
    if (other === "cloud" && a === sky) {
      return (sky === "sun" ? wxSun(27, 27, 12.5) : wxMoon(3, 1, 0.8)) + wxCloud(24, 27, 0.66);
    }
    return wxOne(other, sky, a === sky);
  }
  if (a === "cloud") return wxOne(b, "", true);
  if (b === "cloud") return wxOne(a, "", false);
  return wxOne("sleet", "", false);              // rain and snow, either way round
}

function wxIcon(spec) {
  const one = (s) => { const [a, b] = s.split("+"); return b ? wxPair(a, b) : wxOne(a); };
  const [a, b] = String(spec || "").split(">");
  const left = one(a), right = b ? one(b) : "";
  if (!left) return "";                          // unknown code: no picture rather than a wrong one
  if (!right) return `<svg class="wx" viewBox="0 0 64 64" aria-hidden="true">${left}</svg>`;
  return `<svg class="wx wx-then" viewBox="0 0 122 64" aria-hidden="true">${wxAt(0, 6, 0.82, left)}` +
    `<path class="wx-arrow" d="M57 24l8 8-8 8"/>${wxAt(70, 6, 0.82, right)}</svg>`;
}

// ---- interface -------------------------------------------------------------
const UI_ICON = {
  // the four main islands, simplified from the quake map's own data
  japan: `<path fill="currentColor" d="M5.2 52.2L7.3 55.2L8.4 58.6L7.7 59.6L10.1 61.5L12.6 59.8L13.4 56L15 53.3L16 54.4L17.7 54.6L18.8 51.9L20 51.5L21.4 52.5L23.5 49.7L26.6 51.7L30.4 47.2L34.2 47.1L35.2 45.6L36.1 47.1L37.5 44.3L39.2 45.9L41.3 44.7L41.7 43.1L43 42.4L42 40.1L43.3 37.1L43.2 32.5L45.2 32.2L45.2 30.2L46.8 27.2L44.8 22.2L44.7 19L42.5 18.3L41.7 19.7L40.3 19.7L40.1 21.5L38.7 22.5L39.1 24.5L38.2 24.9L39.4 26.3L38.4 29.6L34.7 35.1L30.8 37.4L31.7 34.6L29.1 35.1L28.7 37.8L25.9 42.2L24.4 41.4L16 42.8L13.3 45.7L10.1 47.2L10.1 48.7L5.7 50.8ZM38.5 16L39.6 17.4L39.3 19.5L40.3 20L41.8 18.6L43.9 18.3L42.6 16.3L45 15.1L50.2 17.9L52.5 14L55.8 13.7L58.8 11.4L57.1 11.3L56.4 10L57 7.3L53.8 8.8L49.9 6.7L45.6 2.6L44.2 4L44.9 6.7L43.4 10.1L43.7 11.6L40.5 11.3L40.7 12.9L38.8 14.1Z"/>`,
  link: `<path class="ui-line" d="M27 37l10-10M23 29l-7 7a9 9 0 0 0 12.700 12.700l7-7M41 35l7-7a9 9 0 0 0-12.700-12.700l-7 7"/>`,
  warn: `<path fill="currentColor" fill-rule="evenodd" d="M28.500 9.500a4 4 0 0 1 7 0l23 41a4 4 0 0 1-3.500 6H9a4 4 0 0 1-3.500-6ZM29 24v15h6V24ZM32 43.500a3.700 3.700 0 1 0 0 7.400 3.700 3.700 0 0 0 0-7.400Z"/>`,
  umbrella: `<path class="ui-line" d="M8 33a24 24 0 0 1 48 0ZM32 33v17a6 6 0 0 1-12 0M32 5v4"/>`,
  drop: `<path fill="currentColor" d="M32 6c10 13 16 22 16 31a16 16 0 0 1-32 0c0-9 6-18 16-31Z"/>`,
};
function uiIcon(name) {
  return `<svg class="ui-icon" viewBox="0 0 64 64" aria-hidden="true">${UI_ICON[name] || ""}</svg>`;
}
