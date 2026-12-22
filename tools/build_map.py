"""気象庁's 地震情報／細分区域 (the ~190 areas a 震度速報 names) -> the quake screen's map.

Outputs
  frontend/japan.map.json   the areas as shared arcs, small enough for a wall tablet
  backend/stations.json     震度観測点 name -> area name (a 各地の震度 report names stations)

Sources (気象庁, free, https://www.jma.go.jp/jma/kishou/info/coment.html):
  * 予報区等GISデータ「地震情報／細分区域」  https://www.data.jma.go.jp/developer/gis.html
  * 震度観測点一覧                          https://www.data.jma.go.jp/eqev/data/intens-st/

Only needed when 気象庁 redraws the areas or adds stations. The 105 MB zip is kept in
the cache directory given as the first argument:

  python3 -m venv /tmp/mapenv && /tmp/mapenv/bin/pip install "shapely>=2.1" pyshp
  /tmp/mapenv/bin/python tools/build_map.py [cache dir]
"""
import json
import os
import re
import sys
import tempfile
import urllib.request
import zipfile

import shapefile
import shapely
from shapely.geometry import MultiPolygon, Point, Polygon, box, shape
from shapely.ops import polylabel
from shapely.strtree import STRtree

GIS_URL = "https://www.data.jma.go.jp/developer/gis/20240520_AreaForecastLocalE_GIS.zip"
STATIONS_URL = "https://www.data.jma.go.jp/eqev/data/intens-st/stations.json"
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
MAP_OUT = os.path.join(ROOT, "frontend", "japan.map.json")
STATIONS_OUT = os.path.join(ROOT, "backend", "stations.json")

GRID = 200            # output units per degree (0.005° ≈ 0.7 px at the closest zoom the screen uses)
SIMPLIFY_DEG = 0.012  # coverage simplification: neighbours keep one common border, no slivers
MIN_RING_DEG = 0.03   # islets smaller than this are specks; an area's largest ring always stays

# Area names carry their prefecture except in Hokkaido and on Tokyo's islands.
_PREF = re.compile(r"北海道|東京都|京都府|大阪府|.{2,3}?県")
TOKYO_ISLANDS = {"神津島", "伊豆大島", "新島", "三宅島", "八丈島", "小笠原"}


def cached(cache, url):
    path = os.path.join(cache, url.rsplit("/", 1)[1])
    if not os.path.exists(path):
        print("downloading", url)
        urllib.request.urlretrieve(url, path)
    return path


def pref_of(name):
    if name in TOKYO_ISLANDS:
        return "東京都"
    m = _PREF.match(name)
    return m.group() if m else "北海道"


def load_areas(path):
    """[(name, prefecture, geometry)]; uncoded shapes are kept only for the northern
    islands (land with no 震度 area of its own: drawn, never coloured)."""
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as tmp:
        for i in z.infolist():                       # the names inside are not valid UTF-8 everywhere
            ext = os.path.splitext(i.filename)[1].lower()
            if ext in (".shp", ".dbf", ".shx"):
                with open(os.path.join(tmp, "a" + ext), "wb") as f:
                    f.write(z.read(i))
        out = []
        with shapefile.Reader(os.path.join(tmp, "a"), encoding="utf-8", encodingErrors="replace") as r:
            for rec, shp in zip(r.records(), r.shapes()):
                code, name = rec[0].strip(), rec[1].strip()
                if code or name in ("色丹島", "国後島", "択捉島"):
                    out.append((name if code else "", pref_of(name), shape(shp.__geo_interface__)))
    return out


def polygons(g):
    return list(g.geoms) if isinstance(g, MultiPolygon) else [g] if isinstance(g, Polygon) else [
        p for p in getattr(g, "geoms", []) if isinstance(p, Polygon)]


def keep_visible(g):
    ps = sorted(polygons(g), key=lambda p: p.area, reverse=True)
    def big(p):
        w, s, e, n = p.bounds
        return max(e - w, n - s) >= MIN_RING_DEG
    return [p for i, p in enumerate(ps) if i == 0 or big(p)]


def to_arcs(areas):
    """Cut every ring where its neighbour changes, so a common border is stored once
    and the screen can tell coast, area border and prefecture border apart."""
    q = lambda c: (round(c[0] * GRID), round(c[1] * GRID))
    rings = []                                       # (area index, [grid points], closed implicitly)
    for i, (_, _, polys) in enumerate(areas):
        for p in polys:
            for ring in [p.exterior, *p.interiors]:
                pts = []
                for c in ring.coords[:-1]:
                    if not pts or pts[-1] != q(c):
                        pts.append(q(c))
                while len(pts) > 1 and pts[0] == pts[-1]:
                    pts.pop()
                if len(pts) >= 3:
                    rings.append((i, pts))
    owners = {}
    for i, pts in rings:
        for a, b in zip(pts, pts[1:] + pts[:1]):
            owners.setdefault((min(a, b), max(a, b)), set()).add(i)
    arcs, index, out = [], {}, {}
    for i, pts in rings:
        n = len(pts)
        own = [frozenset(owners[(min(a, b), max(a, b))]) for a, b in zip(pts, pts[1:] + pts[:1])]
        cuts = [k for k in range(n) if own[k] != own[k - 1]] or [0]
        ids = []
        for c, k in enumerate(cuts):
            end = cuts[(c + 1) % len(cuts)]
            m = (end - k) % n or n
            line = [pts[(k + j) % n] for j in range(m + 1)]
            key, rev = tuple(line), tuple(reversed(line))
            if rev in index:
                ids.append(~index[rev])
            else:
                if key not in index:
                    index[key] = len(arcs)
                    arcs.append(line)
                ids.append(index[key])
        out.setdefault(i, []).append(ids)
    return arcs, out


def anchor(polys, stations):
    """Where the area's 震度 is written: the middle of the widest part of the polygon that
    has most of its stations (of 小笠原 that is 父島, not the larger 硫黄島), in grid units."""
    p = polylabel(max(polys, key=lambda g: sum(g.distance(s) < 0.02 for s in stations)), 0.02)   # a tie: the largest
    return [round(p.x * GRID), round(p.y * GRID)]


def delta(line):
    out, px, py = [], 0, 0
    for x, y in line:
        out += [x - px, y - py]
        px, py = x, y
    return out


def main():
    cache = sys.argv[1] if len(sys.argv) > 1 else tempfile.gettempdir()
    raw = load_areas(cached(cache, GIS_URL))
    print("areas:", len(raw), "valid coverage:", shapely.coverage_is_valid([g for *_, g in raw]))
    # Stations -> areas, on the full-resolution shapes; one just offshore takes the nearest.
    named = [(n, g) for n, _, g in raw if n]
    for _, g in named:
        shapely.prepare(g)
    tree = STRtree([box(*g.bounds) for _, g in named])
    table, where = {}, {}
    with open(cached(cache, STATIONS_URL), encoding="utf-8") as f:
        for s in json.load(f):
            pt = Point(float(s["lon"]), float(s["lat"]))
            near = [named[k] for k in tree.query(pt.buffer(0.1))]
            if not near:
                continue
            name = next((n for n, g in near if g.contains(pt)), None) or min(near, key=lambda a: a[1].distance(pt))[0]
            table.setdefault(name, []).append(s["name"])
            where.setdefault(name, []).append(pt)

    simple = shapely.coverage_simplify([g for *_, g in raw], SIMPLIFY_DEG)
    areas = [(n, p, keep_visible(g)) for (n, p, _), g in zip(raw, simple)]
    arcs, rings = to_arcs(areas)
    prefs = sorted({p for _, p, _ in areas})
    data = {"grid": GRID, "prefs": prefs, "arcs": [delta(a) for a in arcs],
            "areas": [{"n": n, "p": prefs.index(p), "c": anchor(polys, where.get(n, [])), "r": rings[i]}
                      for i, (n, p, polys) in enumerate(areas) if i in rings]}
    with open(MAP_OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print("map:", len(data["areas"]), "areas,", len(arcs), "arcs,", sum(map(len, arcs)), "points,",
          os.path.getsize(MAP_OUT), "bytes")
    with open(STATIONS_OUT, "w", encoding="utf-8") as f:
        json.dump({k: sorted(set(v)) for k, v in sorted(table.items())}, f, ensure_ascii=False, separators=(",", ":"))
    print("stations:", sum(map(len, table.values())), "in", len(table), "areas,", os.path.getsize(STATIONS_OUT), "bytes")


if __name__ == "__main__":
    main()
