"""Fetch and normalize weather from the 気象庁 (JMA) free forecast API."""
import datetime
import math

import httpx

from condget import get_if_changed

FORECAST_URL = "https://www.jma.go.jp/bosai/forecast/data/forecast/{area}.json"
# AMeDAS observations: the newest 10-minute slot, then that station's 3-hour file.
AMEDAS_LATEST_URL = "https://www.jma.go.jp/bosai/amedas/data/latest_time.txt"
AMEDAS_POINT_URL = "https://www.jma.go.jp/bosai/amedas/data/point/{code}/{block}.json"
OBSERVATION_MAX_AGE = datetime.timedelta(minutes=40)   # an older "current" temperature is not current
JST = datetime.timezone(datetime.timedelta(hours=9))

# JMA weather code -> (icon, JP label): every code 気象庁's own forecast page knows
# (its TELOPS table). An icon is a small spec that frontend/icons.js draws:
#   "sun"  one kind ・ "sun+cloud"  時々 / 一時 ・ "sun>rain"  後
# kinds: sun moon cloud rain heavy storm snow blizzard sleet thunder fog
WEATHER_CODES = {
    "100": ("sun", "晴"), "101": ("sun+cloud", "晴時々曇"), "102": ("sun+rain", "晴一時雨"),
    "103": ("sun+rain", "晴時々雨"), "104": ("sun+snow", "晴一時雪"), "105": ("sun+snow", "晴時々雪"),
    "106": ("sun+sleet", "晴一時雨か雪"), "107": ("sun+sleet", "晴時々雨か雪"),
    "108": ("sun+thunder", "晴一時雨か雷雨"), "110": ("sun>cloud", "晴後時々曇"),
    "111": ("sun>cloud", "晴後曇"), "112": ("sun>rain", "晴後一時雨"), "113": ("sun>rain", "晴後時々雨"),
    "114": ("sun>rain", "晴後雨"), "115": ("sun>snow", "晴後一時雪"), "116": ("sun>snow", "晴後時々雪"),
    "117": ("sun>snow", "晴後雪"), "118": ("sun>sleet", "晴後雨か雪"), "119": ("sun>thunder", "晴後雨か雷雨"),
    "120": ("sun+rain", "晴朝夕一時雨"), "121": ("sun+rain", "晴朝の内一時雨"),
    "122": ("sun>rain", "晴夕方一時雨"), "123": ("sun+thunder", "晴山沿い雷雨"), "124": ("sun", "晴山沿い雪"),
    "125": ("sun>thunder", "晴午後は雷雨"), "126": ("sun>rain", "晴昼頃から雨"),
    "127": ("sun>rain", "晴夕方から雨"), "128": ("sun>rain", "晴夜は雨"), "130": ("fog>sun", "朝の内霧後晴"),
    "131": ("fog>sun", "晴明け方霧"), "132": ("sun+cloud", "晴朝夕曇"), "140": ("sun+thunder", "晴時々雷雨"),
    "160": ("sun+sleet", "晴一時雪か雨"), "170": ("sun+sleet", "晴時々雪か雨"),
    "181": ("sun>sleet", "晴後雪か雨"), "200": ("cloud", "曇"), "201": ("cloud+sun", "曇時々晴"),
    "202": ("cloud+rain", "曇一時雨"), "203": ("cloud+rain", "曇時々雨"), "204": ("cloud+snow", "曇一時雪"),
    "205": ("cloud+snow", "曇時々雪"), "206": ("cloud+sleet", "曇一時雨か雪"),
    "207": ("cloud+sleet", "曇時々雨か雪"), "208": ("cloud+thunder", "曇一時雨か雷雨"), "209": ("fog", "霧"),
    "210": ("cloud>sun", "曇後時々晴"), "211": ("cloud>sun", "曇後晴"), "212": ("cloud>rain", "曇後一時雨"),
    "213": ("cloud>rain", "曇後時々雨"), "214": ("cloud>rain", "曇後雨"), "215": ("cloud>snow", "曇後一時雪"),
    "216": ("cloud>snow", "曇後時々雪"), "217": ("cloud>snow", "曇後雪"), "218": ("cloud>sleet", "曇後雨か雪"),
    "219": ("cloud>thunder", "曇後雨か雷雨"), "220": ("cloud+rain", "曇朝夕一時雨"),
    "221": ("cloud+rain", "曇朝の内一時雨"), "222": ("cloud>rain", "曇夕方一時雨"),
    "223": ("cloud+sun", "曇日中時々晴"), "224": ("cloud>rain", "曇昼頃から雨"),
    "225": ("cloud>rain", "曇夕方から雨"), "226": ("cloud>rain", "曇夜は雨"),
    "228": ("cloud>snow", "曇昼頃から雪"), "229": ("cloud>snow", "曇夕方から雪"),
    "230": ("cloud>snow", "曇夜は雪"), "231": ("fog", "曇（海上は霧）"), "240": ("cloud+thunder", "曇時々雷雨"),
    "250": ("cloud+snow", "曇時々雷雪"), "260": ("cloud+sleet", "曇一時雪か雨"),
    "270": ("cloud+sleet", "曇時々雪か雨"), "281": ("cloud>sleet", "曇後雪か雨"), "300": ("rain", "雨"),
    "301": ("rain+sun", "雨時々晴"), "302": ("rain+cloud", "雨時々止む"), "303": ("rain+snow", "雨時々雪"),
    "304": ("sleet", "雨か雪"), "306": ("heavy", "大雨"), "308": ("storm", "暴風雨"),
    "309": ("rain+snow", "雨一時雪"), "311": ("rain>sun", "雨後晴"), "313": ("rain>cloud", "雨後曇"),
    "314": ("rain>snow", "雨後時々雪"), "315": ("rain>snow", "雨後雪"), "316": ("sleet>sun", "雨か雪後晴"),
    "317": ("sleet>cloud", "雨か雪後曇"), "320": ("rain>sun", "朝の内雨後晴"),
    "321": ("rain>cloud", "朝の内雨後曇"), "322": ("rain+snow", "雨朝晩一時雪"),
    "323": ("rain>sun", "雨昼頃から晴"), "324": ("rain>sun", "雨夕方から晴"), "325": ("rain>sun", "雨夜は晴"),
    "326": ("rain>snow", "雨夕方から雪"), "327": ("rain>snow", "雨夜は雪"), "328": ("heavy", "雨一時強く"),
    "329": ("sleet", "雨一時みぞれ"), "340": ("sleet", "雪か雨"), "350": ("thunder", "雷雨"),
    "361": ("sleet>sun", "雪か雨後晴"), "371": ("sleet>cloud", "雪か雨後曇"), "400": ("snow", "雪"),
    "401": ("snow+sun", "雪時々晴"), "402": ("snow+cloud", "雪時々止む"), "403": ("snow+rain", "雪時々雨"),
    "405": ("snow", "大雪"), "406": ("blizzard", "風雪強い"), "407": ("blizzard", "暴風雪"),
    "409": ("snow+rain", "雪一時雨"), "411": ("snow>sun", "雪後晴"), "413": ("snow>cloud", "雪後曇"),
    "414": ("snow>rain", "雪後雨"), "420": ("snow>sun", "朝の内雪後晴"), "421": ("snow>cloud", "朝の内雪後曇"),
    "422": ("snow>rain", "雪昼頃から雨"), "423": ("snow>rain", "雪夕方から雨"), "425": ("snow", "雪一時強く"),
    "426": ("snow>sleet", "雪後みぞれ"), "427": ("snow+sleet", "雪一時みぞれ"), "450": ("thunder", "雷雪"),
}
FALLBACK = {"1": ("sun", "晴"), "2": ("cloud", "曇"), "3": ("rain", "雨"), "4": ("snow", "雪")}
WEEKDAY_JA = ["月", "火", "水", "木", "金", "土", "日"]


def _icon(code):
    code = str(code or "")
    if code in WEATHER_CODES:
        return WEATHER_CODES[code]
    return FALLBACK.get(code[:1], ("", "—"))


def int_at(seq, i):
    """seq[i] as an int, or None for missing / blank / non-numeric."""
    try:
        v = seq[i]
        if v in ("", None):
            return None
        return int(float(v))
    except (IndexError, ValueError, TypeError):
        return None


def date_labels(iso):
    d = datetime.date.fromisoformat(iso[:10])
    return {"md": f"{d.month}/{d.day}", "weekday": WEEKDAY_JA[d.weekday()]}


def _ints(pairs):
    """[(when, raw)] -> {date: [int, …]}, dropping blanks and non-numeric values.

    Converts BEFORE inserting: `setdefault(d, []).append(int(x))` would leave an
    empty list behind whenever int() raised, and a later max() on it would blow up
    the whole forecast parse.
    """
    out = {}
    for when, raw in pairs:
        if raw in ("", None):
            continue
        try:
            v = int(float(raw))
        except (ValueError, TypeError):
            continue
        out.setdefault(str(when)[:10], []).append(v)
    return out


# JMA keys the two halves of a forecast differently:
#   weather / pops  -> class10 sub-region codes  (東京地方 130010, 愛知西部 230010)
#   temps           -> AMeDAS observatory codes  (東京 44132, 名古屋 51106)
# so they need different lookups. Both fall back to the first area, which is the
# prefecture's principal region/observatory — right for every city in CITIES, and
# the only sane guess for one whose sub-region JMA doesn't list separately.
def _pick_area(areas, field, want):
    areas = [a for a in (areas or []) if isinstance(a, dict)]
    for a in areas:
        if (a.get("area") or {}).get(field) == want:
            return a
    return areas[0] if areas else {}      # no match / no areas → no-data dict, never an IndexError


def _match_area(areas, code):
    """Sub-region by class10 code (weather + precip probability series)."""
    return _pick_area(areas, "code", code)


def _match_station(areas, city_name):
    """Observatory by name (temperature series — coded, not class10-coded)."""
    return _pick_area(areas, "name", city_name)


# JMA publishes today's high only while it is still a forecast: by ~17:00 JST the
# short-term series has rolled over to tomorrow and today's number is simply gone
# (the low comes from AMeDAS, which can miss a beat too; the AMeDAS high is folded
# in after the memo, fresh each fetch). Remember the last ones
# we saw (per city, per JST day) so the today card
# keeps showing the real daily high/low for the rest of the day instead of blanking
# — otherwise the frontend falls back to the hourly strip, which starts at the
# current hour and so reports the *evening* peak as "today's high".
_today_temp_memo = {}   # city id -> {"date": "YYYY-MM-DD", "tempMax", "tempMin", "forecastMin": int|None}


def _today_memo(cfg):
    date = datetime.datetime.now(JST).date().isoformat()
    memo = _today_temp_memo.get(cfg["id"])
    if not memo or memo["date"] != date:            # new JST day → forget yesterday's
        memo = {"date": date, "tempMax": None, "tempMin": None, "forecastMin": None}
        _today_temp_memo[cfg["id"]] = memo
    return memo


def _apply_today_temp_memo(cfg, today):
    memo = _today_memo(cfg)
    for key in ("tempMax", "tempMin"):
        if today.get(key) is not None:
            memo[key] = today[key]
        elif memo[key] is not None:
            today[key] = memo[key]


# Before sunrise the lowest temperature *so far* is not the day's low: at 00:30 the
# card would read 5° on a morning that is heading for 1°. Yesterday's 17:00 issue —
# the current one until 05:00 — does carry a forecast low for today, so until this
# hour the lower of the two counts; after it the observed low stands alone.
FORECAST_LOW_UNTIL = 9


def _todays_low(cfg, forecast, observed):
    memo = _today_memo(cfg)
    if forecast is not None:
        memo["forecastMin"] = forecast
    if datetime.datetime.now(JST).hour >= FORECAST_LOW_UNTIL:
        return observed
    # memo["tempMin"]: once −1° has been measured, a missed observation does not undo it
    known = [v for v in (memo["forecastMin"], observed, memo["tempMin"]) if v is not None]
    return min(known) if known else None


async def fetch_weather(cfg, weekly_count=6):
    url = FORECAST_URL.format(area=cfg["area_code"])
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "hiyori/1.0"}) as client:
        r = await client.get(url)
        r.raise_for_status()
        data = r.json()
        result = _parse(data, cfg)
        obs = await _observed(client, _station_code(data, cfg))
    obs_max = obs["max"]
    result["weekly"] = result["weekly"][:weekly_count]   # fixed length (JMA gives 6–7)
    today = result["today"]
    today["now"] = obs["now"]
    today["tempMin"] = _todays_low(cfg, today.pop("forecastMin"), obs["min"])
    _apply_today_temp_memo(cfg, today)
    # The day's real high is at least what was already measured: a forecast can
    # undershoot, and a cold front makes midnight the warmest hour — "11° / 14°".
    if obs_max is not None and (today["tempMax"] is None or obs_max > today["tempMax"]):
        today["tempMax"] = obs_max
    return result


_SKY = ("晴れ", "くもり", "雨", "雪", "みぞれ", "霧")
_PARTICLES = {"か", "で", "を", "も", "の", "と", "に", "から", "まで", "または", "まじり"}


def _phrases(raw):
    """JMA puts a full-width space after every word (「昼前　から　時々　くもり」), which
    reads awkwardly; with none at all a long text is one unbroken run. Keep only the
    ones where a new phrase begins: after a kind of weather, and before 所により."""
    out = prev = ""
    for word in raw.split():
        if prev and (word.startswith("所により") or (prev.endswith(_SKY) and word not in _PARTICLES)):
            out += " "
        out += word
        prev = word
    return out


def _parse(data, cfg, today=None):
    """`today` (ISO date, JST) is injectable so a captured response can be parsed
    as of the day it was captured — otherwise every fixture goes stale the day
    after it is recorded, and the weekly strip "empties" for no real reason."""
    today = today or datetime.datetime.now(JST).date().isoformat()
    short = data[0]
    ts = short["timeSeries"]

    warea = _match_area(ts[0]["areas"], cfg["class10_code"])
    # Today's slot, by date: from midnight until the 05:00 issue the current one is
    # still yesterday's 17:00 issue, whose slot 0 is *last night* (observed: a 🌧️
    # "雨夜のはじめ頃くもり" card at 03:00 on a 曇時々晴 day).
    days = [str(d)[:10] for d in (ts[0].get("timeDefines") or [])]
    i = days.index(today) if today in days else 0

    def pick(key):
        v = warea.get(key) or []
        return v[i] if i < len(v) else ""
    code0 = pick("weatherCodes") or ""                       # element may be null
    icon0, short0 = _icon(code0)
    text0 = _phrases(pick("weathers") or "") or short0
    tmax, tmin = _today_temps(ts, cfg, today)

    result = {
        "city": cfg["city_name"],
        "updated": datetime.datetime.now(JST).isoformat(timespec="minutes"),
        "today": {
            "code": code0, "icon": icon0, "text": text0,
            "pop": _today_pop(ts, cfg, today),
            "pops": _next_pops(ts, cfg),
            # fetch_weather turns forecastMin + the AMeDAS observation into tempMin
            "tempMax": tmax, "tempMin": None, "forecastMin": tmin,
        },
        "weekly": _weekly(data[1], cfg, today) if len(data) > 1 else [],
    }
    # JMA's weekly series often lacks tomorrow's temps — fill from the short-term forecast.
    st = _shortterm_temps(ts, cfg)
    stp = _shortterm_pops(ts, cfg)
    # It is also issued at 11:00 and 17:00 only: from the 05:00 short-term issue until
    # then, tomorrow's row there is yesterday evening's, and the newer forecast wins.
    if len(data) > 1 and str(short.get("reportDatetime")) > str((data[1] or {}).get("reportDatetime")):
        codes = dict(zip(days, warea.get("weatherCodes") or []))
        for d in result["weekly"][:1]:
            if codes.get(d["date"]):
                d["code"] = codes[d["date"]]
                d["icon"], d["text"] = _icon(d["code"])
            hi, lo = st.get(d["date"], (None, None))
            if hi is not None and hi != lo:              # both of the day's values are there
                d["tempMax"], d["tempMin"] = hi, lo
            d["pop"] = stp.get(d["date"], d["pop"])
    for d in result["weekly"]:
        if d["date"] in st:
            mx, mn = st[d["date"]]
            if d["tempMax"] is None:
                d["tempMax"] = mx
            if d["tempMin"] is None:
                d["tempMin"] = mn
        if d["pop"] is None and d["date"] in stp:
            d["pop"] = stp[d["date"]]
    return result


def _pops_by_date(ts, cfg):
    """date -> [precip probability, …] from the short-term 6-hourly series."""
    if len(ts) < 2:
        return {}
    block = ts[1]
    area = _match_area(block.get("areas"), cfg["class10_code"])
    return _ints(zip(block.get("timeDefines", []), area.get("pops", [])))


def _shortterm_pops(ts, cfg):
    """date -> max precip probability from the short-term 6-hourly series."""
    return {date: max(v) for date, v in _pops_by_date(ts, cfg).items()}


def _shortterm_temps(ts, cfg):
    """date -> (max, min) from the short-term temp series (today + next ~2 days)."""
    if len(ts) < 3:
        return {}
    block = ts[2]
    area = _match_station(block.get("areas"), cfg["city_name"])
    by_date = _ints(zip(block.get("timeDefines", []), area.get("temps", [])))
    return {date: (max(v), min(v)) for date, v in by_date.items()}


def _today_pop(ts, cfg, today):
    """Today's 降水確率: the highest of today's remaining 6-hour blocks. Once JMA has
    rolled the series over to tomorrow, fall back to the earliest block it still has
    (better than a blank) — the card shows the nearest meaningful figure either way."""
    by_date = _pops_by_date(ts, cfg)
    if today in by_date:
        return max(by_date[today])
    nxt = [by_date[d] for d in sorted(by_date) if d > today]
    return nxt[0][0] if nxt else None


def _next_pops(ts, cfg, now=None, count=4):
    """[{"from", "to", "pop"}]: the 6-hour blocks of 降水確率 from the one we are in,
    `count` at most, running on into tomorrow (hours of the day, 24 = midnight)."""
    now = now or datetime.datetime.now(JST)
    if len(ts) < 2:
        return []
    area = _match_area(ts[1].get("areas"), cfg["class10_code"])
    out = []
    for when, raw in zip(ts[1].get("timeDefines") or [], area.get("pops") or []):
        try:
            t, pop = datetime.datetime.fromisoformat(when), int(raw)
            over = t + datetime.timedelta(hours=6) <= now
        except (TypeError, ValueError):
            continue
        if not over:
            out.append({"from": t.hour, "to": t.hour + 6, "pop": pop})
    return out[:count]


def _today_temps(ts, cfg, today):
    """(max, min) JMA forecasts for today. By day it fills today's low with a copy of
    the high (11:00 issue: temps ["20", "20", …]): that is no forecast, so None."""
    hi, lo = _shortterm_temps(ts, cfg).get(today, (None, None))
    return hi, lo if lo != hi else None


def _station_code(data, cfg):
    """The AMeDAS station behind the forecast's temperature series (東京 → 44132)."""
    try:
        return _match_station(data[0]["timeSeries"][2]["areas"], cfg["city_name"])["area"]["code"]
    except (LookupError, TypeError):
        return None


async def _observed(client, code):
    """What the AMeDAS station measures: {"now": {temp, humidity, wind, time} | None,
    "max", "min"} — the latest reading, and the highest / lowest temperature so far
    today, rounded °C. Any part is None when unknown. An observation failure must
    never cost the forecast: the memo or the hourly strip covers the gap."""
    none = {"now": None, "max": None, "min": None}
    if not code:
        return none
    try:
        r = await client.get(AMEDAS_LATEST_URL)
        r.raise_for_status()
        t = datetime.datetime.fromisoformat(r.text.strip()).astimezone(JST)
        if datetime.datetime.now(JST) - t > OBSERVATION_MAX_AGE:
            return none
        r = await client.get(AMEDAS_POINT_URL.format(code=code, block=f"{t:%Y%m%d}_{t.hour // 3 * 3:02d}"))
        r.raise_for_status()
        slot = r.json().get(f"{t:%Y%m%d%H%M}00", {})

        def value(key):
            v = (slot.get(key) or [None])[0]
            return v if isinstance(v, (int, float)) else None

        def whole(key):
            v = value(key)
            return None if v is None else int(math.floor(v + 0.5))
        out = dict(none)
        if value("temp") is not None:
            out["now"] = {"temp": value("temp"), "humidity": value("humidity"), "wind": value("wind"),
                          "time": f"{t:%H:%M}"}
        # JMA's day ends at 24:00, so the 00:00 slot still carries yesterday's extremes.
        if t.date() == datetime.datetime.now(JST).date() and (t.hour, t.minute) != (0, 0):
            out["max"], out["min"] = whole("maxTemp"), whole("minTemp")
        return out
    except (httpx.HTTPError, ValueError, AttributeError, TypeError, LookupError):
        return none


def _weekly(week, cfg, today):
    try:
        w0, w1 = week["timeSeries"][0], week["timeSeries"][1]
        # weekly regroups into coarser class10 areas (東京地方 + 伊豆諸島 as one), so a
        # city's exact sub-region may be absent — both lookups fall back to the first.
        a0 = _match_area(w0["areas"], cfg["class10_code"])
        a1 = _match_station(w1["areas"], cfg["city_name"])
        if not a0 or not a1:                      # empty areas → no weekly, keep today's card
            return []
    except (KeyError, IndexError, TypeError):     # degrade to no-weekly, keep today's card
        return []
    defs = w0.get("timeDefines", [])
    codes = a0.get("weatherCodes", [])
    pops = a0.get("pops", [])
    tmin = a1.get("tempsMin", [])
    tmax = a1.get("tempsMax", [])
    out = []
    for i, dt in enumerate(defs):
        if dt[:10] <= today:      # skip today (shown in the big card) and past
            continue
        code = codes[i] if i < len(codes) else ""
        icon, short = _icon(code)
        out.append({
            "date": dt[:10], **date_labels(dt),
            "code": code, "icon": icon, "text": short,
            "pop": int_at(pops, i), "tempMin": int_at(tmin, i), "tempMax": int_at(tmax, i),
        })
    return out


# ---- Hourly forecast (met.no / yr.no) --------------------------------------
# JMA gives no hourly data, so today's hourly strip comes from met.no (free, no
# key). met.no requires a descriptive User-Agent and returns times in UTC.
MET_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
MET_UA = "hiyori/1.0 (github.com/hiyori-dashboard)"


# met.no symbol_code, minus its _day/_night suffix and "andthunder" -> (icon, JP label).
# The icon is a WEATHER_CODES-style spec; "sun" turns into "moon" at night.
_MET = {
    "clearsky": ("sun", "快晴"), "fair": ("sun", "晴"), "partlycloudy": ("sun+cloud", "晴時々曇"),
    "cloudy": ("cloud", "曇"), "fog": ("fog", "霧"),
}


def _met_icon(sym, night, mm=0):
    """met.no symbol_code -> (icon, short JP label), keyword-based for robustness. How
    hard it rains is read off `mm` (per hour): met.no says "heavy" from ~1 mm/h."""
    s = sym.partition("_")[0]
    if s in _MET:
        icon, text = _MET[s]
    elif "thunder" in s:
        icon, text = "thunder", "雷雨"
    elif "sleet" in s:
        icon, text = "sleet", "みぞれ"
    elif "snow" in s:
        icon, text = "snow", "雪"
    elif "showers" in s:
        icon, text = "sun+rain", "にわか雨"
    elif "rain" in s:
        icon, text = ("heavy", "強い雨") if mm >= 5 else ("rain", "雨") if mm >= 1 else ("cloud+rain", "弱い雨")
    else:
        return "", "—"
    return icon.replace("sun", "moon") if night else icon, text


# How much a symbol matters when a point stands for several hours: the wettest wins.
_MET_RANK = ("clearsky", "fair", "partlycloudy", "cloudy", "fog")


def _met_rank(sym, mm):
    s = sym.partition("_")[0]
    if not s:
        return (-1, 0)                   # no symbol for that hour: any other hour's is better
    return (1, mm) if s not in _MET_RANK else (0, _MET_RANK.index(s))


def _is_night(lat, lon, t):
    """Is the sun below the horizon at `t`? (declination + hour angle, good to a few
    minutes: it picks moon over sun and shades the strip, nothing finer)"""
    u = t.astimezone(datetime.timezone.utc)
    day = u.timetuple().tm_yday + (u.hour + u.minute / 60) / 24
    decl = math.radians(-23.44) * math.cos(2 * math.pi * (day + 9) / 365.25)
    b = 2 * math.pi * (day - 81) / 364
    eot = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)            # minutes
    hour_angle = math.radians(((u.hour * 60 + u.minute + eot) / 4 + lon - 180) % 360)
    la = math.radians(lat)
    return math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(hour_angle) < -0.0145


# met.no's terms ask polling clients to send If-Modified-Since (they hand back
# Last-Modified/Expires on every response) and throttle those that don't. Keep the
# validators and the last body per city; a 304 re-slices the cached forecast for
# the current hour instead of downloading ~200 KB again.
_met_cache = {}   # city id -> {"cond": {...}, "data": raw json}


async def fetch_hourly(cfg):
    """met.no's forecast document for the city; hourly_points() picks the strip from it."""
    entry = _met_cache.setdefault(cfg["id"], {"cond": {}, "data": None})
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": MET_UA},
                                 params={"lat": cfg["lat"], "lon": cfg["lon"]}) as client:
        r = await get_if_changed(client, MET_URL, entry["cond"])
    if r is None:                        # 304: the forecast we have is still current
        if entry["data"] is None:        # validators but no body (a previous parse failed): start over
            entry["cond"].clear()
            raise ValueError("met.no answered 304 but no forecast is cached")
    else:
        try:
            data = r.json()
            # The strip is cut per request, outside the feed's last-good guard: a document
            # it cannot read (or an empty one) must fail here, not on every tablet.
            if not data["properties"]["timeseries"]:
                raise ValueError("no hours")
            hourly_points(data, cfg, count=24)       # every hour the strip can show
            entry["data"] = data
        except (ValueError, LookupError, TypeError, AttributeError) as e:
            entry["cond"].clear()        # don't let a 304 next time stand in for a body we never had
            raise ValueError(f"unusable met.no document ({type(e).__name__}: {e})") from e
    return entry["data"]


def hourly_points(data, cfg, count=12, step=1, now=None):
    """`count` forecast points from the current hour, every `step` hours (rolling;
    may cross midnight). e.g. count=12, step=2 → a full day at 2-hour intervals.
    Picked per request, not per fetch: the first point is 「今」 on the tablets, and a
    cached one would be an hour behind — or many, through a met.no outage."""
    if not data:
        return []
    cur = (now or datetime.datetime.now(JST)).replace(minute=0, second=0, microsecond=0)
    points = {}                              # whole hours from now -> that entry
    for e in data["properties"]["timeseries"]:
        t = datetime.datetime.fromisoformat(e["time"].replace("Z", "+00:00")).astimezone(JST)
        if t >= cur:
            points[round((t - cur).total_seconds() / 3600)] = (t, e["data"])
    out = []
    for ahead in range(0, count * step, step):
        if ahead not in points:
            continue
        t, d = points[ahead]
        # A point stands for all `step` hours it covers: rain in the odd hour between
        # two 2-hourly points must not go missing from the strip. Sum the amounts, and
        # let the wettest hour pick the icon.
        mm, best = 0.0, None
        for h in range(ahead, ahead + step):
            nxt = points[h][1].get("next_1_hours") if h in points else None
            if nxt is None:
                continue
            amount = (nxt.get("details") or {}).get("precipitation_amount") or 0
            sym = (nxt.get("summary") or {}).get("symbol_code", "")
            mm += amount
            if best is None or _met_rank(sym, amount) > _met_rank(*best):
                best = (sym, amount)
        if best is None:                     # past the hourly range: only a 6-hour outlook left
            nxt = d.get("next_6_hours") or {}
            best = ((nxt.get("summary") or {}).get("symbol_code", ""), 0)
        night = _is_night(cfg["lat"], cfg["lon"], t)
        icon, text = _met_icon(best[0], night, best[1])
        temp = d["instant"]["details"].get("air_temperature")
        out.append({
            "hour": t.hour,
            "temp": round(temp) if temp is not None else None,
            "icon": icon, "text": text, "night": night,
            "precip": round(mm, 1),
        })
    return out
