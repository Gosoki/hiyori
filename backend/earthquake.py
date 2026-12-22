"""P2P地震情報 v2 WebSocket client.

Connects to the free P2P地震情報 feed and normalizes two message kinds into a
single event shape the frontend understands:

  code 551  地震情報 (JMAQuake) — a real earthquake report with intensities
  code 556  緊急地震速報 EEW (JMAEEW) — early warning, may arrive before shaking

P2P relays only the EEW 警報 (5弱+ predicted). Wolfx's JMA EEW relay (handle_wolfx)
adds the far more common 予報, and a second path for 警報; both are normalized to
the same shape. A 警報 outranks a 予報: once one is out, a quake's 予報 stop.

  code 552  津波予報 (JMATsunami) — for the alert banner (on_tsunami), not the quake screen

One quake, one picture: its 地震情報 replaces its EEW (measured beats predicted), and
each bulletin is completed with what the earlier ones already said (a 震度速報 has no
epicentre, a 震源に関する情報 no intensities) — see publish() and _complete().

Numbers (magnitude, depth, intensity) are sent raw so the frontend can format
and localize them. Japanese place names are passed through unchanged.
"""
import asyncio
import collections
import datetime
import functools
import json
import logging
import math
import os
import re
import time

import httpx
import websockets

log = logging.getLogger("hiyori.earthquake")
P2P_HISTORY_URL = "https://api.p2pquake.net/v2/history"
P2P_TSUNAMI_URL = "https://api.p2pquake.net/v2/jma/tsunami"
_JST = datetime.timezone(datetime.timedelta(hours=9))


def _is_warning(ev):
    """An EEW 警報 (P2P's carry no `warn`: they are all 警報) — quake.js isWarning()."""
    return ev.get("kind") == "eew" and ev.get("warn") is not False


def _is_forecast(ev):
    """An EEW 予報 (only Wolfx sends them)."""
    return ev.get("kind") == "eew" and ev.get("warn") is False


_startup = time.time()   # so offline_for() is meaningful before the first connect

# JMA 震度 (shindo) scale code -> label
# 46 = 震度5弱以上と推定 (P2P sends it when the exact intensity isn't determined yet)
SCALE = {10: "1", 20: "2", 30: "3", 40: "4",
         45: "5弱", 46: "5弱", 50: "5強", 55: "6弱", 60: "6強", 70: "7"}

# P2P 551 issue.type -> human label (the kind of earthquake bulletin)
ISSUE_LABEL = {
    "ScalePrompt": "震度速報",
    "Destination": "震源に関する情報",
    "ScaleAndDestination": "震源・震度に関する情報",
    "DetailScale": "各地の震度に関する情報",
    "Foreign": "遠地地震に関する情報",
    "Foreshock": "地震情報",
    "Other": "地震情報",
}


def scale_label(v):
    try:
        return SCALE.get(int(v), "")
    except (ValueError, TypeError):
        return ""


def _now():
    return time.time()


def _load_stations():
    """震度観測点 name -> 細分区域 name (tools/build_map.py). Only the map needs it:
    without the file 各地の震度 colours whole prefectures."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "stations.json"), encoding="utf-8") as f:
            return {st: area for area, names in json.load(f).items() for st in names}
    except (OSError, ValueError, AttributeError) as e:
        log.warning("stations.json unusable (%s): the quake map colours whole prefectures", e)
        return {}


STATION_AREA = _load_stations()
_area_memo = {}   # (addr, pref) of a station the table lacks -> its area, or ""


def station_area(addr, pref=""):
    """The 細分区域 a 震度観測点 lies in. Stations come and go: an unknown one takes the
    area of the known station of that prefecture sharing the longest start of its name,
    i.e. the same municipality (宮崎市吉村町 → 宮崎市…); "" when not even two characters do."""
    if not addr or not isinstance(addr, str):
        return ""
    if addr in STATION_AREA:
        return STATION_AREA[addr]
    key = (addr, pref)
    if key not in _area_memo:
        if len(_area_memo) > 2000:
            _area_memo.clear()
        best = max((st for st, a in STATION_AREA.items() if st[:2] == addr[:2] and area_pref(a) == pref),
                   key=lambda st: len(os.path.commonprefix([st, addr])), default="")
        _area_memo[key] = STATION_AREA.get(best, "")
    return _area_memo[key]


# A 細分区域 or 警報 area ("岩手県沿岸北部", "北海道道東", "根室地方南部") → its prefecture.
# The name starts with it, except in Hokkaido and on Tokyo's islands.
_PREF = re.compile(r"北海道|東京都|京都府|大阪府|.{2,3}?県")
_HOKKAIDO = re.compile(r"(石狩|渡島|檜山|後志|空知|上川|留萌|宗谷|網走|北見|紋別|胆振|日高|十勝|釧路|根室)地方")
_TOKYO_ISLANDS = ("神津島", "伊豆", "新島", "三宅島", "八丈島", "小笠原")


# 府県予報区 whose name is not simply the start of the 細分区域 inside it
_FORECAST_REGION = {
    "北海道道央": ("石狩", "空知", "後志"),
    "北海道道南": ("渡島", "檜山", "胆振", "日高", "北海道奥尻島"),
    "北海道道北": ("上川", "留萌", "宗谷", "北海道利尻礼文"),
    "北海道道東": ("網走", "北見", "紋別", "十勝", "釧路", "根室"),
    "伊豆諸島": ("伊豆大島", "新島", "神津島", "三宅島", "八丈島"),
    "奄美": ("鹿児島県奄美", "鹿児島県十島村"),
    "沖縄本島": ("沖縄県本島", "沖縄県久米島"),
    "大東島": ("沖縄県大東島",),
    "宮古島": ("沖縄県宮古島",),
    "八重山": ("沖縄県石垣島", "沖縄県西表島", "沖縄県与那国島"),
}
_AREAS = sorted(set(STATION_AREA.values()))


@functools.lru_cache(maxsize=512)
def map_areas(name):
    """The 細分区域 the map knows under an EEW area's name: itself, or every one in it
    when an EEW names a whole 府県予報区 (宮城, 北海道道東, 奄美群島)."""
    if not name or name in _AREAS or not _AREAS:
        return (name,)
    starts = next((v for k, v in _FORECAST_REGION.items() if name.startswith(k)), (name,))
    return tuple(a for a in _AREAS if a.startswith(starts)) or (name,)


def area_pref(name):
    if not isinstance(name, str):
        return ""                          # a malformed area is skipped, not fatal
    m = _PREF.match(name)
    if m:
        return m.group()
    if _HOKKAIDO.match(name):
        return "北海道"
    if name.startswith(_TOKYO_ISLANDS):
        return "東京都"
    inside = map_areas(name)[0]
    return area_pref(inside) if inside != name else name


def _jst(text):
    """Unix time of a JST "YYYY/MM/DD HH:MM:SS", or None."""
    try:
        return datetime.datetime.strptime(str(text)[:19], "%Y/%m/%d %H:%M:%S").replace(tzinfo=_JST).timestamp()
    except ValueError:
        return None


def _located(event):
    """Does it carry an epicentre? (P2P sends -200/-200 for none.)"""
    h = event.get("hypocenter") or {}
    lat, lon = h.get("latitude"), h.get("longitude")
    return all(isinstance(v, (int, float)) for v in (lat, lon)) and -90 < lat < 90


def _scale(event):
    try:
        return int(event.get("maxScale", -1))
    except (TypeError, ValueError):
        return -1


def _magnitude(event):
    m = (event.get("hypocenter") or {}).get("magnitude")
    return m if isinstance(m, (int, float)) else -1


def _obj(d, key):
    """`d[key]` when it is an object, else {}.

    P2P sends explicit JSON nulls for absent sub-objects (e.g. `"issue": null`),
    so `d.get(key, {})` still hands back None and the next `.get` blows up — and
    an exception here would tear down the whole quake feed. Never do that.
    """
    v = d.get(key)
    return v if isinstance(v, dict) else {}


def _dicts(d, key):
    """`d[key]` as a list of dicts, dropping nulls/scalars the feed may include."""
    return [x for x in (d.get(key) or []) if isinstance(x, dict)]


def _regions_from(pairs):
    """pairs: list of (group_name, scale_code). Keep max scale per group, sort desc."""
    best = {}
    for name, scale in pairs:
        if not name:
            continue
        try:
            s = int(scale)
        except (ValueError, TypeError):
            s = -1
        if name not in best or s > best[name]:
            best[name] = s
    out = [{"name": n, "scale": s, "label": scale_label(s)} for n, s in best.items()]
    out.sort(key=lambda x: x["scale"], reverse=True)
    return out


def _areas_from(pairs):
    """The map's half of a report: 細分区域 with a known intensity, strongest first."""
    return [{"name": r["name"], "scale": r["scale"]} for r in _regions_from(pairs) if r["scale"] > 0]


def normalize_quake(msg):
    eq = _obj(msg, "earthquake")
    hypo = _obj(eq, "hypocenter")
    issue_type = _obj(msg, "issue").get("type", "")
    points = [(p, p.get("pref") if isinstance(p.get("pref"), str) else "") for p in _dicts(msg, "points")]
    regions = _regions_from((pref, p.get("scale", -1)) for p, pref in points)
    # a 震度速報 names the areas themselves (isArea), 各地の震度 the stations in them
    areas = _areas_from(((p.get("addr") if p.get("isArea") and isinstance(p.get("addr"), str)
                          else station_area(p.get("addr"), pref)), p.get("scale", -1)) for p, pref in points)
    return {
        "kind": "quake",
        "id": str(msg.get("id") or msg.get("_id") or ""),
        # Which bulletin OF THIS QUAKE this is — a 551 identifies its bulletins by
        # type (ScalePrompt → DetailScale → …), a 556 by serial number. Different
        # spellings, same job, and it is only ever compared for equality ("is this
        # a report I have already shown?"), so one field covers both honestly.
        "bulletin": issue_type,
        "issueLabel": ISSUE_LABEL.get(issue_type, "地震情報"),
        "originTime": eq.get("time") if isinstance(eq.get("time"), str) else "",
        "hypocenter": {
            "name": hypo.get("name", "") or "調査中",
            "depth": hypo.get("depth", -1),
            "magnitude": hypo.get("magnitude", -1),
            "latitude": hypo.get("latitude", -200),
            "longitude": hypo.get("longitude", -200),
        },
        "maxScale": eq.get("maxScale", -1),
        "maxIntensity": scale_label(eq.get("maxScale", -1)),
        "tsunami": eq.get("domesticTsunami") if isinstance(eq.get("domesticTsunami"), str) else "Unknown",
        "regions": regions,
        "areas": areas,
        "cancelled": False,
    }


def normalize_eew(msg):
    eq = _obj(msg, "earthquake")
    hypo = _obj(eq, "hypocenter")
    # 仮定震源要素 (PLUM etc.): JMA fills in M1.0 / 10 km as placeholders — unknown, not small
    assumed = eq.get("condition") == "仮定震源要素"
    issue = _obj(msg, "issue")
    areas = _dicts(msg, "areas")

    def _area_scale(a):
        # scaleTo=99 means "〜程度以上" (upper bound unknown) — typical of the FIRST
        # serial of a warning. Fall back to scaleFrom so the map/badge show the
        # known lower bound instead of an unmapped 99 (which would render as nothing).
        s = a.get("scaleTo", -1)
        return a.get("scaleFrom", -1) if s == 99 else s

    regions = _regions_from((area_pref(a.get("name") or a.get("pref")), _area_scale(a)) for a in areas)
    max_scale = max((r["scale"] for r in regions), default=-1)
    return {
        "kind": "eew",
        "id": str(issue.get("eventId") or msg.get("id") or ""),
        "bulletin": str(issue.get("serial", "")),   # EEW serial: 第1報, 第2報 …
        "originTime": eq.get("originTime", ""),
        "hypocenter": {
            "name": hypo.get("name", "") or hypo.get("reduceName", "") or "調査中",
            "depth": -1 if assumed else hypo.get("depth", -1),
            "magnitude": -1 if assumed else hypo.get("magnitude", -1),
            "latitude": hypo.get("latitude", -200),
            "longitude": hypo.get("longitude", -200),
        },
        "maxScale": max_scale,
        "maxIntensity": scale_label(max_scale),
        "tsunami": "Unknown",
        "regions": regions,
        "areas": _areas_from((m, _area_scale(a)) for a in areas if isinstance(a.get("name"), str)
                             for m in map_areas(a["name"])),
        "cancelled": bool(msg.get("cancelled", False)),
        "assumed": assumed,                          # the hypocentre is a placeholder: no wave timing from it
        "warn": True,                                # P2P relays 警報 only
        # P2P's serial counts the 警報 (JMA's 第4報 was 警報 1 on 2026-12-18), so there is
        # no 第N報 to show and no comparing it with Wolfx's — see _handle
        "report": None, "final": False,
    }


# Wolfx sends the 最大予測震度 as a label, not P2P's scale code.
WOLFX_SCALE = {"1": 10, "2": 20, "3": 30, "4": 40, "5弱": 45, "5-": 45, "5強": 50, "5+": 50,
               "6弱": 55, "6-": 55, "6強": 60, "6+": 60, "7": 70}


def _wolfx_scale(label):
    return WOLFX_SCALE.get(str(label or "").strip(), -1)


def _serial(bulletin):
    """The JMA serial at the head of an EEW bulletin ("3", "3予報", "3警報"); -1 if none."""
    m = re.match(r"\d+", str(bulletin or ""))
    return int(m.group()) if m else -1


def normalize_wolfx_eew(msg):
    """A Wolfx `jma_eew` frame → the normalize_eew() shape.

    Keyed exactly like P2P's 556: Wolfx's EventID is JMA's, the same value P2P sends
    as issue.eventId, so both sources' reports of one quake share one screen. Only a
    警報 lists areas (WarnArea, Shindo1 = the area's upper bound, like P2P's scaleTo);
    a 予報 has none, so the map shows the epicentre only.
    """
    warn = bool(msg.get("isWarn", False))
    assumed = bool(msg.get("isAssumption", False))   # see normalize_eew
    listed = [(a["Chiiki"], _wolfx_scale(a.get("Shindo1"))) for a in _dicts(msg, "WarnArea")
              if isinstance(a.get("Chiiki"), str)]
    regions = _regions_from((area_pref(name), scale) for name, scale in listed)
    s = _wolfx_scale(msg.get("MaxIntensity"))
    if s < 0:
        s = max((r["scale"] for r in regions), default=-1)
    return {
        "kind": "eew",
        "id": str(msg.get("EventID") or ""),
        # JMA's serial, but marked: P2P's own copy of the same 第N報 (with P2P's
        # areas) must not look like a repeat to the tablets, which skip a bulletin
        # that is already on screen.
        "bulletin": f"{msg.get('Serial', '')}{'警報' if warn else '予報'}",
        "originTime": msg.get("OriginTime", ""),
        "hypocenter": {
            "name": msg.get("Hypocenter") or "調査中",
            "depth": -1 if assumed else msg.get("Depth", -1),
            "magnitude": -1 if assumed else msg.get("Magnitude", msg.get("Magunitude", -1)),
            "latitude": msg.get("Latitude", -200),
            "longitude": msg.get("Longitude", -200),
        },
        "maxScale": s,
        "maxIntensity": scale_label(s),
        "tsunami": "Unknown",
        "regions": regions,
        "areas": _areas_from((m, scale) for name, scale in listed for m in map_areas(name)),
        "cancelled": bool(msg.get("isCancel", False)),
        "assumed": assumed,
        "warn": warn,
        "report": _serial(msg.get("Serial")) if _serial(msg.get("Serial")) > 0 else None,   # 第N報
        "final": bool(msg.get("isFinal", False)),
    }


TSUNAMI_GRADE = {"MajorWarning": "大津波警報", "Warning": "津波警報", "Watch": "津波注意報"}   # strongest first


def normalize_tsunami(msg):
    """P2P 552 津波予報 → {title, grade, ts} for the alert banner, or None when nothing is
    in force (a lift, or no graded coast). Every message carries the whole forecast, so
    the newest one alone is the current state."""
    if msg.get("cancelled"):
        return None
    coasts = {}
    for a in _dicts(msg, "areas"):
        if a.get("grade") in TSUNAMI_GRADE and isinstance(a.get("name"), str):
            coasts.setdefault(a["grade"], []).append(a["name"])
    for grade, label in TSUNAMI_GRADE.items():
        if grade in coasts:
            names = coasts[grade]
            more = f" ほか{len(names) - 6}" if len(names) > 6 else ""
            act = "海岸から離れてください" if grade == "Watch" else "ただちに高台へ避難"
            return {"title": f"【{label}】{act}　{'、'.join(names[:6])}{more}", "grade": grade,
                    "ts": _jst(_obj(msg, "issue").get("time")) or _jst(msg.get("time")) or _now()}
    return None


def quake_key(event):
    """Identity of the *quake itself*, so successive bulletins (第2報, 詳報…) of one
    quake collapse onto a single entry. Always a str, so it stays sortable.

    A 地震情報 is keyed by its origin time (P2P's `earthquake.time`, which is what
    the JMA fallback matches on). An EEW is keyed by `issue.eventId`: JMA REVISES
    the origin time between serials (16:27:18 → 16:27:15 in tests/fixtures/
    p2p_556.json), so keyed by time a キャンセル報 would never match the 第1報 it
    retracts and a dismissed 第1報 would pop straight back as 第2報.
    Mirrored by quakeKey() in frontend/quake.js.
    """
    if event.get("kind") == "eew":
        return event.get("id") or event.get("originTime") or ""
    return event.get("originTime") or event.get("id") or ""


def _event_base(event):
    """Identity of a takeover: the quake plus its kind, matching the frontend's
    `eventBase()`. An EEW and the 地震情報 for the same quake are separate screens."""
    return f"{event.get('kind', '')}:{quake_key(event)}"


def _measured(event):
    """Has an epicentre of its own, not one borrowed from the EEW?"""
    return _located(event) and not event["hypocenter"].get("fromEew")


def _apart(a, b):
    """Two located events too far from each other to be one quake."""
    a, b = a["hypocenter"], b["hypocenter"]
    east = abs(a["longitude"] - b["longitude"]) % 360
    return abs(a["latitude"] - b["latitude"]) >= 3 or min(east, 360 - east) >= 4


def same_quake(eew, report):
    """How well this 地震情報 fits the quake this EEW announced: None when it is another
    one, else the smaller the better.

    P2P's `earthquake.time` is when the first station felt it, cut to the minute; an EEW's
    eventId is that same moment to the second (2026-12-18: 21:55:00 / 20261218215508).
    So the EEW lies within that minute, give or take a few seconds."""
    try:
        felt = datetime.datetime.strptime(str(eew.get("id")), "%Y%m%d%H%M%S").replace(tzinfo=_JST).timestamp()
    except ValueError:
        felt = _jst(eew.get("originTime"))
    at = _jst(report.get("originTime"))
    if felt is None or at is None or not -5 <= felt - at < 65:
        return None
    if _located(eew) and _measured(report) and _apart(eew, report):
        return None
    return abs(felt - at - 30)


def _eew_of(eew, report):
    """Is this the EEW of the quake this 地震情報 is about?"""
    return report["eewId"] == quake_key(eew) if report.get("eewId") else same_quake(eew, report) is not None


def _as_big(b, a):
    """Is quake `b` at least as big as `a`? A 震度速報 has no magnitude: then the shaking decides."""
    m, n = _magnitude(b), _magnitude(a)
    return (m, _scale(b)) >= (n, _scale(a)) if m > 0 and n > 0 else _scale(b) >= _scale(a)


def _another_quake(a, b):
    """Two 地震情報 with one key can still be two quakes: the key is only a minute."""
    if _measured(a) and _measured(b):
        return _apart(a, b)
    a, b = ({r["name"] for r in e.get("regions") or []} for e in (a, b))
    return bool(a and b) and a.isdisjoint(b)


TSUNAMI_IN_FORCE = {"Watch", "Warning", "MajorWarning"}     # values of event["tsunami"]
TSUNAMI_OPEN = {"Checking", "Unknown", ""}                   # not answered yet


def _complete(event, earlier, eew=None):
    """A 地震情報 completed with what is already known of the same quake: `earlier` is its
    previous bulletin, `eew` its last EEW report. JMA spreads one quake over several
    bulletins — 震度速報 (areas, no epicentre), 震源に関する情報 (epicentre, no intensities)
    — and shown one by one each would blank what the last one had put on the screen.
    What a bulletin does say always stands."""
    if not earlier or _another_quake(event, earlier):
        earlier = {}
    if _scale(event) < 0 <= _scale(earlier):
        for k in ("maxScale", "maxIntensity", "regions", "areas"):
            event[k] = earlier.get(k)
    elif event.get("bulletin") == "ScalePrompt" and _scale(earlier) > 0:
        # a 震度速報 lists only 震度3+ and only what has come in so far; it can also arrive
        # after a full report (2025-12-08), which it must not thin out
        for k in ("regions", "areas"):
            merged = _regions_from((r["name"], r["scale"]) for r in (earlier.get(k) or []) + event[k])
            event[k] = merged if k == "regions" else [{"name": r["name"], "scale": r["scale"]} for r in merged]
        if _scale(earlier) > _scale(event):
            event["maxScale"], event["maxIntensity"] = earlier["maxScale"], earlier["maxIntensity"]
    if not _located(event):
        if not _measured(earlier) and eew and _located(eew) and not eew.get("assumed"):
            event["hypocenter"] = {**eew["hypocenter"], "fromEew": True}   # estimated: the screen says so
        elif _located(earlier):
            event["hypocenter"] = earlier["hypocenter"]
    if event.get("tsunami") in TSUNAMI_OPEN and earlier.get("tsunami"):
        event["tsunami"] = earlier["tsunami"]
    for k in ("eewId", "forecast"):
        if k in earlier:
            event.setdefault(k, earlier[k])
    return event


def _merge_recent(recent, event, cap):
    """Fold a live quake into the browse list, replacing an earlier bulletin of the
    same quake. Newest quake first BY ORIGIN TIME, not by arrival: bulletins of
    two quakes interleave (A's 詳報 can land after B's), and /api/earthquake/latest
    and the head of the 🗾 list must mean "the most recent quake"."""
    merged = [e for e in recent if quake_key(e) != quake_key(event) or _another_quake(e, event)]
    # a copy without the EEW's wave table: that belongs to the live screen only
    merged.insert(0, {k: v for k, v in event.items() if k != "wave"})
    merged.sort(key=lambda e: e.get("originTime") or "", reverse=True)
    return merged[:cap]


async def _get_list(url, **params):
    """A P2P REST list, newest first."""
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "hiyori/1.0"}) as client:
        r = await client.get(url, params=params)
        r.raise_for_status()
        data = r.json()
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


async def fetch_tsunami(max_age=48 * 3600, back=1):
    """The 津波予報 in force (normalize_tsunami's shape), or None: covers a restart, and a
    lift or a warning issued while the socket was down. A message older than `max_age`
    is not believed: some lift must have been missed upstream.
    And since when a grade that high has stood, as far as the last `back` messages tell:
    JMA repeats the forecast for as long as it is in force."""
    grades = list(TSUNAMI_GRADE)
    tsunami, *older = [normalize_tsunami(m) for m in await _get_list(P2P_TSUNAMI_URL, limit=back)] or [None]
    if not tsunami or _now() - tsunami["ts"] >= max_age:
        return None, 0.0
    since = tsunami["ts"]
    for t in older:
        if not t or grades.index(t["grade"]) > grades.index(tsunami["grade"]):
            break
        since = t["ts"]
    return tsunami, since


async def fetch_history(limit):
    """The latest 551 messages, oldest first (the order in which they complete each other)."""
    return (await _get_list(P2P_HISTORY_URL, codes=551, limit=min(limit, 100)))[::-1]


def _summary(ev):
    """One journal line per report: the only record of what went to the wall, and when."""
    h = ev.get("hypocenter") or {}
    what = (("緊急地震速報" + ("（警報）" if _is_warning(ev) else "（予報）") + (f" 第{ev['report']}報" if ev.get("report") else ""))
            if ev["kind"] == "eew" else ev.get("issueLabel", ""))
    return " ".join(str(x) for x in (
        what + (" 取消" if ev.get("cancelled") else ""), ev.get("originTime"), h.get("name"),
        f"M{h.get('magnitude')}", f"{h.get('depth')}km", "震度" + (ev.get("maxIntensity") or "不明"),
        f"[{ev.get('source')}]"))


class EarthquakeService:
    """Maintains a resilient WebSocket connection and the currently-active event."""

    def __init__(self, url, hold_seconds, on_event, show_test=False, recent_cap=5, on_tsunami=None):
        self.url = url
        self.hold = hold_seconds
        self.on_event = on_event          # async callback(event) for broadcasting
        self.on_tsunami = on_tsunami      # async callback(normalize_tsunami(…)) for the banner
        self.show_test = show_test
        self.recent_cap = recent_cap
        self.current = None               # active event (with receivedAt / expiresAt)
        self._quakes = []                 # the last KEPT 地震情報 (newest first), see `recent`
        # --- connection health, surfaced by /api/health and the tablets' 🗾 badge ---
        self.connected = False
        self.connected_since = 0.0
        self.last_message = 0.0           # any frame, not just a quake — proof of life
        self.reconnects = 0
        self.last_error = ""
        self._announced_loss = False      # a loss was logged and no recovery yet
        self._recovery_pending = None     # `opened` of a session whose recovery is not yet announced
        self._eews = {}                   # EEW eventId -> what is known of it, see _eew()
        self._delivered = collections.OrderedDict()   # 551 messages already handled: id -> when issued
        self.tsunami = None               # the 津波予報 in force (normalize_tsunami's shape)
        self.tsunami_known = False       # False until a 552 or refresh() has told us
        self._tsunami_seq = 0
        self._tsunami_heard = 0.0         # when the last 552 came in
        self._tsunami_told = False        # some 552 or refresh() has told us since we started
        self._tsunami_alarm = (0, "", 0.0)   # last takeover for a tsunami alone: (rank, quake, when still in force)
        self._alarm_until = 0.0           # when that takeover's hold ends
        self._tsunami_quake = None        # the quake the 津波予報 in force is about, see _tsunami_source()
        self._asking = None               # see _ask_again()
        self._relinked = asyncio.Event()  # the live feed is back after a gap, see gap_or()
        self._opened = 0.0                # when the session now up was opened

    KEPT = 60          # more than 🗾 lists: a distant quake can wait a day for its 津波予報

    @property
    def recent(self):
        """The last N 地震情報 (newest first), for 🗾 browsing."""
        return self._quakes[:self.recent_cap]

    @recent.setter
    def recent(self, quakes):
        self._quakes = quakes

    def active(self):
        if self.current and self.current.get("expiresAt", 0) > _now():
            return self.current
        return None

    def offline_for(self):
        """Seconds the live feed has been down, 0 while connected.

        Measured from when the last session that held *ended*, not from the last
        quake (Japan can be quiet for hours, so silence alone proves nothing) and
        not from when that session began (a day-long session that drops has been
        down for seconds, not a day). A new session counts once it has proved itself:
        a server that accepts and drops must not stand the JMA fallback down.
        """
        if self.connected and (not self.reconnects or self.last_message >= self._opened
                               or _now() - self._opened >= self.HELD_AFTER):
            return 0.0
        return _now() - (self.connected_since or _startup)

    def status(self):
        return {
            "connected": self.connected,
            "offlineFor": round(self.offline_for()),
            "lastMessageAge": round(_now() - self.last_message) if self.last_message else None,
            "reconnects": self.reconnects,
            "lastError": self.last_error,
        }

    # A session counts as "held" — i.e. the feed was really up — once it has lasted
    # this long or delivered a frame. A server that completes the handshake and
    # drops the socket at once (overloaded, a proxy that upgrades then dies) must
    # not reset offline_for() every 5 s: that would keep the JMA fallback from ever
    # arming, and log a lost/reconnected pair 17,000 times a day.
    HELD_AFTER = 60

    def _mark_recovered(self, opened):
        """The session opened at `opened` has proved itself (held HELD_AFTER seconds
        or delivered a frame): now — not at the handshake — it counts as recovered."""
        if self._recovery_pending == opened:
            self._recovery_pending = None
            self._announced_loss = False
            log.warning("P2P quake feed reconnected (attempt %d)", self.reconnects)

    async def run(self):
        self._announced_loss = False
        self._recovery_pending = None
        while True:
            opened, timer = 0.0, None
            try:
                async with websockets.connect(
                    self.url, ping_interval=15, ping_timeout=10,
                    open_timeout=15, max_queue=64,
                ) as ws:
                    opened = self._opened = _now()
                    self.connected = True
                    if not self.connected_since:
                        self.connected_since = opened            # first ever connect
                    self.last_error = ""
                    if self.reconnects:
                        self._relinked.set()
                    if self._announced_loss:
                        # recovery is announced once the session has held, so a
                        # server that accepts and drops does not log a recovery per flap
                        self._recovery_pending = opened
                        timer = asyncio.get_running_loop().call_later(
                            self.HELD_AFTER, self._mark_recovered, opened)
                    elif not self.reconnects:
                        log.info("P2P quake feed connected")
                    async for raw in ws:
                        self.last_message = _now()
                        self._mark_recovered(opened)             # a frame proves the link
                        await self._handle(raw)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"[:200]
            finally:
                if timer:
                    timer.cancel()
            self.connected = False
            self.tsunami_known = False         # what is issued or lifted from here on, we do not hear of
            held = bool(opened) and (_now() - opened >= self.HELD_AFTER or self.last_message >= opened)
            if held:
                self._mark_recovered(opened)       # held but dropped before the timer fired: still a recovery
                self.connected_since = _now()      # only a session that held counts as "last time it was up"
            self.reconnects += 1
            if held and not self._announced_loss:
                # Only the transition, so a long outage (or a flapping server)
                # doesn't fill the journal.
                log.warning("P2P quake feed lost (%s); retrying every 5s",
                            self.last_error or "server closed the connection")
                self._announced_loss = True
            # unconditional: a graceful server close exits the `async with` without
            # raising, which would otherwise reconnect in a tight loop
            await asyncio.sleep(5)

    async def _handle(self, raw):
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict):
            return
        code = msg.get("code")
        try:
            if code == 552:
                await self.set_tsunami(normalize_tsunami(msg))
                return
            if code == 551:
                event = normalize_quake(msg)
                self._mark_delivered(event["id"], _jst(msg.get("time")))
            elif code == 556:
                if msg.get("test") and not self.show_test:
                    return
                event = normalize_eew(msg)
            else:
                return
        except Exception:
            # One weird bulletin must not propagate to run()'s reconnect handler:
            # that would drop the feed for 5s — exactly when quakes come in bursts.
            return
        if code == 556 and not event["cancelled"]:
            known, serial = self._eew(event["id"]), _serial(event["bulletin"])
            # Once Wolfx's 警報 (all of JMA's reports, usually first) is on the screen, P2P's
            # copy could only put older numbers back up — unless Wolfx's named no areas.
            if known["closed"] or serial < known["p2p"] or (known["warn"] >= 0 and known["areas"]):
                return
            known["p2p"] = serial
        await self.publish(event)

    async def handle_wolfx(self, raw, max_age):
        """One frame from Wolfx's JMA EEW relay. Publishes what is news:

        - a 警報 with a later 第N報 than the last one published (P2P's own 警報 of the
          quake does not count: it numbers them differently);
        - a 予報 likewise, and only while no 警報 is out from either source: a 警報
          outranks it, a 予報 must never cover one;
        - never a report older than `max_age` — a replay (e.g. on connect), not news;
        - never a 予報 without a predicted intensity: unlike a 警報 (5弱+ somewhere
          by definition) it is no reason to take every screen over.
        A cancellation always goes out: retracting twice is harmless, missing one
        would leave a false alarm up for the whole hold.
        """
        try:
            msg = json.loads(raw)
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict) or msg.get("type") != "jma_eew":
            return                                # heartbeats
        if msg.get("isTraining") and not self.show_test:
            return
        try:
            announced = _jst(msg.get("AnnouncedTime"))
            serial = int(msg.get("Serial"))
            event = normalize_wolfx_eew(msg)
        except Exception:
            return                                # same rule as _handle: never raise
        if not event["id"] or announced is None or not _now() - announced < max_age:
            return
        if not event["cancelled"]:
            known = self._eew(event["id"])
            if known["closed"] or serial <= known["warn" if event["warn"] else "serial"]:
                return
            known["last"] = event                 # its epicentre serves the 震度速報 even if it is not shown itself
            if not event["warn"] and (known["warn"] >= 0 or known["p2p"] >= 0 or event["maxScale"] < 0):
                return
            known["serial"] = max(known["serial"], serial)
            if event["warn"]:
                known["warn"] = serial
                known["areas"] = bool(event["areas"])
        await self.publish(event, source="wolfx", age=max(0.0, _now() - announced))

    def _eew(self, eid):
        """The record of one EEW, created on first use:
        serial / warn  highest 第N報 / 警報 第N報 published from Wolfx;  p2p  P2P's own 警報 count
        areas          Wolfx's 警報 named its areas
        peak           highest intensity predicted on the screen so far
        last           the newest report, for its epicentre
        wave           travel times of the newest report that was shown (main.on_earthquake)
        observed       highest measured intensity, once a 地震情報 of this quake is out
        closed         cancelled: JMA issues nothing after a 取消報, so a late copy of an
                       earlier 警報 must not put the retracted alarm back up"""
        rec = self._eews.get(eid)
        if rec is None:
            rec = self._eews[eid] = {"serial": -1, "warn": -1, "p2p": -1, "areas": False, "peak": -1,
                                     "last": None, "wave": None, "observed": -1, "closed": False}
            while len(self._eews) > 64:           # oldest first; hours of quakes
                del self._eews[next(iter(self._eews))]
        return rec

    async def publish(self, event, source="p2p", age=0.0):
        """Stamp an event with its hold window, fold it into the 🗾 list, broadcast.

        Shared by the live P2P socket, Wolfx and the JMA fallback poller, so all sources
        produce identical behaviour on the tablets. `age` = how long ago (s) the report
        was issued: a replay on (re)connect gets only what is left of its hold, so
        restarting the backend does not put a finished alarm back up.

        One quake, one picture. Its measured intensities replace its EEW and later EEW
        reports of it no longer go out (JMA keeps sending them for minutes: on
        2026-12-18 the two took turns on the screen ten times) — unless one predicts
        more than any before it, which is news again.
        """
        event.setdefault("source", source)
        issued = event.pop("issued", None)
        if issued:
            self._mark_delivered(event["id"], issued)
        hold, known = max(self.hold - age, self._left(event)), None
        if hold <= 0 and (event["kind"] == "eew" or event.get("cancelled")):
            return
        if event["kind"] == "eew":
            known = self._eew(event["id"])
            if event.get("cancelled"):
                known["closed"] = True
            else:
                known["last"] = event
                if known["observed"] < 0 and known["peak"] < 0:
                    # first heard of after its own 地震情報 (Wolfx was away): no news either
                    out = next((e for e in self._quakes if _scale(e) >= 0 and not e.get("eewId")
                                and same_quake(event, e) is not None), None)
                    if out:
                        known["observed"], known["peak"] = _scale(out), _scale(event)
                if known["observed"] >= 0 and _scale(event) <= max(known["peak"], known["observed"]):
                    log.info("%s — not shown: measured intensities are out", _summary(event))
                    return
                known["peak"] = max(known["peak"], _scale(event))
        elif not event.get("cancelled"):
            known = self._its_eew(event)
            _complete(event, self._held(event), known and known["last"])
            if known and _scale(event) >= 0:
                known["observed"] = _scale(event)
                event["eewId"] = known["last"]["id"]          # the EEW screen this one takes over from
                if known["peak"] >= 0:
                    event["forecast"] = scale_label(known["peak"])
                if known["wave"]:
                    event["wave"] = known["wave"]             # it has not reached everyone yet
            hold = max(hold, self._left(event))               # now that its EEW is known as well
            # a replay leaves the alarm to refresh(), which has seen all the quakes there are
            news = not age or (hold > 0 and not self.tsunami)
            if self._must_wait(event):
                news = False
                self._ask_again()
            elif news and self._due():
                source = self._tsunami_source(event)
                news = source is None or source is event
                if source is event and event["tsunami"] in TSUNAMI_OPEN:
                    event["tsunami"] = "Warning"              # the 552 was first: this is its answer
            if self._judge_tsunami(event, news):
                hold = self.hold
            if hold <= 0:                                     # too old for a screen: history only
                self._quakes = _merge_recent(self._quakes, event, self.KEPT)
                return
        log.info("%s", _summary(event))
        now = _now()
        event["receivedAt"] = datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=9))
        ).isoformat(timespec="seconds")
        event["expiresAt"] = now + hold
        event["holdFor"] = max(1, round(hold))   # duration, clock-skew-proof (tablets compute their own deadline)

        # Always keep the 🗾 browse list complete, regardless of size.
        if event["kind"] == "quake":
            self._quakes = _merge_recent(self._quakes, event, self.KEPT)

        if event.get("cancelled"):
            # A cancellation retracts the event it refers to — it must not blank an
            # unrelated takeover that happens to still be active (the frontend
            # already scopes it this way; keep /api/earthquake/current in step).
            if self.current and _event_base(self.current) == _event_base(event):
                self.current = None
        elif self._supersedes(event):
            cut, self.current = self.active(), event
            if cut and cut.get("tsunamiAlarm") and event["kind"] == "eew" and not _eew_of(event, cut) and now < self._alarm_until:
                self._tsunami_alarm = (0, "", now)            # another quake's EEW cut it short: it comes again
                self._ask_again()

        # Broadcast every event; each device decides — by its own 震度 threshold —
        # whether to take over the full screen (the filter lives in the frontend).
        await self.on_event(event)
        if event["kind"] == "eew" and known and event.get("wave"):
            known["wave"] = event["wave"]

    def _follows(self, event, prev):
        """Is `event` the next report on the quake that `prev` shows?"""
        if _event_base(prev) == _event_base(event):
            return event["kind"] == "eew" or not _another_quake(event, prev)
        return event.get("eewId") == quake_key(prev)

    def _left(self, event):
        """What is left of the hold when this quake is up now: a late report never cuts it short."""
        up = self.active()
        return up["expiresAt"] - _now() if up and self._follows(event, up) else 0.0

    def _its_eew(self, event):
        """The record of the EEW that announced this 地震情報's quake, or None. Several can
        fall into its minute (a foreshock's 予報, another region's): not one that named other
        prefectures only, then the one closest in intensity. And none that began a moment ago:
        JMA's first 震度速報 takes a minute and a half, so this report is about a quake before
        it and must not take its 警報 down."""
        held = self._held(event) or {}
        scale = max(_scale(event), _scale(held))           # a 震源に関する情報 has none of its own
        felt = {r["name"] for e in (event, held) for r in e.get("regions") or []}

        def misfit(k):
            named = {r["name"] for r in k["last"].get("regions") or []}
            return (bool(felt and named) and felt.isdisjoint(named),
                    abs(max(0, _scale(k["last"])) - scale) if scale >= 0 else 0,
                    same_quake(k["last"], event))
        return min((k for k in self._eews.values() if k["last"] and not k["closed"]
                    and same_quake(k["last"], event) is not None
                    and _now() - (_jst(k["last"].get("originTime")) or 0) >= 45), key=misfit, default=None)

    def _held(self, event):
        """What is known of this quake from its earlier reports."""
        return next((e for e in self._quakes if quake_key(e) == quake_key(event) and not _another_quake(event, e)), None)

    def _supersedes(self, event):
        """Should `event` become what /api/earthquake/current and the replay-on-
        connect hand out? `current` is what a tablet that reboots, reconnects or
        polls mid-hold gets to see, so it must stay the STRONGEST live picture:

        - a follow-up of the same quake wins unless it carries no intensity (a 551
          without one never takes a screen over, quake.js) — and so does the 地震情報
          of the quake whose EEW is up, even when it measured less than was predicted;
        - a different quake only wins if it is at least as strong: a 震度2
          aftershock 40 s into a 震度6弱 hold must not hide the big one. As on the
          screen (outranks() in quake.js): a 警報 beats any 予報 and yields only to
          something stronger, and a tsunami alarm beats whatever only shook.
        Every bulletin still reaches the tablets live via on_event; this only
        governs the replay/poll snapshot.
        """
        prev = self.active()
        if prev is None:
            return True
        alarm = bool(event.get("tsunamiAlarm"))
        if self._follows(event, prev):
            return _scale(event) >= 0 or alarm
        eews = event["kind"] == prev["kind"] == "eew"
        if eews and _is_warning(event) != _is_warning(prev):
            return _is_warning(event)
        if eews or _is_warning(prev):
            return _scale(event) > _scale(prev)     # what is about to shake beats what has
        if prev.get("tsunamiAlarm") and not alarm and not _is_warning(event):
            return False
        return alarm or _scale(event) >= _scale(prev)

    def knows(self, event):
        """Does this report add nothing to what we already have of its quake?

        For the fallback: a quake P2P delivered before it went down must not be replayed
        as breaking news when JMA reports it a minute later — but a follow-up that brings
        the epicentre, a higher intensity or a tsunami warning is news.
        """
        held = self._held(event) if quake_key(event) else None
        if held is None:
            return False
        return not (
            (_located(event) and not _measured(held))
            or _scale(event) > _scale(held)
            or (event.get("tsunami") in TSUNAMI_IN_FORCE and held.get("tsunami") not in TSUNAMI_IN_FORCE))

    # ---- 津波予報 ----------------------------------------------------------
    _RANK = {"Watch": 1, "Warning": 2, "MajorWarning": 3}

    def _judge_tsunami(self, event, news=True):
        """Give a 地震情報 the grade in force, and decide whether it takes every screen
        over for the tsunami alone (`tsunamiAlarm`).

        A 551 only says that *some* 津波予報 is out ("Warning" is P2P's 種類不明): the
        grade is in the 552. And every report issued while one is in force repeats it, so
        after a great quake each small aftershock would seize the screens for hours: the
        alarm goes to the quake that brought it, and again only when the grade rises.
        Returns True when this is that news. `news=False` only labels: an alarm counts as
        given once it is on the screens, so whoever cannot show it now must not use it up.
        """
        event.pop("tsunamiGrade", None)
        if self.tsunami and event.get("tsunami") in TSUNAMI_IN_FORCE | TSUNAMI_OPEN:
            event["tsunamiGrade"] = self.tsunami["grade"]
        elif event.get("tsunami") == "MajorWarning":
            event["tsunamiGrade"] = "MajorWarning"
        rank = 0
        if event.get("tsunami") in ("Warning", "MajorWarning"):
            rank = self._RANK.get(event.get("tsunamiGrade"), 2)
        last, _, at = self._tsunami_alarm
        raised = news and rank >= 2 and (rank > last or _now() - at > 24 * 3600)
        if raised:
            self._tsunami_alarm = (rank, quake_key(event), _now())
            self._alarm_until = _now() + self.hold
            self._tsunami_quake = event
        # its next reports share the takeover, not start another: a revised magnitude comes hours later
        event["tsunamiAlarm"] = rank >= 2 and self._tsunami_alarm[1] == quake_key(event) and _now() < self._alarm_until
        return raised

    async def set_tsunami(self, tsunami):
        """A 552: the 津波予報 now in force (None: none)."""
        self._tsunami_heard = _now()
        await self._answer_tsunami(self._note_tsunami(tsunami))

    def _note_tsunami(self, tsunami):
        """From here on every report is judged by this. Returns whether it is a change."""
        changed = tsunami != self.tsunami
        self.tsunami, self.tsunami_known, self._tsunami_told = tsunami, True, True
        self._tsunami_seq += 1
        if tsunami:
            rank, quake, _ = self._tsunami_alarm
            self._tsunami_alarm = (min(rank, self._RANK[tsunami["grade"]]), quake, _now())   # lowered: the next rise is news
        return changed

    async def _answer_tsunami(self, changed):
        """Tell the quake that waits for the 津波予報 — in place when it is on the screens;
        a warning (or a higher one) takes them over afresh, for a full hold, however long
        after the quake it comes. on_tsunami keeps the banner."""
        up = self.active()
        up = up if up and up["kind"] == "quake" else None
        before = up and dict(up)
        if self.tsunami is None:
            # Nothing new, yet the quake on screen speaks of a 津波予報: its 552 is still
            # under way, so leave that one be.
            spared = quake_key(up) if up and not changed else None
            if self._tsunami_alarm[1] != spared:
                self._tsunami_alarm, self._tsunami_quake = (0, "", 0.0), None
            for e in self._quakes + ([up] if up else []):
                if quake_key(e) != spared:
                    self._settle(e)
        else:
            quake = self._tsunami_source()
            known = self._quakes + [e for e in (up, quake) if e]
            if quake:
                self._tsunami_quake = quake
                for e in known:
                    if _event_base(e) == _event_base(quake) and e.get("tsunami") not in TSUNAMI_IN_FORCE:
                        e["tsunami"] = "Warning"           # 調査中 until now: this is the answer
            for e in known:
                self._judge_tsunami(e, news=False)
            if quake and self._due():
                if self._must_wait(quake):
                    self._ask_again()
                else:
                    self._judge_tsunami(quake)
                    for e in known:
                        self._judge_tsunami(e, news=False)
                    if not up or _event_base(up) != _event_base(quake):
                        up = quake
                    self.current = up = {**up, "expiresAt": _now() + self.hold}
        if up and up != before:
            await self._tell(up)
        if changed and self.on_tsunami:
            await self.on_tsunami(self.tsunami)

    def _due(self):
        """Has the warning in force not been given to the screens yet?"""
        return bool(self.tsunami) and self._RANK[self.tsunami["grade"]] > max(1, self._tsunami_alarm[0])

    def _tsunami_source(self, event=None):
        """The quake the 津波予報 in force is about: the biggest of today's that wait for an
        answer or are under one. (`event`: a report that is not in the list yet.) JMA needs two
        minutes at least, so not one that began within the last. None: it has not been reported
        yet, and its own 地震情報 will raise the alarm."""
        quakes = [e for e in self._quakes if not (event and self._follows(event, e))] + ([event] if event else [])
        put = self._tsunami_quake
        if put and not any(_event_base(e) == _event_base(put) for e in quakes):
            quakes.append(put)
        best = None
        for e in sorted(quakes, key=lambda e: e.get("originTime") or ""):
            before = self.tsunami["ts"] - (_jst(e.get("originTime")) or 0)
            if e.get("tsunami") in TSUNAMI_IN_FORCE | TSUNAMI_OPEN and 60 <= before < 24 * 3600 \
                    and (best is None or _as_big(e, best)):
                best = e
        return best

    def _must_wait(self, quake):
        """Is an EEW of another quake up that goes before a tsunami alarm for this one? A 警報
        at least as strong does; so does a big quake's that began a minute or more before the
        552 was issued, for the 552 may well be about that one."""
        up = self.active()
        if not up or up["kind"] != "eew" or _eew_of(up, quake):
            return False
        if not self._supersedes({**quake, "tsunamiAlarm": True}):
            return True
        began = _jst(up.get("originTime")) or 0
        return bool(self.tsunami) and _magnitude(up) >= 6 \
            and (_jst(quake.get("originTime")) or 0) < began <= self.tsunami["ts"] - 60

    ASK_AGAIN = 1.0

    def _ask_again(self):
        """Raise the alarm that had to wait as soon as the EEW before it is over."""
        async def ask():
            free = 0
            while free < 2:                        # twice: the tablets' own hold may end a moment later
                await asyncio.sleep(self.ASK_AGAIN)
                quake = self.tsunami and self._tsunami_source()
                free = 0 if quake and self._must_wait(quake) else free + 1
            if self.tsunami:
                await self._answer_tsunami(False)

        if self._asking is None or self._asking.done():
            self._asking = asyncio.create_task(ask())

    async def _tell(self, event):
        """Send an event out again, with what is left of its hold."""
        await self.on_event({**event, "holdFor": max(1, round(event["expiresAt"] - _now()))})

    @staticmethod
    def _settle(event):
        """No 津波予報 is in force any more: a report that spoke of one says so."""
        event.pop("tsunamiGrade", None)
        if event.get("tsunami") in TSUNAMI_IN_FORCE:
            event["tsunami"] = "Lifted"

    # ---- catching up over REST ---------------------------------------------
    def _mark_delivered(self, mid, issued):
        self._delivered[mid] = issued or 0
        while len(self._delivered) > 300:
            self._delivered.popitem(last=False)

    async def refresh(self):
        """What the socket did not deliver: at startup, after each gap, and now and then.
        The bulletins of a quake are folded into one; it goes to the screens for what is
        left of the newest one's hold, or, when that is over, only into the 🗾 list.
        Raises when P2P's REST API does not answer."""
        seq = self._tsunami_seq
        lagging = _now() - self._tsunami_heard < 60           # REST may not list what the socket has just sent
        tsunami, messages = await asyncio.gather(
            fetch_tsunami(back=1 if self._tsunami_told else 20), fetch_history(self.recent_cap * 10),     # a big quake alone fills eight or more
            return_exceptions=True)
        # …unless a 552 came in meanwhile, or just before
        fetched = not isinstance(tsunami, BaseException) and seq == self._tsunami_seq and not lagging
        if fetched:                            # first, so that the reports are judged by it
            tsunami, since = tsunami
            if not self._tsunami_told and tsunami and _now() - since >= self.hold:
                # in force since before we started: known to the household, not news
                self._tsunami_alarm = (self._RANK[tsunami["grade"]], "", _now())
            changed = self._note_tsunami(tsunami)
        quakes = []
        for msg in messages if not isinstance(messages, BaseException) else ():
            try:
                event = normalize_quake(msg)
            except Exception:
                continue                       # one bad row must not lose the whole history
            reports = next((q for q in quakes if quake_key(q[-1][0]) == quake_key(event)
                            and not _another_quake(event, q[-1][0])), None)
            if reports is None:
                quakes.append(reports := [])
            reports.append((event, _jst(msg.get("time")) or 0))
        for reports in sorted(quakes, key=lambda q: q[-1][1]):
            ids = [e["id"] for e, _ in reports]
            if all(mid in self._delivered for mid in ids):
                continue
            whole = None
            for event, issued in reports:      # oldest first: the order in which they complete each other
                self._mark_delivered(event["id"], issued)
                whole = _complete(event, whole)
            held, age = self._held(whole), max(0.001, _now() - issued)
            if held and held["id"] not in ids and self.knows(whole):
                # The fallback, or a report REST does not list yet, has said as much.
                if self._delivered.get(held["id"], 0) >= issued:
                    continue
                age = math.inf                 # newer, but nothing to take a screen over for
            await self.publish(whole, age=age)
        if fetched and self.tsunami == tsunami:
            await self._answer_tsunami(changed)
        elif self._due():                      # the 552 was there first, its quake only now
            await self._answer_tsunami(False)
        for failed in (messages, tsunami):
            if isinstance(failed, BaseException):
                raise failed

    async def gap_or(self, seconds):
        """Return when the live feed is back after a gap, or after `seconds`."""
        try:
            await asyncio.wait_for(self._relinked.wait(), seconds)
        except asyncio.TimeoutError:
            pass
        self._relinked.clear()
