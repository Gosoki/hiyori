// map.js against the real japan.map.json, with a lightweight DOM stub — jsdom's real
// SVG DOM is far too slow for 191 areas of path data, and has no layout to measure.
//
// What matters: every area a report names is found and coloured, a report without
// areas still colours its prefectures, the frame holds what it has to and does not
// jump about, and what moves never redraws the map underneath.
import test, { beforeEach } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const FE = path.join(HERE, "..", "..", "frontend");
const read = (f) => fs.readFileSync(path.join(FE, f), "utf8");
const DATA = JSON.parse(read("japan.map.json"));

let writes = 0;               // attribute writes on the base map, to see that nothing redraws it
function El(tag) {
  const cls = new Set();
  return {
    tagName: tag, children: [], attrs: {}, style: {}, parentNode: null, textContent: "",
    clientWidth: 0, clientHeight: 0, offsetLeft: 0, offsetWidth: 0, fired: [],
    dispatchEvent(e) { this.fired.push(e.type); },
    setAttribute(k, v) {
      writes++;
      this.attrs[k] = String(v);
      if (k === "class") this.className = v;
    },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    appendChild(c) { this.children.push(c); c.parentNode = this; return c; },
    insertBefore(c, ref) { this.children.splice(this.children.indexOf(ref), 0, c); c.parentNode = this; return c; },
    removeChild(c) { this.children = this.children.filter((x) => x !== c); c.parentNode = null; return c; },
    set innerHTML(_v) { this.children = []; },
    set className(v) { cls.clear(); String(v).split(/\s+/).filter(Boolean).forEach((c) => cls.add(c)); },
    get className() { return [...cls].join(" "); },
    classList: {
      contains: (c) => cls.has(c),
      toggle: (c, on = !cls.has(c)) => { on ? cls.add(c) : cls.delete(c); return on; },
    },
  };
}

let now = 0, timers = [];
function load(W = 1536, H = 864) {
  const container = El("div");
  container.clientWidth = W; container.clientHeight = H;
  global.window = {};
  global.document = {
    getElementById: (id) => (id === "quake-map" ? container : null),
    createElementNS: (_ns, tag) => El(tag),
    createElement: (tag) => El(tag),
  };
  global.fetch = async (u) => ({ json: async () => JSON.parse(read(u)) });
  global.performance = { now: () => now };
  timers = [];
  global.setInterval = (fn, ms) => { timers.push({ fn, ms, live: true }); return timers.length; };
  global.clearInterval = (id) => { if (timers[id - 1]) timers[id - 1].live = false; };
  // map.js reads these from core.js. Lift the real declarations out rather than restate
  // them here: this fails loudly if core.js ever drops one.
  const decls = ["SCALE_CLASS", "SCALE_LABEL"].map((n) => {
    const m = read("core.js").match(new RegExp(`^const ${n} = .*$`, "m"));
    assert.ok(m, `core.js no longer declares ${n}`);
    return m[0].replace("const", "var");
  });
  // eslint-disable-next-line no-eval
  (0, eval)(decls.join("\n") + "\n" + read("map.js"));
  return { container, map: global.window.QuakeMap };
}

let map, container, base, marks, waves, inset, home, epi;
const parts = (c) => {
  container = c;
  [base, marks, waves, inset, home, epi] = c.children;
};
async function fresh(W, H) {
  const l = load(W, H);
  map = l.map;
  await map.init("quake-map");
  parts(l.container);
}
beforeEach(async () => { now = 0; await fresh(); });

const land = () => base.children[0];
const shapes = () => land().children.filter((p) => p.classList.contains("area"));
const colour = (name) => shapes()[DATA.areas.findIndex((a) => a.n === name)].className;
const coloured = () => shapes().filter((p) => p.className !== "area").length;
const vb = (svg = base) => svg.getAttribute("viewBox").split(" ").map(Number);
const labels = () => marks.children.map((g) => g.children[1].textContent);
const px = (el) => [parseFloat(el.style.left), parseFloat(el.style.top)];
const hidden = (el) => el.classList.contains("hidden");
const insetEpi = () => inset.children.at(-1);
// where a place falls on the screen, by the frame alone
const at = (lat, lon) => {
  const [x, y, w] = vb(), u = w / container.clientWidth;
  return [((lon - 122) * Math.cos(37.5 * Math.PI / 180) - x) / u, (47 - lat - y) / u];
};
const near = (a, b, tol = 1) => assert.ok(Math.abs(a[0] - b[0]) < tol && Math.abs(a[1] - b[1]) < tol, `${a} is not ${b}`);
const TOKYO = { lat: 35.69, lon: 139.69 };
const IBARAKI = { latitude: 36.1, longitude: 140.0 };

// ---- the map itself --------------------------------------------------------
test("builds every area and the borders once from the real map file", () => {
  assert.equal(shapes().length, DATA.areas.length);
  assert.ok(shapes().every((p) => /^M[-\d. L MZ]+Z$/.test(p.getAttribute("d"))), "a broken outline");
  const lines = land().children.filter((p) => p.classList.contains("mesh"));
  assert.deepEqual(lines.map((p) => p.className), ["mesh mesh-area", "mesh mesh-coast", "mesh mesh-pref"]);
  assert.ok(lines.every((p) => p.getAttribute("d").startsWith("M")));
  assert.equal(inset.children[0].children[0].getAttribute("href"), "#qm-land", "the inset must reuse the paths, not copy them");
  // the copies <use> makes have no ancestors: a rule that names one leaves Okinawa black
  const css = read("style.css");
  for (const c of ["", ".i1", ".i4", ".i7"]) assert.match(css, new RegExp(`(^|[}\\s])\\.area${c.replace(".", "\\.")} \\{ fill:`), c);
  assert.doesNotMatch(css, /[^}\s] \.area[ .]/);
});

test("the label anchor of every area lies inside it", () => {
  DATA.areas.filter((a) => a.n).forEach((a) => {
    assert.equal(map.areaAt(a.c[1] / DATA.grid, a.c[0] / DATA.grid), a.n);
  });
});

test("a missing map file leaves a map that does nothing", async () => {
  const l = load();
  global.fetch = async () => { throw new Error("offline"); };
  await l.map.init("quake-map");
  l.map.paint({ areas: [{ name: "石狩地方北部", scale: 40 }] });
  l.map.setWave(null);
  l.map.setRain([], BOX);
  l.map.clearRain();
  assert.equal(l.map.areaAt(TOKYO.lat, TOKYO.lon), "");
  assert.equal(l.container.children.length, 0);
});

// ---- colours ---------------------------------------------------------------
test("a report colours exactly the areas it names", () => {
  map.paint({ areas: [{ name: "茨城県南部", scale: 50 }, { name: "東京都２３区", scale: 30 }], hypo: IBARAKI,
              regions: [{ name: "茨城県", scale: 50 }, { name: "東京都", scale: 30 }] });
  assert.equal(colour("茨城県南部"), "area i5s");
  assert.equal(colour("東京都２３区"), "area i3");
  assert.equal(coloured(), 2, "the prefecture colour spilled over its other areas");
});

test("a report without areas falls back to whole prefectures", () => {
  map.paint({ areas: [], regions: [{ name: "茨城県", scale: 40 }], hypo: IBARAKI });
  assert.equal(colour("茨城県北部"), "area i4");
  assert.equal(colour("茨城県南部"), "area i4");
  assert.equal(coloured(), 2);
});

test("the next report takes the last one's colours off", () => {
  map.paint({ areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI });
  map.paint({ areas: [{ name: "茨城県北部", scale: 30 }], hypo: IBARAKI });
  assert.equal(colour("茨城県南部"), "area");
  assert.equal(coloured(), 1);
});

test("malformed rows are survivable", () => {
  map.paint({ areas: [null, { name: "不明", scale: 70 }, { name: "", scale: 10 }, { name: "茨城県南部", scale: -1 }, { name: 5, scale: 40 }],
              hypo: {}, home: null });
  assert.equal(coloured(), 0, "an unnamed row coloured the unnamed islands");
  map.paint({ areas: null, regions: undefined, hypo: null });
  map.paint(undefined);
  map.paint({ hypo: { latitude: -200, longitude: -200 } });
  assert.ok(hidden(epi) && hidden(insetEpi()), "coordinates outside Japan must hide the marker");
  assert.ok(!base.getAttribute("viewBox").includes("NaN"));
});

// ---- the frame -------------------------------------------------------------
test("the frame closes in on the quake and leaves the panel's side clear", () => {
  map.paint({ whole: true });
  const [, , wide] = vb();
  map.paint({ areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI, insets: { right: 500 } });
  assert.ok(vb()[2] < wide / 2, "not zoomed in");
  const [x, y] = px(epi);
  near([x, y], at(IBARAKI.latitude, IBARAKI.longitude));
  assert.ok(x > 100 && x < 1036 - 100, `epicentre at ${x}, under the panel`);
  assert.ok(!container.classList.contains("is-whole"));
});

test("on a 4:3 screen the whole country makes way for a quake the Okinawa inset would cover", () => {
  container.clientWidth = 1024; container.clientHeight = 768;
  Object.assign(inset, { offsetLeft: 12, offsetTop: 548, offsetWidth: 208, offsetHeight: 208 });
  const amakusa = { whole: true, areas: [{ name: "熊本県天草・芦北", scale: 40 }], hypo: { latitude: 32.3, longitude: 129.9 } };
  map.paint(amakusa);
  assert.ok(px(epi)[0] > 220, "天草灘 lies under the inset");
  assert.ok(at(43.3, 145.6)[0] < 1024, "根室 fell off the other side");
  // …and only for that: moved over, the sea off 福島 would be under the panel (712 px on)
  map.paint({ whole: true, areas: [{ name: "福島県浜通り", scale: 40 }], hypo: { latitude: 37.2, longitude: 141.9 } });
  assert.ok(px(epi)[0] < 712 - 20, `福島県沖 at ${px(epi)[0]}, under the panel`);
  map.paint({ whole: true, hypo: { latitude: 26.2, longitude: 127.7 } });
  assert.ok(Math.abs(at(38.3, 137.75)[0] - 512) < 2, "an Okinawa quake is in the inset itself");
  container.clientWidth = 1536; container.clientHeight = 864;
  inset.offsetTop = 644;
  map.paint(amakusa);
  assert.ok(Math.abs(at(38.3, 137.75)[0] - 768) < 2, "there is room here: centred");
});

test("in portrait the panel growing and shrinking does not zoom the map in and out", () => {
  container.clientWidth = 800; container.clientHeight = 1280;
  const s = { areas: [{ name: "石川県能登", scale: 50 }], hypo: { latitude: 37.5, longitude: 137.2 }, session: 1 };
  map.paint({ ...s, insets: { bottom: 460, top: 0 } });
  const first = base.getAttribute("viewBox");
  map.paint({ ...s, insets: { bottom: 400, top: 0 } });
  assert.equal(base.getAttribute("viewBox"), first);
  map.paint({ ...s, session: 2, insets: { bottom: 400, top: 0 } });
  assert.notEqual(base.getAttribute("viewBox"), first, "the next takeover starts afresh");
});

test("a quake among remote islands is framed with land one can recognise", () => {
  const seen = () => { const [x, y] = at(35.2, 140.1); return x > 0 && x < 1536 && y > 0 && y < 864; };     // 房総
  map.paint({ areas: [{ name: "小笠原", scale: 40 }], hypo: { latitude: 27.0, longitude: 142.4 } });
  assert.ok(seen());
  map.paint({ areas: [{ name: "小笠原", scale: 40 }, { name: "東京都２３区", scale: 10 }], hypo: { latitude: 27.0, longitude: 142.4 } });
  assert.ok(seen(), "an area that felt it too faintly to be framed does not count as land in sight");
  const label = marks.children[0].children[1];
  const [lx] = [(Number(label.getAttribute("x")) - vb()[0]) / (vb()[2] / 1536)];
  assert.ok(Math.abs(lx - px(epi)[0]) < 60, "小笠原's 震度 belongs on 父島, not on 硫黄島");
  map.paint({ areas: [{ name: "沖縄県与那国島", scale: 40 }], hypo: { latitude: 24.4, longitude: 123.0 } });
  assert.ok(vb()[3] < 5, "石垣島 and 西表島 are in sight already");
});

test("in portrait the whole country stays clear of the panel below it", () => {
  container.clientWidth = 800; container.clientHeight = 1280;
  map.paint({ whole: true, insets: { bottom: 334, top: 360 } });
  const [, kagoshima] = at(31.1, 130.6), [, wakkanai] = at(45.4, 141.7);
  assert.ok(kagoshima < 1280 - 334 && wakkanai > 0, `${wakkanai}–${kagoshima}`);
});

test("one small quake is not zoomed in past recognition", () => {
  map.paint({ areas: [{ name: "茨城県南部", scale: 10 }], hypo: IBARAKI });
  const [, , w, h] = vb();
  assert.ok(Math.min(w, h) >= 4.6 - 1e-3, `only ${Math.min(w, h)}° across`);
});

test("this city is in the frame only when asked for", () => {
  const city = { lat: 33.59, lon: 130.4, name: "福岡" };
  const s = { areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI };
  map.paint({ ...s, home: { ...city, show: false } });
  assert.ok(hidden(home));
  map.paint({ ...s, home: { ...city, show: true } });
  assert.ok(!hidden(home));
  assert.equal(home.children[1].textContent, "福岡");
  near(px(home), at(city.lat, city.lon));
});

test("within one takeover the frame only widens, and the next one starts afresh", () => {
  const wide = { areas: [{ name: "茨城県南部", scale: 40 }, { name: "石狩地方南部", scale: 40 }], hypo: IBARAKI };
  const tight = { areas: [{ name: "茨城県南部", scale: 40 }], hypo: IBARAKI };
  map.paint({ ...wide, session: 1 });
  const first = base.getAttribute("viewBox");
  map.paint({ ...tight, session: 1 });
  assert.equal(base.getAttribute("viewBox"), first, "a revised report made the map jump");
  map.paint({ ...tight, session: 2 });
  assert.ok(vb()[2] < Number(first.split(" ")[2]) * 0.7);
});

test("the whole-country view keeps an Okinawa quake in its inset", () => {
  const naha = { latitude: 26.2, longitude: 127.7 };
  map.paint({ areas: [{ name: "沖縄県本島中南部", scale: 40 }], hypo: naha, whole: true });
  assert.ok(container.classList.contains("is-whole"));
  assert.ok(hidden(epi) && !hidden(insetEpi()));
  assert.ok(px(insetEpi()).every((v) => v > 0 && v < 100));
  map.paint({ areas: [{ name: "沖縄県本島中南部", scale: 40 }], hypo: naha });     // zoomed in: the real place
  assert.ok(!container.classList.contains("is-whole"));
  assert.ok(!hidden(epi) && hidden(insetEpi()));
  near(px(epi), at(naha.latitude, naha.longitude));
});

test("an epicentre beyond the frame is pinned to its edge, not lost", () => {
  map.paint({ hypo: { latitude: 21.5, longitude: 150 }, whole: true });
  const [x, y] = px(epi);
  assert.ok(!hidden(epi));
  assert.ok(x >= 0 && x <= 1536 && y >= 0 && y <= 864, `${x},${y}`);
});

test("a hidden overlay (no size) is framed once it has one", async () => {
  await fresh(0, 0);
  map.paint({ areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI });
  assert.equal(base.getAttribute("viewBox"), null);
  container.clientWidth = 1024; container.clientHeight = 768;
  map.paint({ areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI });
  assert.equal(vb().length, 4);
});

// ---- labels ----------------------------------------------------------------
test("areas carry their 震度, strongest first, never on top of each other", () => {
  const areas = DATA.areas.filter((a) => a.n).map((a, i) => ({ name: a.n, scale: [30, 40, 45][i % 3] }));
  for (const [W, H] of [[1536, 864], [1024, 768], [800, 1280]]) {
    container.clientWidth = W; container.clientHeight = H;
    map.paint({ areas, whole: true });
    const u = vb()[2] / W;
    const rects = marks.children.map((g) => ["x", "y", "width", "height"].map((k) => Number(g.children[0].getAttribute(k)) / u));
    assert.ok(rects.length > 15, `only ${rects.length} labels at ${W}x${H}`);
    rects.forEach((a, i) => rects.slice(i + 1).forEach((b) => {
      assert.ok(a[0] + a[2] <= b[0] || b[0] + b[2] <= a[0] || a[1] + a[3] <= b[1] || b[1] + b[3] <= a[1], "two labels overlap");
    }));
    assert.equal(labels()[0], "5弱");
  }
});

test("the ✕ never covers the 震度 of the area it lies in", () => {
  const a = DATA.areas.find((x) => x.n === "茨城県南部");
  for (const d of [-0.1, 0, 0.1]) {
    map.paint({ areas: [{ name: a.n, scale: 50 }], hypo: { latitude: a.c[1] / DATA.grid + d, longitude: a.c[0] / DATA.grid } });
    assert.deepEqual(labels(), ["5強"]);
    const u = vb()[2] / 1536, r = marks.children[0].children[0];
    const top = (Number(r.getAttribute("y")) - vb()[1]) / u, bottom = top + Number(r.getAttribute("height")) / u;
    const y = px(epi)[1];
    assert.ok(bottom <= y - 16 || top >= y + 16, `label ${top}–${bottom}, ✕ at ${y}`);
  }
});

test("an identical report writes nothing to the map again", () => {
  const s = { areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI, session: 1 };
  map.paint(s);
  const kept = marks.children[0];
  writes = 0;
  map.paint({ ...s, areas: [...s.areas] });
  assert.equal(marks.children[0], kept, "labels were rebuilt");
  assert.ok(writes <= 4, `${writes} attribute writes for a report that changed nothing`);   // the idle wave paths
});

// ---- which area is this ----------------------------------------------------
test("areaAt names the 細分区域 of each of the dashboard's cities", () => {
  assert.equal(map.areaAt(TOKYO.lat, TOKYO.lon), "東京都２３区");
  assert.equal(map.areaAt(43.06, 141.35), "石狩地方中部");
  assert.equal(map.areaAt(34.69, 135.5), "大阪府北部");
  assert.equal(map.areaAt(26.21, 127.68), "沖縄県本島中南部");
  assert.equal(map.areaAt(30, 145), "", "open sea");
});

// ---- waves -----------------------------------------------------------------
const WAVE = { lat: 36.1, lon: 140.0, km: [0, 100, 200], p: [2, 16, 30], s: [4, 28, 52], started: 0 };
const fronts = () => waves.children.map((p) => p.getAttribute("d"));
test("the fronts grow with the clock and stop once they have left", () => {
  map.paint({ areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI });
  now = 1000;
  map.setWave(WAVE);
  assert.deepEqual(fronts(), ["", ""], "nothing has reached the surface yet");
  const [timer] = timers.filter((x) => x.live);
  assert.ok(timer.ms >= 250, "the wave timer must stay slow enough for a tablet");
  writes = 0;
  now = 16000;
  timer.fn();
  assert.ok(writes <= 4, "a wave step touched more than its own two paths");
  const [s, p] = fronts();
  const south = (d) => Math.max(...d.match(/[-\d.]+ [-\d.]+/g).map((c) => Number(c.split(" ")[1]))) - (47 - 36.1);
  assert.ok(Math.abs(south(p) * 111.19 - 100) < 1, "P should be 100 km out");
  assert.ok(Math.abs(south(s) * 111.19 - 50) < 1, "S should be 50 km out");
  now = 60000;
  timer.fn();
  assert.deepEqual(fronts(), ["", ""]);
  assert.equal(timers.filter((x) => x.live).length, 0, "the timer outlived the waves");
});

test("setWave(null) and unusable waves leave no timer behind", () => {
  map.setWave(WAVE);
  map.setWave(null);
  map.setWave({ ...WAVE, lat: undefined });
  map.setWave({ ...WAVE, s: null });
  assert.equal(timers.filter((x) => x.live).length, 0);
});

// ---- rain outlook ----------------------------------------------------------
const FRAMES = [0, 1, 2].map((i) => ({ time: `2026-11-22T2${i}:00:00+09:00`,
                                       image: `/api/radar/outlook/immed/20261122110000/2026112212${i}000.png` }));
const BOX = [122, 23.5, 149.5, 46.5];   // radar.QUAKE_BOX: lon W, lat S, lon E, lat N
const layers = () => land().children.filter((c) => c.classList.contains("rain"));
const images = () => layers()[0].children;
const shownFrames = () => images().map((g) => g.style.display !== "none");
const num = (el, k) => parseFloat(el.getAttribute(k));

test("setRain lays one image per frame over the fills and under every border", () => {
  map.setRain(FRAMES, BOX);
  assert.equal(layers().length, 1);
  const kinds = land().children.map((c) => c.className.split(" ")[0]);
  assert.deepEqual([...new Set(kinds)], ["area", "rain", "mesh"]);
  images().forEach((img, i) => {
    assert.equal(img.tagName, "image");
    assert.equal(img.getAttribute("href"), null, "no image is fetched before its frame is asked for");
    assert.equal(img._src, FRAMES[i].image);
    assert.equal(img.getAttribute("preserveAspectRatio"), "none");
  });
  assert.deepEqual(shownFrames(), [true, false, false]);
});

// The backend puts the rain on a plain lon/lat grid over BOX (tests/test_radar.py checks
// that), so a point's place in the image is linear in lon and lat — and must land where
// the map puts the epicentre.
test("the rain lines up with the map", () => {
  const py = fs.readFileSync(path.join(FE, "..", "backend", "radar.py"), "utf8");
  assert.deepEqual(py.match(/^QUAKE_BOX = \(([^)]*)\)/m)[1].split(",").map(Number), BOX, "BOX is not radar.QUAKE_BOX");
  map.setRain(FRAMES, BOX);
  const [img] = images();
  for (const [lat, lon] of [[35.69, 139.69], [43.06, 141.35], [31.6, 130.56]]) {
    map.paint({ hypo: { latitude: lat, longitude: lon }, whole: true });
    const [x, y, w] = vb(), u = w / container.clientWidth;
    const ix = num(img, "x") + (lon - BOX[0]) / (BOX[2] - BOX[0]) * num(img, "width");
    const iy = num(img, "y") + (BOX[3] - lat) / (BOX[3] - BOX[1]) * num(img, "height");
    near([(ix - x) / u, (iy - y) / u], px(epi), 0.2);
  }
  // and covers all of the land
  const all = DATA.areas.map((a) => [a.c[0] / DATA.grid, a.c[1] / DATA.grid]);
  assert.ok(all.every(([lon, lat]) => lon > BOX[0] && lon < BOX[2] && lat > BOX[1] && lat < BOX[3]));
});

test("showRain shows exactly one frame", () => {
  map.setRain(FRAMES, BOX);
  map.showRain(2);
  assert.deepEqual(shownFrames(), [false, false, true]);
  map.showRain(0);
  assert.deepEqual(shownFrames(), [true, false, false]);
});

const tick = () => new Promise((r) => setImmediate(r));
test("loadRain fetches one frame at a time and settles when it has loaded or failed", async () => {
  map.setRain(FRAMES, BOX);
  let settled = false;
  const p = map.loadRain(1);
  p.then(() => { settled = true; });
  assert.deepEqual(images().map((i) => i.getAttribute("href")), [null, FRAMES[1].image, null]);
  assert.equal(map.loadRain(1), p, "asked twice, fetched twice");
  await tick();
  assert.equal(settled, false, "settled with its image still loading");
  images()[1].onload();
  await p;
  const bad = map.loadRain(2);
  images()[2].onerror();
  await bad;
  assert.equal(images()[2].style.visibility, "hidden", "a failed image shows as a broken one");
  await map.loadRain(99);                       // out of range: nothing to wait for
});

test("setRain again replaces the layer, clearRain removes it", () => {
  map.setRain(FRAMES.slice(0, 2), BOX);
  map.loadRain(0);
  const [old] = images();
  map.setRain(FRAMES, BOX);
  assert.equal(old.getAttribute("href"), null, "a replaced image keeps loading");
  assert.equal(layers().length, 1, "layers stacked");
  map.loadRain(2);
  const cur = images()[2];
  map.clearRain();
  assert.equal(cur.getAttribute("href"), null, "a detached image keeps loading: drop its href");
  assert.equal(layers().length, 0);
  map.clearRain();                              // twice is harmless
});

test("what is asked for before the map has loaded happens once it has", async () => {
  const l = load();
  l.map.paint({ areas: [{ name: "茨城県南部", scale: 50 }], hypo: IBARAKI });
  l.map.setWave(WAVE);
  l.map.setRain(FRAMES, BOX);
  l.map.showRain(1);
  let loaded = false;
  l.map.loadRain(1).then(() => { loaded = true; });
  await l.map.init("quake-map");
  parts(l.container);
  assert.deepEqual(container.fired, ["mapready"], "quake.js waits for it to name this city's area");
  assert.equal(colour("茨城県南部"), "area i5s");
  assert.equal(timers.filter((x) => x.live).length, 1);
  assert.deepEqual(shownFrames(), [false, true, false]);
  assert.deepEqual(images().map((i) => i.getAttribute("href")), [null, FRAMES[1].image, null]);
  await tick();
  assert.equal(loaded, false);
  images()[1].onload();
  await tick();
  assert.equal(loaded, true);
});
