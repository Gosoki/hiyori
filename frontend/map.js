// The quake screen's map: Japan by 地震情報／細分区域, the ~190 areas a 震度速報 names
// (japan.map.json, built by tools/build_map.py from 気象庁's own shapes).
//
// It frames itself on the shaken areas, the epicentre and this tablet's city, inside
// whatever the panels leave free. The whole-country view (🗾 browse) keeps Okinawa in
// an inset, since it trails far off to the southwest.
//
// Built for a tablet that may have no GPU: the coloured map is drawn once per report,
// and what moves lies above it — the wave fronts in a layer of their own, the
// epicentre's pulse as an HTML element the compositor animates by itself.
(function () {
  "use strict";
  // Reads SCALE_CLASS and SCALE_LABEL from core.js, which index.html loads first.
  const NS = "http://www.w3.org/2000/svg";
  const KX = Math.cos(37.5 * Math.PI / 180);         // one plate-carrée for the whole map
  const X = (lon) => (lon - 122) * KX, Y = (lat) => 47 - lat;     // map units: degrees of latitude
  const box = (w, s, e, n) => ({ x0: X(w), y0: Y(n), x1: X(e), y1: Y(s) });
  const WHOLE = box(129.3, 30.8, 146.2, 45.8);       // Kyushu to Hokkaido
  const OKINAWA = box(122.6, 23.9, 131.6, 30.1);     // the inset
  const MIN_SPAN = 4.6;                              // degrees across at the closest: always recognisable as Japan
  const KM_PER_DEG = 111.19;

  let ready = false, state = {};
  let container = null, base = null, marks = null, waves = null, inset = null, insetWrap = null;
  let areas = [];              // [{name, pref, x, y, el, rings, big}]
  let arcs = [];               // [[x, y, …]] in map units
  let lines = {};              // the border meshes: {area, coast, pref} → <path>
  let epi = null, insetEpi = null, home = null;      // HTML markers
  let view = null;             // {u: map units per px, x, y: top-left corner, W, H: px}
  let held = null;             // {session, box, pad}: a takeover's frame only ever widens
  let drawn = "";              // the frame and epicentre the labels were last written for; "" = write them again

  const svgEl = (tag, attrs, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs || {}) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };
  const div = (cls, parent) => {
    const e = document.createElement("div");
    e.className = cls;
    if (parent) parent.appendChild(e);
    return e;
  };

  async function init(containerId) {
    container = document.getElementById(containerId);
    if (!container) return;
    try {
      build(await (await fetch("japan.map.json")).json());
    } catch (_) {
      return;   // map is optional; the info panel still works without it
    }
    ready = true;
    paint(state);
    if (rain) buildRain();
    if (waveOn) startWave();
    if (window.addEventListener) window.addEventListener("resize", () => { if (view) frame(); });
    container.dispatchEvent(new Event("mapready"));    // areaAt() answers from here on
  }

  function build(data) {
    arcs = data.arcs.map((d) => {
      const out = [];
      let x = 0, y = 0;
      for (let i = 0; i < d.length; i += 2) {
        x += d[i]; y += d[i + 1];
        out.push(+X(x / data.grid).toFixed(3), +Y(y / data.grid).toFixed(3));
      }
      return out;
    });
    // who uses each arc: one area = coast, two = a border between them
    const users = arcs.map(() => []);
    data.areas.forEach((a, i) => a.r.forEach((ring) => ring.forEach((id) => users[id < 0 ? ~id : id].push(i))));

    container.innerHTML = "";
    base = svgEl("svg", { class: "qm qm-base" }, container);
    const g = svgEl("g", { id: "qm-land" }, base);
    areas = data.areas.map((a) => ({
      name: a.n, pref: data.prefs[a.p], x: X(a.c[0] / data.grid), y: Y(a.c[1] / data.grid), rings: a.r,
      el: svgEl("path", { class: "area", d: a.r.map((r) => "M" + points(r) + "Z").join("") }, g),
    }));
    // big enough to be told apart on the screen: what makes a frame recognisable
    areas.forEach((a) => {
      const p = ringCoords(a.rings[0]), xs = p.filter((_, i) => !(i % 2)), ys = p.filter((_, i) => i % 2);
      a.big = Math.max(...xs) - Math.min(...xs) + Math.max(...ys) - Math.min(...ys) > 0.45;
    });
    const mesh = { area: "", coast: "", pref: "" };
    users.forEach((u, id) => {
      const kind = u.length < 2 ? "coast" : data.areas[u[0]].p === data.areas[u[1]].p ? "area" : "pref";
      mesh[kind] += "M" + join(arcs[id]);
    });
    lines = {};
    for (const k of ["area", "coast", "pref"]) lines[k] = svgEl("path", { class: "mesh mesh-" + k, d: mesh[k] }, g);
    marks = svgEl("svg", { class: "qm qm-marks" }, container);
    waves = svgEl("svg", { class: "qm qm-waves" }, container);
    svgEl("path", { class: "wave-s" }, waves);
    svgEl("path", { class: "wave-p" }, waves);

    const wrap = insetWrap = div("okinawa-inset", container);
    inset = svgEl("svg", {
      viewBox: [OKINAWA.x0, OKINAWA.y0, OKINAWA.x1 - OKINAWA.x0, OKINAWA.y1 - OKINAWA.y0].map((v) => v.toFixed(3)).join(" "),
    }, wrap);
    svgEl("use", { href: "#qm-land" }, inset);       // the same paths, colours and rain included
    div("okinawa-label", wrap).textContent = "沖縄";
    insetEpi = epicentre(wrap);
    home = div("qm-home hidden", container);
    div("qm-home-dot", home);
    div("qm-home-name", home);
    epi = epicentre(container);
  }

  function epicentre(parent) {
    const e = div("epi hidden", parent);
    div("epi-ring", e);
    const s = svgEl("svg", { viewBox: "0 0 24 24", class: "epi-x" }, e);
    svgEl("path", { class: "epi-edge", d: "M5 5L19 19M5 19L19 5" }, s);
    svgEl("path", { d: "M5 5L19 19M5 19L19 5" }, s);
    return e;
  }

  const join = (a) => {
    let s = a[0] + " " + a[1];
    for (let i = 2; i < a.length; i += 2) s += "L" + a[i] + " " + a[i + 1];
    return s;
  };
  // a ring's coordinates, its arcs joined end to end (each starts where the last one ended)
  function ringCoords(ring) {
    const out = [];
    ring.forEach((id) => {
      const a = arcs[id < 0 ? ~id : id], n = a.length / 2;
      for (let k = 1; k < n; k++) {
        const j = id < 0 ? n - 1 - k : k;
        out.push(a[2 * j], a[2 * j + 1]);
      }
    });
    return out;
  }
  const points = (ring) => join(ringCoords(ring));

  // ---- one report ----------------------------------------------------------
  // s: {areas: [{name, scale}], regions: [{name, scale}] (prefectures, when areas is empty),
  //     hypo, home: {lat, lon, name, show}, whole, session, insets: {top, right, bottom, left} px}
  function paint(s) {
    state = s || {};
    if (!ready) return;
    const byArea = new Map(), byPref = new Map();
    const good = (r) => r && r.scale > 0 && typeof r.name === "string";
    (state.areas || []).filter(good).forEach((r) => byArea.set(r.name, r.scale));
    if (!byArea.size) (state.regions || []).filter(good).forEach((r) => byPref.set(r.name, r.scale));
    areas.forEach((a) => {
      a.scale = (a.name && byArea.get(a.name)) || byPref.get(a.pref) || 0;
      const cls = a.scale ? "area " + (SCALE_CLASS[a.scale] || "i1") : "area";
      if (a.cls !== cls) { a.el.setAttribute("class", a.cls = cls); drawn = ""; }
    });
    frame();
  }

  const located = (h) => !!h && typeof h.latitude === "number" && typeof h.longitude === "number"
    && h.latitude > 20 && h.latitude < 50 && h.longitude > 120 && h.longitude < 156;

  // What the frame has to hold: the areas that felt it most, the epicentre, and this
  // city while the shaking is still on its way here.
  function focus() {
    if (state.whole) return null;
    const hit = areas.filter((a) => a.scale), max = Math.max(0, ...hit.map((a) => a.scale));
    const floor = max >= 50 ? 30 : max >= 40 ? 20 : 10;    // a big quake is felt faintly over half the country
    const framed = hit.filter((a) => a.scale >= floor), pts = framed.map((a) => [a.x, a.y]);
    if (located(state.hypo)) pts.push([X(state.hypo.longitude), Y(state.hypo.latitude)]);
    if (!pts.length) return null;
    if (state.home && state.home.show) pts.push([X(state.home.lon), Y(state.home.lat)]);
    // around a remote island there is only sea: add the nearest land one can recognise
    const [ex, ey] = pts[pts.length - 1], off = (a) => Math.hypot(a.x - ex, a.y - ey);
    const land = areas.filter((a) => a.big).sort((p, q) => off(p) - off(q))[0];
    if (land && !framed.some((a) => a.big) && off(land) > MIN_SPAN / 2) pts.push([land.x, land.y]);
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]), pad = 0.7;
    let b = { x0: Math.min(...xs) - pad, y0: Math.min(...ys) - pad, x1: Math.max(...xs) + pad, y1: Math.max(...ys) + pad };
    if (state.session && held && held.session === state.session) {   // 第N報 after 第N報 must not make the map jump about
      const h = held.box;
      b = { x0: Math.min(b.x0, h.x0), y0: Math.min(b.y0, h.y0), x1: Math.max(b.x1, h.x1), y1: Math.max(b.y1, h.y1) };
    }
    if (!held || held.session !== state.session) held = { session: state.session, pad: {} };
    held.box = b;
    return b;
  }

  // Does the Okinawa inset cover the epicentre or an area that felt it? (Okinawa's own are in it.)
  function underInset() {
    const { offsetLeft: l, offsetTop: t, offsetWidth: w, offsetHeight: h } = insetWrap, m = 16;
    const pts = areas.filter((a) => a.scale).map((a) => [a.x, a.y]);
    if (located(state.hypo)) pts.push([X(state.hypo.longitude), Y(state.hypo.latitude)]);
    return pts.some(([x, y]) => {
      const px = (x - view.x) / view.u, py = (y - view.y) / view.u;
      return !(y > OKINAWA.y0 && x < OKINAWA.x1) && px > l - m && px < l + w + m && py > t - m && py < t + h + m;
    });
  }

  function frame() {
    const W = container.clientWidth, H = container.clientHeight;
    if (!W || !H) return;                              // overlay hidden: framed when it opens
    const f = focus(), b = f || WHOLE, ins = { ...state.insets };
    container.classList.toggle("is-whole", !f);        // the inset belongs to the whole-country view
    if (f && state.session) {                          // the panel's height changes with its text; the frame must not
      for (const k in ins) ins[k] = held.pad[k] = Math.max(ins[k], held.pad[k] || 0);
    }
    // the whole country may run under what lies at its sides, not under a portrait panel
    const left = f && ins.left || 0, top = f && ins.top || 0;
    const fw = Math.max(W * 0.25, W - left - (f && ins.right || 0)), fh = Math.max(H * 0.25, H - top - (ins.bottom || 0));
    const u = Math.max((b.x1 - b.x0) / fw, (b.y1 - b.y0) / fh, f ? MIN_SPAN / Math.min(fw, fh) : 0);
    view = { u, W, H, x: (b.x0 + b.x1) / 2 - (left + fw / 2) * u, y: (b.y0 + b.y1) / 2 - (top + fh / 2) * u };
    if (!f && W > H && underInset()) {                 // 4:3: a quake in Kyushu clear of the Okinawa inset beside it
      view.x = Math.min(view.x, b.x0 - (insetWrap.offsetLeft + insetWrap.offsetWidth + 6) * u);
    }
    const vb = [view.x, view.y, W * u, H * u].map((v) => v.toFixed(4)).join(" ");
    if (vb !== base.getAttribute("viewBox")) {         // an EEW brings a report a second: most change nothing here
      [base, marks, waves].forEach((s) => s.setAttribute("viewBox", vb));
      lines.area.setAttribute("stroke-width", (0.7 * u).toFixed(5));
      lines.coast.setAttribute("stroke-width", (1 * u).toFixed(5));
      lines.pref.setAttribute("stroke-width", (1.7 * u).toFixed(5));
      drawn = "";
    }
    const h = state.hypo, key = vb + (located(h) ? " " + h.longitude + " " + h.latitude : "");
    if (drawn !== key) { label(); drawn = key; }
    placeMarkers();
    drawWave();
  }

  // 震度 written on the areas, strongest first, wherever there is room.
  function label() {
    marks.innerHTML = "";
    const u = view.u, fs = Math.max(12, Math.min(19, Math.min(view.W, view.H) / 52));
    const hit = areas.filter((a) => a.scale).sort((p, q) => q.scale - p.scale);
    const floor = hit.length && hit[0].scale >= 40 ? 30 : 10;
    const placed = [];
    const c = state.home;                              // the city's own marker keeps its place
    if (c && typeof c.lat === "number") {
      const w = 3.6 * fs;
      placed.push({ x: (X(c.lon) - view.x) / u + w / 2 - 8, y: (Y(c.lat) - view.y) / u, w });
    }
    const q = located(state.hypo) ? state.hypo : null;
    const R = Math.max(13, Math.min(25, Math.min(view.W, view.H) * 0.022));    // half the ✕ (.epi-x)
    const ex = q && (X(q.longitude) - view.x) / u, ey = q && (Y(q.latitude) - view.y) / u;
    hit.filter((a) => a.scale >= floor).forEach((a) => {
      const text = SCALE_LABEL[a.scale] || "";
      const w = (text.length > 1 ? 2.15 : 1.45) * fs, h = 1.4 * fs;
      const px = (a.x - view.x) / u;
      let py = (a.y - view.y) / u;
      // the hardest-hit area is often the one under the ✕: its number steps above or below
      if (q && Math.abs(px - ex) < w / 2 + R && Math.abs(py - ey) < h / 2 + R) py = ey + (py > ey ? 1 : -1) * (h / 2 + R);
      if (!text || px < 0 || py < 0 || px > view.W || py > view.H) return;
      if (placed.some((p) => Math.abs(p.x - px) < (p.w + w) / 2 + 1 && Math.abs(p.y - py) < h + 1)) return;
      placed.push({ x: px, y: py, w });
      const g = svgEl("g", { class: "qm-label " + (SCALE_CLASS[a.scale] || "i1") }, marks);
      const y = view.y + py * u;
      svgEl("rect", { x: (a.x - w * u / 2).toFixed(4), y: (y - h * u / 2).toFixed(4), width: (w * u).toFixed(4),
        height: (h * u).toFixed(4), rx: (0.3 * fs * u).toFixed(4), "stroke-width": (1.5 * u).toFixed(5) }, g);
      svgEl("text", { x: a.x.toFixed(4), y: (y + 0.36 * fs * u).toFixed(4), "font-size": (fs * u).toFixed(5) }, g).textContent = text;
    });
  }

  function placeMarkers() {
    const h = located(state.hypo) ? state.hypo : null;
    const at = (el, lon, lat, m) => {
      const x = (X(lon) - view.x) / view.u, y = (Y(lat) - view.y) / view.u;
      const inside = x >= 0 && y >= 0 && x <= view.W && y <= view.H;
      el.style.left = Math.max(m, Math.min(view.W - m, x)).toFixed(1) + "px";   // just off the frame: pinned to its edge
      el.style.top = Math.max(m, Math.min(view.H - m, y)).toFixed(1) + "px";
      return inside;
    };
    // the whole-country view shows the southwest only in its inset
    const south = !!h && container.classList.contains("is-whole")
      && Y(h.latitude) > OKINAWA.y0 && X(h.longitude) < OKINAWA.x1;
    epi.classList.toggle("hidden", !h || south);
    insetEpi.classList.toggle("hidden", !south);
    if (h && !south) at(epi, h.longitude, h.latitude, 26);
    if (south) {
      const pc = (v, a, b) => Math.max(6, Math.min(94, (v - a) / (b - a) * 100)).toFixed(1) + "%";
      insetEpi.style.left = pc(X(h.longitude), OKINAWA.x0, OKINAWA.x1);
      insetEpi.style.top = pc(Y(h.latitude), OKINAWA.y0, OKINAWA.y1);
    }
    const c = state.home;
    const seen = !!c && typeof c.lat === "number" && typeof c.lon === "number" && at(home, c.lon, c.lat, 0);
    home.classList.toggle("hidden", !seen);
    if (seen) home.children[1].textContent = c.name || "";
  }

  // The 細分区域 a place lies in ("" at sea or before the map has loaded).
  let askedAt = null;          // the last answer: the same city is asked for with every report
  function areaAt(lat, lon) {
    if (askedAt && askedAt.lat === lat && askedAt.lon === lon) return askedAt.name;
    const x = X(lon), y = Y(lat);
    const inside = (ring) => {
      const p = ringCoords(ring);
      let hit = false;
      for (let i = 0, j = p.length - 2; i < p.length; j = i, i += 2) {
        if ((p[i + 1] > y) !== (p[j + 1] > y) && x < (p[j] - p[i]) * (y - p[i + 1]) / (p[j + 1] - p[i + 1]) + p[i]) hit = !hit;
      }
      return hit;
    };
    const a = areas.find((it) => it.name && it.rings.filter(inside).length % 2);
    if (!ready) return "";
    askedAt = { lat, lon, name: a ? a.name : "" };
    return askedAt.name;
  }

  // ---- P and S wave fronts -------------------------------------------------
  // w: {lat, lon, km[], p[], s[], started}; `started` is the quake's origin on the clock
  // of performance.now(). null takes them off.
  const WAVE_MS = 400;           // ~3 px a step: reads as motion, and costs a tablet little
  let waveOn = null, waveTimer = null;
  function setWave(w) {
    waveOn = w && [w.km, w.p, w.s].every(Array.isArray) && located({ latitude: w.lat, longitude: w.lon }) ? w : null;
    if (ready) startWave();
  }
  function startWave() {
    clearInterval(waveTimer);
    waveTimer = waveOn ? setInterval(drawWave, WAVE_MS) : null;
    drawWave();
  }

  // How far a front has come after t seconds: the travel-time table read backwards.
  // -1 before it reaches the surface, null once it has left the table.
  function reach(times, km, t) {
    if (!(t >= times[0])) return -1;
    for (let i = 1; i < times.length; i++) {
      if (t < times[i]) return km[i - 1] + (km[i] - km[i - 1]) * (t - times[i - 1]) / (times[i] - times[i - 1]);
    }
    return null;
  }

  function circle(lat, lon, km) {
    const r = km / KM_PER_DEG * Math.PI / 180, a = lat * Math.PI / 180;
    let d = "";
    for (let i = 0; i < 72; i++) {
      const z = i * Math.PI / 36;
      const b = Math.asin(Math.sin(a) * Math.cos(r) + Math.cos(a) * Math.sin(r) * Math.cos(z));
      const l = Math.atan2(Math.sin(z) * Math.sin(r) * Math.cos(a), Math.cos(r) - Math.sin(a) * Math.sin(b));
      d += (i ? "L" : "M") + X(lon + l * 180 / Math.PI).toFixed(3) + " " + Y(b * 180 / Math.PI).toFixed(3);
    }
    return d + "Z";
  }

  function drawWave() {
    if (!ready || !view) return;
    const [s, p] = waves.children;
    const t = waveOn ? (performance.now() - waveOn.started) / 1000 : -1;
    const far = [];
    [[s, "s", 3], [p, "p", 2]].forEach(([el, k, px]) => {
      const km = waveOn ? reach(waveOn[k], waveOn.km, t) : -1;
      if (km === null) far.push(k);
      el.setAttribute("d", km > 0 ? circle(waveOn.lat, waveOn.lon, km) : "");
      el.setAttribute("stroke-width", (px * view.u).toFixed(5));
    });
    if (far.length === 2) { waveOn = null; clearInterval(waveTimer); waveTimer = null; }   // both have left the country
  }

  // ---- rain outlook ------------------------------------------------------
  // The backend reprojects JMA's tiles onto a plain lon/lat grid over rain.box, so one
  // image per frame maps linearly onto this map. It lies over the 震度 fills and under
  // the borders (JMA's drizzle colour is near-white); the inset repeats it by itself.
  let rain = null, rainIdx = 0, rainRoot = null;
  // Frames load one at a time (loadRain): all at once would hold the browser's few
  // connections to this host for as long as JMA is slow, and the quake screen's own
  // requests would queue behind them.
  let rainLoads = [];   // per frame, once asked: Promise settled when its image has
  let rainWaits = [];   // asked before the map was built: resolvers, run once it is

  function buildRain() {
    removeRain();
    const [w, s, e, n] = rain.box, b = box(w, s, e, n);
    rainRoot = svgEl("g", { class: "rain" });
    rain.frames.forEach((f, i) => {
      const img = svgEl("image", { x: b.x0.toFixed(4), y: b.y0.toFixed(4), width: (b.x1 - b.x0).toFixed(4),
        height: (b.y1 - b.y0).toFixed(4), preserveAspectRatio: "none" }, rainRoot);
      img._src = f.image;   // set as href by loadRain
      img.style.display = i === rainIdx ? "" : "none";
    });
    lines.area.parentNode.insertBefore(rainRoot, lines.area);
    rainWaits.forEach((done, i) => { if (done) frameLoad(i).then(done); });
    rainWaits = [];
  }

  function removeRain() {
    if (!rainRoot) return;
    // dropping the href cancels an image still queued; detaching alone leaves it loading
    [...rainRoot.children].forEach((img) => img.removeAttribute("href"));
    if (rainRoot.parentNode) rainRoot.parentNode.removeChild(rainRoot);
    rainRoot = null;
  }

  // Set frame i's href; settles once it has fired load or error (a failed image hides
  // itself rather than show a broken one).
  function frameLoad(i) {
    const img = rainRoot && rainRoot.children[i];
    if (!img) return Promise.resolve();
    return new Promise((resolve) => {
      img.onload = () => resolve();
      img.onerror = () => { img.style.visibility = "hidden"; resolve(); };
      img.setAttribute("href", img._src);
    });
  }

  // frames: [{image, ...}], each image covering box = [lon W, lat S, lon E, lat N].
  // Replaces any rain already laid; before the map has loaded it waits for init().
  // No image is fetched until its frame is asked for with loadRain.
  function setRain(frames, bounds) {
    rain = { frames: frames.slice(), box: bounds.slice() };
    rainIdx = 0;
    rainLoads = [];
    rainWaits = [];
    if (ready) buildRain();
  }

  // Fetch frame i's image (once); the Promise settles when it has loaded or failed.
  function loadRain(i) {
    if (!rain || !(i >= 0 && i < rain.frames.length)) return Promise.resolve();
    if (!rainLoads[i]) rainLoads[i] = ready ? frameLoad(i) : new Promise((r) => { rainWaits[i] = r; });
    return rainLoads[i];
  }

  function showRain(i) {
    rainIdx = i;
    if (rainRoot) [...rainRoot.children].forEach((img, k) => { img.style.display = k === i ? "" : "none"; });
  }

  function clearRain() {
    rain = null;
    rainIdx = 0;
    rainLoads = [];
    rainWaits = [];
    removeRain();
  }

  window.QuakeMap = { init, paint, areaAt, setWave, setRain, loadRain, showRain, clearRain };
})();
