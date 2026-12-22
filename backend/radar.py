"""雨雲レーダー: the frame list and a caching tile proxy.

Frames come from three of 気象庁's tile indexes (free, no key):
  * 高解像度降水ナウキャスト observed (targetTimes_N1) — the past, every 5 min
  * 高解像度降水ナウキャスト forecast (targetTimes_N2) — +5..+60 min from the newest
  * 降水短時間予報 (rasrf/targetTimes) — hourly rainfall out to +6 h (and beyond)
and the base map is 国土地理院's 淡色地図. Every timestamp in those indexes is UTC
"YYYYMMDDhhmmss"; the frames go out in JST.

The tablets never see a tile: the backend fetches them (get_tile: validated against
a fixed zoom and a Japan bounding box before any upstream request, coalesced while
in flight, kept in one LRU bounded by total bytes) and stitches them into ONE image
per frame (Pillow, in a worker thread), so a wall tablet decodes and composites one
picture where it used to lay out a few hundred tiles:
  * city view — a viewport-sized dark base map (JPEG, the inversion done here, not
    as a CSS filter) and a viewport-sized rain overlay per frame (PNG, opacity baked in);
  * earthquake map — one rain overlay per hour, reprojected from Web-Mercator to the
    map's plain lon/lat grid over QUAKE_BOX (PNG, opacity baked in).
Rain tiles are keyed by their base/valid times and never change, so the tiles and
the images made from them cache like static files.
"""
import asyncio
import collections
import datetime
import io
import logging
import math
import re
import time

import httpx
from PIL import Image, ImageOps

import config

log = logging.getLogger("hiyori.radar")

UTC = datetime.timezone.utc
JST = datetime.timezone(datetime.timedelta(hours=9))

JMA = "https://www.jma.go.jp/bosai/jmatile/data"
N1_URL = f"{JMA}/nowc/targetTimes_N1.json"
N2_URL = f"{JMA}/nowc/targetTimes_N2.json"
RASRF_URL = f"{JMA}/rasrf/targetTimes.json"
RAIN_TILE = {
    "nowc": JMA + "/nowc/{basetime}/{member}/{validtime}/surf/hrpns/{z}/{x}/{y}.png",
    "rasrf": JMA + "/rasrf/{basetime}/{member}/{validtime}/surf/rasrf/{z}/{x}/{y}.png",
}
BASE_TILE = "https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png"

# product → the members its URL may carry. A nowcast is always "none"; a 降水短時間
# 予報 run is "immed" (the 10-minute runs, +1..+6 h) or "none" (hourly, +7..+15 h).
MEMBERS = {"nowc": {"none"}, "rasrf": {"none", "immed"}}

POINT_ZOOM = 10          # the nowcast's finest: its 250-m mesh is ~2 px a side
FRAMES_TTL = 60          # s; JMA adds a nowcast every 5 min, the tablet asks on open
MAX_LIST_AGE = 60 * 60   # s; a newest observation older than this is last-good from a past outage, not 実況
FETCH_TIMEOUT = 15       # s, hard cap on one upstream fetch, connect to last byte
HOST_COOLDOWN = 30       # s a host that keeps timing out / refusing is answered 502 without asking it
HOST_FAILURES = 3        # that many in a row; one slow tile among hundreds is not an outage
MAX_BODY = 2 * 1024 * 1024        # a real tile is ≤ ~150 KB; anything bigger is not one
CACHE_BYTES = 32 * 1024 * 1024    # all tiles, base + rain, together
ENTRY_OVERHEAD = 256     # bytes charged per entry on top of the body (key, tuple, dict slot)
NEGATIVE_TTL = 60        # s an upstream 404 is remembered (an incomplete run fills in later)
IMAGE_MAX_AGE = 86400    # browser cache for a stitched image: keyed by city/size/run times, never changes
MAX_HOLES = 0.25         # share of a rain frame's tiles that may be 404; more means it is not published yet
RASRF_RUN_HOURS = 6      # a complete 10-minute 降水短時間予報 run reaches +6 h
QUAKE_MIN_GAP = datetime.timedelta(minutes=30)   # quake-map outlook: an hourly run's frame this close after the last 10-minute one is skipped

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_STAMP = re.compile(r"[0-9]{14}")
_NUM = re.compile(r"[0-9]{1,6}")

# Tiles outside this box (lon W, lat S, lon E, lat N) are refused without asking
# upstream: it covers every city JMA's rain tiles do, from Yonaguni to Etorofu.
JAPAN_BBOX = (118.0, 18.0, 156.0, 50.0)

_client = None


def _http():
    # One client for the process: a radar open is a few hundred tile requests, and
    # a fresh client per request would pay a TLS handshake for each of them.
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            # identity: JMA's CloudFront caches each Accept-Encoding variant apart and
            # has been seen holding a stale 404 for the gzip one of a valid tile; PNGs
            # gain nothing from gzip anyway.
            headers={"User-Agent": "hiyori/1.0", "Accept-Encoding": "identity"}, timeout=10,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
    return _client


async def aclose():
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------
def _parse(stamp):
    """UTC datetime for a JMA "YYYYMMDDhhmmss", or None for anything else."""
    if not isinstance(stamp, str) or not _STAMP.fullmatch(stamp):
        return None
    try:
        return datetime.datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def _frame(t, kind, layer):
    return {"time": t.astimezone(JST).isoformat(), "kind": kind, "layer": layer}


def build_frames(n1, n2, rasrf):
    """{"now", "frames"} from the three target-time lists (oldest → newest).

    Observed frames run back RADAR_PAST_MIN from the newest nowcast, every
    RADAR_STEP_MIN; the nowcast forecast continues on the same grid to +60 min; the
    hourly 降水短時間予報 then takes over up to RADAR_HOURS past the newest observation.
    Raises ValueError when there is no observation at all — that is a broken
    upstream, not a dry day, and the caller keeps its last good list instead.
    """
    step = datetime.timedelta(minutes=config.RADAR_STEP_MIN)
    zero = datetime.timedelta(0)

    obs = {}
    for e in n1:
        t = _parse(e.get("validtime"))
        if t and e.get("basetime") == e.get("validtime") and "hrpns" in (e.get("elements") or []):
            obs[t] = e["basetime"]
    if not obs:
        raise ValueError("no observed nowcast frames")
    newest = max(obs)
    past = datetime.timedelta(minutes=config.RADAR_PAST_MIN)
    frames = [_frame(t, "obs", f"nowc/none/{b}/{b}")
              for t, b in sorted(obs.items())
              if newest - t <= past and (newest - t) % step == zero]
    now = len(frames) - 1

    # The grid is anchored on the newest observation, not on N2's own basetime: the
    # two lists are fetched separately and can straddle a 5-minute update.
    fcst = {}
    for e in n2:
        t, b = _parse(e.get("validtime")), _parse(e.get("basetime"))
        if not (t and b) or "hrpns" not in (e.get("elements") or []):
            continue
        ahead = t - newest
        if zero < ahead <= datetime.timedelta(minutes=60) and ahead % step == zero:
            if t not in fcst or b > _parse(fcst[t][0]):     # newest run wins a tie
                fcst[t] = (e["basetime"], e["validtime"])
    frames += [_frame(t, "fcst", f"nowc/none/{b}/{v}")
               for t, (b, v) in sorted(fcst.items())]
    last = max(fcst) if fcst else newest

    run = _pick_rasrf_run(rasrf)
    if run:
        member, base, valids = run
        horizon = newest + datetime.timedelta(hours=config.RADAR_HOURS)
        frames += [_frame(t, "fcst", f"rasrf/{member}/{base}/{v}")
                   for t, v in sorted(valids.items()) if last < t <= horizon]
    return {"now": now, "frames": frames}


def _pick_rasrf_run(entries):
    """(member, basetime, {valid dt: validtime}) of the run to show, or None.

    The newest run is often listed before it is finished (one frame, tiles 404),
    so only a run reaching +RASRF_RUN_HOURS counts. A 10-minute "immed" run is
    preferred over an hourly "none" one even when the latter is newer: the hourly
    runs list only +7..+15 h, which would leave the next six hours empty.
    """
    complete = [(member == "immed", _parse(base), member, base, valids)
                for (member, base), valids in _rasrf_runs(entries).items()
                if max(valids) >= _parse(base) + datetime.timedelta(hours=RASRF_RUN_HOURS)]
    if not complete:
        return None
    _, _, member, base, valids = max(complete, key=lambda r: (r[0], r[1]))
    return member, base, valids


def _rasrf_runs(entries):
    """{(member, basetime): {valid dt: validtime}} for every listed rasrf frame."""
    runs = {}
    for e in entries:
        member, base = e.get("member"), _parse(e.get("basetime"))
        t = _parse(e.get("validtime"))
        if base and t and member in MEMBERS["rasrf"] and "rasrf" in (e.get("elements") or []):
            runs.setdefault((member, e["basetime"]), {})[t] = e["validtime"]
    return runs


def _newest_run(runs, member, reach):
    """(basetime, valids) of the newest `member` run listing a frame at or after
    `reach(base dt)`, or None — an unfinished run lists only its first frame."""
    ok = [(_parse(b), b, v) for (m, b), v in runs.items() if m == member and max(v) >= reach(_parse(b))]
    if not ok:
        return None
    _, base, valids = max(ok)
    return base, valids



def build_quake_frames(rasrf, now):
    """The hourly rain outlook laid over the earthquake map: [{time, image, coarse}],
    oldest → newest, from just after `now` to +RADAR_QUAKE_HOURS.

    +1..+6 h come from the newest complete 10-minute run ("immed"). Beyond that
    only the hourly runs ("none": analysis + 5-km numerical forecast to +15 h)
    reach, so the newest of those that still covers the horizon continues after
    the last immed frame — at least QUAKE_MIN_GAP later, so the loop stays hourly.
    Its frames are `coarse`. Either half may be missing; then the other stands alone.
    """
    horizon = now + datetime.timedelta(hours=config.RADAR_QUAKE_HOURS)
    runs = _rasrf_runs(rasrf)
    frames, last = [], None
    immed = _newest_run(runs, "immed", lambda b: b + datetime.timedelta(hours=RASRF_RUN_HOURS))
    if immed:
        base, valids = immed
        for t, v in sorted(valids.items()):
            if now < t <= horizon:
                frames.append({"time": t.astimezone(JST).isoformat(), "coarse": False,
                               "image": f"/api/radar/outlook/immed/{base}/{v}.png"})
                last = t
    hourly = _newest_run(runs, "none", lambda _b: horizon)
    if hourly:
        base, valids = hourly
        for t, v in sorted(valids.items()):
            if now < t <= horizon and (last is None or t - last >= QUAKE_MIN_GAP):
                frames.append({"time": t.astimezone(JST).isoformat(), "coarse": True,
                               "image": f"/api/radar/outlook/none/{base}/{v}.png"})
                last = t
    return frames


def is_current(data, now=None):
    """True if `data`'s newest observation is recent enough to show at all.

    The radar feed refreshes only when someone opens it, so its last-good list
    can be from any time; past MAX_LIST_AGE it is refused rather than looped as 実況
    (the tablet marks a list as stale itself well before that)."""
    frames = data.get("frames") or []
    if not frames:
        return False
    newest = datetime.datetime.fromisoformat(frames[data["now"]]["time"])
    return ((now or datetime.datetime.now(UTC)) - newest).total_seconds() <= MAX_LIST_AGE


async def _get_json(url):
    r = await asyncio.wait_for(_http().get(url), FETCH_TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise ValueError(f"{url}: expected a list")
    return data


async def fetch_frames():
    """The current frame list. All three indexes or nothing: a list missing its
    forecast half would be cached as a success and look like a dry outlook."""
    n1, n2, rasrf = await asyncio.gather(_get_json(N1_URL), _get_json(N2_URL), _get_json(RASRF_URL))
    data = build_frames(n1, n2, rasrf)
    # The earthquake map's outlook rides on the same lists, anchored on the same
    # newest observation, so /api/radar/quake and /api/radar/frames share one cache.
    newest = datetime.datetime.fromisoformat(data["frames"][data["now"]]["time"])
    data["quake"] = build_quake_frames(rasrf, newest)
    return data


# ---------------------------------------------------------------------------
# Tile proxy
# ---------------------------------------------------------------------------
def _tile_x(lon, z):
    return int((lon + 180.0) / 360.0 * (1 << z))


def _tile_y(lat, z):
    r = math.radians(lat)
    return int((1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * (1 << z))


def _tile_ok(z, x, y, zooms):
    """z/x/y as they arrive in the path: decimal strings, one of `zooms`, inside
    JAPAN_BBOX at that zoom. Anything else never reaches upstream."""
    if not all(isinstance(v, str) and _NUM.fullmatch(v) for v in (z, x, y)):
        return False
    z, x, y = int(z), int(x), int(y)
    if z not in zooms:
        return False
    w, s, e, n = JAPAN_BBOX
    return _tile_x(w, z) <= x <= _tile_x(e, z) and _tile_y(n, z) <= y <= _tile_y(s, z)


def rain_tile_url(product, member, basetime, validtime, z, x, y):
    """Upstream URL for a rain tile, or None if any part is invalid."""
    if member not in MEMBERS.get(product, ()):
        return None
    if not (_STAMP.fullmatch(basetime) and _STAMP.fullmatch(validtime)):
        return None
    if not _tile_ok(z, x, y, (config.RADAR_ZOOM, config.RADAR_QUAKE_ZOOM, POINT_ZOOM)):
        return None
    return RAIN_TILE[product].format(basetime=basetime, member=member, validtime=validtime,
                                     z=int(z), x=int(x), y=int(y))


def base_tile_url(z, x, y):
    """Upstream URL for a base-map tile (radar map only, so z8 only), or None if
    z/x/y are invalid."""
    if not _tile_ok(z, x, y, (config.RADAR_ZOOM,)):
        return None
    return BASE_TILE.format(z=int(z), x=int(x), y=int(y))


class TileCache:
    """LRU of upstream answers, bounded by total bytes rather than entry count —
    a base tile is ~100 KB and an empty rain tile ~330 B, so a count says nothing."""

    def __init__(self, max_bytes):
        self.max_bytes = max_bytes
        self.entries = collections.OrderedDict()   # url -> (status, body, expires, size)
        self.bytes = 0

    def get(self, url):
        ent = self.entries.get(url)
        if ent is None:
            return None
        if ent[2] and time.monotonic() > ent[2]:
            self._drop(url)
            return None
        self.entries.move_to_end(url)
        return ent[0], ent[1]

    def put(self, url, status, body, ttl=None):
        size = len(body) + ENTRY_OVERHEAD
        self._drop(url)
        if size > self.max_bytes:
            return
        self.entries[url] = (status, body, time.monotonic() + ttl if ttl else None, size)
        self.bytes += size
        while self.bytes > self.max_bytes:
            _, old = self.entries.popitem(last=False)
            self.bytes -= old[3]

    def left(self, url):
        """Seconds until the entry expires; 0 for one that never does."""
        ent = self.entries.get(url)
        return max(1, int(ent[2] - time.monotonic())) if ent and ent[2] else 0

    def _drop(self, url):
        old = self.entries.pop(url, None)
        if old:
            self.bytes -= old[3]

    def clear(self):
        self.entries.clear()
        self.bytes = 0


cache = TileCache(CACHE_BYTES)
_inflight = {}        # url / image key -> Task; concurrent misses for one share one job
_failing = False      # log upstream trouble on the transition only
_down_until = {}      # upstream host -> monotonic time its cooldown ends
_failures = {}        # upstream host -> transport failures in a row


async def _download(url):
    """(status, body) from upstream; body only for a 200. Raises on transport
    errors and on a body over MAX_BODY (read in chunks, never buffered whole)."""
    async with _http().stream("GET", url) as r:
        if r.status_code != 200:
            return r.status_code, b""
        if int(r.headers.get("content-length") or 0) > MAX_BODY:
            raise ValueError("tile larger than MAX_BODY")
        buf = bytearray()
        async for chunk in r.aiter_bytes():
            buf += chunk
            if len(buf) > MAX_BODY:
                raise ValueError("tile larger than MAX_BODY")
        return 200, bytes(buf)


def _note(ok, url, why=""):
    global _failing
    if not ok and not _failing:
        log.warning("radar: tile fetch failed (%s) for %s", why, url)
    elif ok and _failing:
        log.warning("radar: tile fetches recovered")
    _failing = not ok


async def _fetch_tile(url):
    """Fetch and cache one tile. Never raises: it runs as a shared task that may
    have no one left awaiting it."""
    host = httpx.URL(url).host
    if time.monotonic() < _down_until.get(host, 0):
        return 502, b""                          # host just failed: don't make every tile wait FETCH_TIMEOUT
    try:
        status, body = await asyncio.wait_for(_download(url), FETCH_TIMEOUT)
    except (httpx.TransportError, asyncio.TimeoutError) as e:
        _failures[host] = _failures.get(host, 0) + 1
        if _failures[host] >= HOST_FAILURES:     # unreachable / hanging host: fail fast for a while
            _down_until[host] = time.monotonic() + HOST_COOLDOWN
        _note(False, url, f"{type(e).__name__}: {e}"[:200])
        return 502, b""
    except Exception as e:                       # noqa: BLE001 - per-tile trouble (oversized body…) → 502
        _note(False, url, f"{type(e).__name__}: {e}"[:200])
        return 502, b""
    _down_until.pop(host, None)
    _failures.pop(host, None)
    if status == 404:
        cache.put(url, 404, b"", ttl=NEGATIVE_TTL)
        _note(True, url)
        return 404, b""
    if status != 200 or not body.startswith(PNG_MAGIC):
        _note(False, url, f"HTTP {status}" if status != 200 else "not a PNG")
        return 502, b""
    cache.put(url, 200, body)
    _note(True, url)
    return 200, body


async def get_tile(url):
    """(status, body) for an upstream tile URL: 200 with PNG bytes, 404, or 502."""
    hit = cache.get(url)
    if hit:
        return hit
    return await _shared(url, lambda: _fetch_tile(url))


async def _shared(key, job):
    """Run job() once for every concurrent caller asking for `key`."""
    task = _inflight.get(key)
    if task is None:
        task = asyncio.ensure_future(job())
        _inflight[key] = task
        task.add_done_callback(lambda _t: _inflight.pop(key, None))
    # shield: a tablet that gives up (navigates away, closes the overlay) cancels
    # its own wait, not the job the other waiters — and the cache — depend on.
    return await asyncio.shield(task)


# ---------------------------------------------------------------------------
# Rain over one point, for the next hour ("rain in 20 min" on the dashboard)
# ---------------------------------------------------------------------------
# hrpns tile colour -> mm/h, the lower edge of JMA's class (the lightest is 0–1)
RAIN_CLASSES = {(242, 242, 255): 0.5, (160, 210, 255): 1, (33, 140, 255): 5, (0, 65, 255): 10,
                (250, 245, 0): 20, (255, 153, 0): 30, (255, 40, 0): 50, (180, 0, 104): 80}
POINT_STEP_MIN = 10      # the nowcast is 5-minutely; every other frame is enough here, at half the requests
POINT_RADIUS = 4         # px around the point (~500 m)
POINT_MAX_AGE = 30 * 60  # s; an older observation cannot say anything about the next hour


def _rain_at(png, px, py):
    """mm/h around pixel (px, py) of an hrpns tile: what at least a quarter of the
    window has, so one stray echo is not "rain"."""
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    box = (max(0, px - POINT_RADIUS), max(0, py - POINT_RADIUS),
           min(256, px + POINT_RADIUS + 1), min(256, py + POINT_RADIUS + 1))
    data = im.crop(box).tobytes()
    mm = sorted((RAIN_CLASSES.get(tuple(data[i:i + 3]), 0) if data[i + 3] else 0
                 for i in range(0, len(data), 4)), reverse=True)
    return mm[len(mm) // 4]


async def fetch_point(cfg):
    """[{"ts": epoch s, "mm": mm/h}] over the city: the newest nowcast observation, then
    its forecast every POINT_STEP_MIN to +60 min."""
    n1, n2 = await asyncio.gather(_get_json(N1_URL), _get_json(N2_URL))
    layers = {}
    for e in n1 + n2:                    # per valid time the newest run, i.e. the observation once there is one
        t, b = _parse(e.get("validtime")), _parse(e.get("basetime"))
        if t and b and "hrpns" in (e.get("elements") or []):
            if t not in layers or b > layers[t][0]:
                layers[t] = (b, e["basetime"], e["validtime"])
    observed = [t for t, (b, _, _) in layers.items() if b == t]
    if not observed:
        raise ValueError("no observed nowcast frames")
    start, step = max(observed), datetime.timedelta(minutes=POINT_STEP_MIN)
    fx = (cfg["lon"] + 180.0) / 360.0 * (1 << POINT_ZOOM)
    fy = _merc_y(cfg["lat"], 1 << POINT_ZOOM)
    x, y = int(fx), int(fy)
    times = [t for t in (start + step * i for i in range(7)) if t in layers]
    urls = [rain_tile_url("nowc", "none", layers[t][1], layers[t][2], str(POINT_ZOOM), str(x), str(y)) for t in times]
    tiles = await asyncio.gather(*(get_tile(u) for u in urls))
    out = []
    for t, url, (status, body) in zip(times, urls, tiles):
        if status == 200:
            try:
                mm = await asyncio.to_thread(_rain_at, body, int((fx - x) * 256), int((fy - y) * 256))
            except Exception:
                cache._drop(url)                 # passed the PNG check but won't decode: fetch it afresh next time
                raise
            out.append({"ts": int(t.timestamp()), "mm": mm})
    if not out or out[0]["ts"] != int(start.timestamp()):
        raise ValueError("the newest observation has no tile")
    return out


def point_is_current(points, now=None):
    return bool(points) and (now or time.time()) - points[0]["ts"] <= POINT_MAX_AGE


# ---------------------------------------------------------------------------
# Stitched images
# ---------------------------------------------------------------------------
VIEW_STEP = 64           # px; a city view's size is a multiple of this (tablets of one size share images)
VIEW_MAX = 2048          # px, either side
VIEW_RAIN_ALPHA = 0.85   # rain over the city's dark base map
QUAKE_RAIN_ALPHA = 0.5   # rain over the 震度 colours
# lon W, lat S, lon E, lat N: both earthquake maps (main islands, Okinawa inset)
# lie inside; each clips the one image to its own frame.
QUAKE_BOX = (122.0, 23.5, 149.5, 46.5)
QUAKE_PX_PER_DEG = 36    # z6 rain is ~45 px/° at source and blocky anyway
IMAGE_CACHE_BYTES = 48 * 1024 * 1024
JPEG_QUALITY = 80
# 地理院 淡色地図 turned dark, as the CSS filter `invert(1) hue-rotate(180deg)
# brightness(0.75) contrast(0.9)` did: the hue rotation (CSS's matrix at 180°) puts
# the inverted colours back on their own hue, so the sea stays blue-ish, only dark.
_HUE180 = (-0.574, 1.430, 0.144, 0,
           0.426, 0.430, 0.144, 0,
           0.426, 1.430, -0.856, 0)
_DIM = [round(min(255, max(0, v * 0.75 * 0.9 + 255 * 0.05))) for v in range(256)]   # brightness, then contrast

images = TileCache(IMAGE_CACHE_BYTES)


class ImageFailed(Exception):
    """A tile the image needs could not be fetched (502): nothing is cached, ask again."""


class BadTile(Exception):
    """A fetched tile that does not decode (its grid position in .key)."""

    def __init__(self, key):
        super().__init__(key)
        self.key = key


def _merc_y(lat, n):
    """Fractional Web-Mercator tile row of `lat` at n = 2**z tiles."""
    r = math.radians(lat)
    return (1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * n


def view_size(size):
    """(w, h) from a "WxH" path part, or None: multiples of VIEW_STEP up to VIEW_MAX."""
    m = re.fullmatch(r"([0-9]{2,4})x([0-9]{2,4})", size or "")
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    ok = all(VIEW_STEP <= v <= VIEW_MAX and v % VIEW_STEP == 0 for v in (w, h))
    return (w, h) if ok else None


def _view_grid(lat, lon, w, h):
    """The city view at RADAR_ZOOM: ((x0, y0, cols, rows) tile grid, (left, top) crop
    offset into it) for a w×h image with the city at its centre."""
    size = 256 * (1 << config.RADAR_ZOOM)
    cx = (lon + 180.0) / 360.0 * size
    cy = _merc_y(lat, 1 << config.RADAR_ZOOM) * 256
    left, top = math.floor(cx - w / 2), math.floor(cy - h / 2)
    x0, y0 = left // 256, top // 256
    cols, rows = (left + w - 1) // 256 - x0 + 1, (top + h - 1) // 256 - y0 + 1
    return (x0, y0, cols, rows), (left - x0 * 256, top - y0 * 256)


async def _tiles(urls, blank_404):
    """({(i, j): PNG bytes} for the grid's tiles that exist, whether any is still owed).

    A None url (outside the served area) is simply absent; so is an upstream 404 when
    `blank_404` (a base map has no tile for open sea). A rain frame normally has every
    tile over Japan (a 200, empty when dry). Many 404s mean it is not out yet and fail
    the image; a few leave a hole in it — one lost sea tile must not take the frame
    away — but such an image is only kept briefly, never cached as "dry" for a day.
    Any other answer fails the image."""
    keys = list(urls)
    got = await asyncio.gather(*(get_tile(urls[k]) if urls[k] else _absent() for k in keys))
    out, holes = {}, 0
    for k, (status, body) in zip(keys, got):
        if status == 200:
            out[k] = body
        elif status != 404:
            raise ImageFailed()
        elif urls[k] and not blank_404:
            holes += 1
    if holes > len(keys) * MAX_HOLES:
        raise ImageFailed()
    return out, holes > 0


async def _absent():
    return 404, b""


def _mosaic(tiles, cols, rows, mode, fill):
    im = Image.new(mode, (cols * 256, rows * 256), fill)
    for (i, j), body in tiles.items():
        try:
            t = Image.open(io.BytesIO(body))      # lazy: reads the header, decodes nothing yet
            if t.size != (256, 256):              # a decompression bomb, or not a map tile at all
                raise ValueError(f"tile is {t.size}")
            t = t.convert(mode)
        except Exception as e:                   # noqa: BLE001 - truncated / not really a PNG
            raise BadTile((i, j)) from e
        im.paste(t, (i * 256, j * 256))
    return im


def _fade(im, alpha):
    """RGBA image with its alpha scaled by `alpha` (no CSS opacity on the tablet)."""
    a = im.getchannel("A").point([round(v * alpha) for v in range(256)])
    im.putalpha(a)
    return im


def _png(im):
    buf = io.BytesIO()
    im.save(buf, "PNG", compress_level=6)
    return buf.getvalue()


def _make_view_base(tiles, grid, crop, w, h):
    (_, _, cols, rows), (left, top) = grid, crop
    im = _mosaic(tiles, cols, rows, "RGB", (255, 255, 255))   # a missing tile: blank paper → dark
    im = im.crop((left, top, left + w, top + h))
    im = ImageOps.invert(im).convert("RGB", _HUE180).point(_DIM * 3)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return buf.getvalue()


def _make_view_rain(tiles, grid, crop, w, h):
    (_, _, cols, rows), (left, top) = grid, crop
    im = _mosaic(tiles, cols, rows, "RGBA", (0, 0, 0, 0))
    return _png(_fade(im.crop((left, top, left + w, top + h)), VIEW_RAIN_ALPHA))


def _make_quake_rain(tiles, x0, y0, cols, rows):
    """The z6 mosaic resampled onto QUAKE_BOX's lon/lat grid: columns are linear in
    longitude on both sides, so one resize does them; rows go through Mercator."""
    z = config.RADAR_QUAKE_ZOOM
    n = 1 << z
    w_, s_, e_, n_ = QUAKE_BOX
    W, H = round((e_ - w_) * QUAKE_PX_PER_DEG), round((n_ - s_) * QUAKE_PX_PER_DEG)
    im = _mosaic(tiles, cols, rows, "RGBA", (0, 0, 0, 0))
    xa = ((w_ + 180.0) / 360.0 * n - x0) * 256
    xb = ((e_ + 180.0) / 360.0 * n - x0) * 256
    im = im.resize((W, im.height), Image.NEAREST, box=(xa, 0, xb, im.height))
    data, stride = im.tobytes(), W * 4
    rows_out = []
    for j in range(H):
        lat = n_ - (j + 0.5) * (n_ - s_) / H
        r = min(im.height - 1, max(0, int((_merc_y(lat, n) - y0) * 256)))
        rows_out.append(data[r * stride:(r + 1) * stride])
    out = Image.frombytes("RGBA", (W, H), b"".join(rows_out))
    return _png(_fade(out, QUAKE_RAIN_ALPHA))


async def _stitch(urls, make, *args, blank_404=False):
    """(image bytes, whether it has holes): fetch the grid's tiles, then make(tiles,
    *args) in a worker thread (Pillow work must not hold up the event loop the
    earthquake push runs on)."""
    tiles, holes = await _tiles(urls, blank_404)
    try:
        return await asyncio.to_thread(make, tiles, *args), holes
    except BadTile as e:
        cache._drop(urls[e.key])                 # passed the PNG check but won't decode: fetch it afresh next time
        log.warning("radar: undecodable tile %s", urls[e.key])
        raise ImageFailed() from e


async def _image(key, make):
    """(status, body, seconds a browser may keep it) for a stitched image: cached once
    made, one with holes only for NEGATIVE_TTL; a failed tile → 502, not cached, so
    the next ask tries again."""
    hit = images.get(key)
    if hit:
        return hit[0], hit[1], images.left(key) or IMAGE_MAX_AGE

    async def job():
        try:
            body, holes = await make()
        except ImageFailed:
            return 502, b"", 0
        except Exception as e:                   # noqa: BLE001 - an undecodable tile, …
            log.warning("radar: image %s failed (%s: %s)", key, type(e).__name__, str(e)[:200])
            return 502, b"", 0
        images.put(key, 200, body, ttl=NEGATIVE_TTL if holes else None)
        return 200, body, NEGATIVE_TTL if holes else IMAGE_MAX_AGE
    return await _shared(key, job)


def _rain_layer_ok(product, member, basetime, validtime):
    return (member in MEMBERS.get(product, ()) and isinstance(basetime, str) and isinstance(validtime, str)
            and bool(_STAMP.fullmatch(basetime)) and bool(_STAMP.fullmatch(validtime)))


async def view_base(lat, lon, w, h):
    """(status, JPEG, max-age) — the dark base map of a w×h city view."""
    grid, crop = _view_grid(lat, lon, w, h)
    x0, y0, cols, rows = grid
    z = config.RADAR_ZOOM

    async def make():
        urls = {(i, j): base_tile_url(str(z), str(x0 + i), str(y0 + j)) for i in range(cols) for j in range(rows)}
        return await _stitch(urls, _make_view_base, grid, crop, w, h, blank_404=True)
    return await _image(f"base/{z}/{lat}/{lon}/{w}x{h}", make)


async def view_rain(lat, lon, w, h, product, member, basetime, validtime):
    """(status, PNG, max-age) — one frame's rain over a w×h city view; 404 if the layer is invalid."""
    if not _rain_layer_ok(product, member, basetime, validtime):
        return 404, b"", 0
    grid, crop = _view_grid(lat, lon, w, h)
    x0, y0, cols, rows = grid
    z = config.RADAR_ZOOM

    async def make():
        urls = {(i, j): rain_tile_url(product, member, basetime, validtime, str(z), str(x0 + i), str(y0 + j))
                for i in range(cols) for j in range(rows)}
        return await _stitch(urls, _make_view_rain, grid, crop, w, h)
    return await _image(f"rain/{z}/{lat}/{lon}/{w}x{h}/{product}/{member}/{basetime}/{validtime}", make)


async def quake_rain(member, basetime, validtime):
    """(status, PNG, max-age) — one hour of 降水短時間予報 over QUAKE_BOX for the earthquake map."""
    if not _rain_layer_ok("rasrf", member, basetime, validtime):
        return 404, b"", 0
    z = config.RADAR_QUAKE_ZOOM
    w_, s_, e_, n_ = QUAKE_BOX
    x0, x1 = _tile_x(w_, z), _tile_x(e_, z)
    y0, y1 = _tile_y(n_, z), _tile_y(s_, z)
    cols, rows = x1 - x0 + 1, y1 - y0 + 1

    async def make():
        urls = {(i, j): rain_tile_url("rasrf", member, basetime, validtime, str(z), str(x0 + i), str(y0 + j))
                for i in range(cols) for j in range(rows)}
        return await _stitch(urls, _make_quake_rain, x0, y0, cols, rows)
    return await _image(f"quake/{z}/{member}/{basetime}/{validtime}", make)
