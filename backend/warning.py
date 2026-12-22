"""気象警報・注意報 in force for one city, from the 気象庁 (JMA) warning feed.

Since 2026-05-28 JMA issues them by 警戒レベル, with a new 危険警報 (Level 4), and
publishes them under data/r8/ — the old data/warning/{office}.json still answers 200
but has been frozen since that day. One file per forecast office holds one report per
family of phenomena (rain, landslide, wind …), each listing every municipality of the
office; a city's warnings are the active kinds of all of them together.

Not covered: 氾濫 (river flood) warnings, which JMA issues per river, not per city.
"""
import httpx

from condget import get_if_changed

URL = "https://www.jma.go.jp/bosai/warning/data/r8/{office}.json"
UA = {"User-Agent": "hiyori/1.0"}

# kind code -> (name, level, does its official name carry 「レベルN」). Table from JMA's
# own warning page. Levels: 2 注意報 / 3 警報 / 4 危険警報 / 5 特別警報 — for wind, snow,
# waves and the advisory-only kinds the number is ours (same colours, no 「レベル」).
KINDS = {
    "33": ("大雨特別警報", 5, True), "43": ("大雨危険警報", 4, True),
    "03": ("大雨警報", 3, True), "10": ("大雨注意報", 2, True),
    "39": ("土砂災害特別警報", 5, True), "49": ("土砂災害危険警報", 4, True),
    "09": ("土砂災害警報", 3, True), "29": ("土砂災害注意報", 2, True),
    "38": ("高潮特別警報", 5, True), "48": ("高潮危険警報", 4, True),
    "08": ("高潮警報", 3, True), "19": ("高潮注意報", 2, True),
    "35": ("暴風特別警報", 5, False), "05": ("暴風警報", 3, False), "15": ("強風注意報", 2, False),
    "32": ("暴風雪特別警報", 5, False), "02": ("暴風雪警報", 3, False), "13": ("風雪注意報", 2, False),
    "36": ("大雪特別警報", 5, False), "06": ("大雪警報", 3, False), "12": ("大雪注意報", 2, False),
    "37": ("波浪特別警報", 5, False), "07": ("波浪警報", 3, False), "16": ("波浪注意報", 2, False),
    "14": ("雷注意報", 2, False), "17": ("融雪注意報", 2, False), "20": ("濃霧注意報", 2, False),
    "21": ("乾燥注意報", 2, False), "22": ("なだれ注意報", 2, False), "23": ("低温注意報", 2, False),
    "24": ("霜注意報", 2, False), "25": ("着氷注意報", 2, False), "26": ("着雪注意報", 2, False),
}


def _kinds_of(report, cfg):
    """The kinds one report lists for the city, or None if it does not list the city.
    By municipality where configured (an advisory for 奥多摩 is not one for 新宿), else
    by forecast sub-region."""
    areas = report.get("warning") or {}
    for field, want in (("class20Items", cfg.get("city_code")), ("class10Items", cfg["class10_code"])):
        for item in areas.get(field) or []:
            if want and item.get("areaCode") == want:
                return item.get("kinds") or []
    return None


def parse(data, cfg):
    """[{code, name, level, leveled}] in force, most severe first. Raises ValueError
    when no report mentions the city at all: that is a broken or changed feed (as when
    the old one froze), and must not read as "no warnings"."""
    active, known = {}, False
    for report in data if isinstance(data, list) else []:
        kinds = _kinds_of(report, cfg)
        if kinds is None:
            continue
        known = True
        for k in kinds:
            code, status = str(k.get("code") or ""), k.get("status") or ""
            if not code or status == "解除":          # no code: 「発表警報・注意報はなし」
                continue
            # a kind added after this table was written still has to show up
            name, level, leveled = KINDS.get(code, ("気象警報・注意報", 2, False))
            active[code] = {"code": code, "name": name, "level": level, "leveled": leveled}
    if not known:
        raise ValueError(f"no report lists {cfg['id']}")
    return sorted(active.values(), key=lambda w: (-w["level"], w["code"]))


_cache = {}   # office -> {"cond": validators, "data": last body}


async def fetch_warnings(cfg):
    ent = _cache.setdefault(cfg["area_code"], {"cond": {}, "data": None})
    async with httpx.AsyncClient(timeout=15, headers=UA) as client:
        r = await get_if_changed(client, URL.format(office=cfg["area_code"]), ent["cond"])
    if r is not None:
        try:
            ent["data"] = r.json()
        except ValueError:
            ent["cond"].clear()          # don't let a 304 next time stand in for a body we never had
            raise
    return parse(ent["data"], cfg)
