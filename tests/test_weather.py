"""JMA forecast parsing and the met.no hourly strip.

JMA keys the halves of one response differently (class10 sub-region codes for
weather/precipitation, AMeDAS observatory codes for temperature) and drops today's
high/low partway through the day. Both have produced visible wrong numbers on the
dashboard, so both are pinned here.
"""
import asyncio
import datetime
import pathlib
import re
import types

import httpx
import pytest

import weather as W
from conftest import load_json


@pytest.fixture
def cfg():
    import config
    return config.CITIES[0]


# The JMA fixtures were captured on this day; parse them AS OF that day, or the
# weekly strip (which drops today and the past) empties as soon as the fixture ages.
CAPTURED = "2026-08-05"


@pytest.fixture
def at(monkeypatch):
    """at("2026-12-23T00:03") pins weather.py's clock (JST). Half of the module turns on
    the time of day: tests that read the wall clock passed at noon and failed at 00:03."""
    def pin(iso):
        now = datetime.datetime.fromisoformat(iso).replace(tzinfo=W.JST)

        class Frozen(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz)
        monkeypatch.setattr(W, "datetime", types.SimpleNamespace(
            datetime=Frozen, date=datetime.date, timedelta=datetime.timedelta, timezone=datetime.timezone))
        return now
    return pin


def serve(monkeypatch, handler):
    """Answer weather.py's requests with handler(request) -> httpx.Response."""
    real = httpx.AsyncClient
    monkeypatch.setattr(W.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


# --------------------------------------------------------------------------
# Whole-response parsing
# --------------------------------------------------------------------------
@pytest.mark.parametrize("city", ["tokyo", "nagoya", "naha"])
def test_parses_real_responses(city):
    import config
    cfg = next(c for c in config.CITIES if c["id"] == city)
    out = W._parse(load_json(f"jma_forecast_{city}.json"), cfg, today=CAPTURED)
    assert out["city"] == cfg["city_name"]
    assert out["today"]["icon"] and out["today"]["text"]
    assert out["weekly"], "weekly strip is empty"
    for day in out["weekly"]:
        assert len(day["date"]) == 10
        assert day["icon"]
        for key in ("tempMax", "tempMin", "pop"):
            assert day[key] is None or isinstance(day[key], int)


def test_weekly_never_includes_today_or_the_past(jma_tokyo, cfg, at):
    out = W._parse(jma_tokyo, cfg, today=CAPTURED)
    assert out["weekly"], "fixture should yield a weekly strip as of its capture day"
    assert all(d["date"] > CAPTURED for d in out["weekly"])
    # production passes no `today`: the JST clock decides, also when UTC is a day behind
    at("2026-08-07T00:03")
    assert [d["date"] for d in W._parse(jma_tokyo, cfg)["weekly"]][0] == "2026-08-08"


def test_full_width_spaces_are_stripped_from_the_forecast_text(jma_tokyo, cfg):
    """JMA pads the text with 　 at odd points; Japanese has no spaces."""
    assert "　" not in W._parse(jma_tokyo, cfg)["today"]["text"]


@pytest.mark.parametrize("raw, shown", [      # all as 気象庁 wrote them, 2026-12-22 17:00
    ("晴れ　昼前　から　時々　くもり　所により　夜遅く　雨", "晴れ 昼前から時々くもり 所により夜遅く雨"),
    ("くもり　夕方　一時　雪か雨", "くもり 夕方一時雪か雨"),
    ("くもり　昼前　まで　時々　雨　所により　雷を伴う", "くもり 昼前まで時々雨 所により雷を伴う"),
    ("晴れ　後　くもり　夜遅く　雨　新島　では　夜　雷を伴う", "晴れ 後くもり 夜遅く雨 新島では夜雷を伴う"),
    ("くもり　所により　雨　で　雷を伴う", "くもり 所により雨で雷を伴う"),
    ("雨か雪　夜　くもり", "雨か雪 夜くもり"),
    ("晴れ", "晴れ"), ("", ""),
])
def test_the_forecast_text_is_spaced_by_phrase(raw, shown):
    assert W._phrases(raw) == shown


# --------------------------------------------------------------------------
# Area matching — the codes come from two different code spaces
# --------------------------------------------------------------------------
def test_precipitation_follows_the_configured_subregion():
    """timeSeries[1] is keyed by class10 code. Taking areas[0] happens to work for
    every shipped city, but silently reads the wrong region for an added one."""
    areas = [
        {"area": {"name": "東部", "code": "999999"}, "pops": ["10"]},
        {"area": {"name": "西部", "code": "130010"}, "pops": ["90"]},
    ]
    assert W._match_area(areas, "130010")["pops"] == ["90"]


def test_temperature_follows_the_observatory_name():
    """timeSeries[2] is keyed by AMeDAS station code, not class10 — match by name."""
    areas = [
        {"area": {"name": "八丈島", "code": "44263"}, "temps": ["1"]},
        {"area": {"name": "東京", "code": "44132"}, "temps": ["2"]},
    ]
    assert W._match_station(areas, "東京")["temps"] == ["2"]


@pytest.mark.parametrize("areas", [[], None, [None], ["x"], [{"area": None}]])
def test_area_lookup_degrades_instead_of_raising(areas):
    assert W._match_area(areas, "130010") in ({}, areas[0] if areas and isinstance(areas[0], dict) else {})


def test_unmatched_code_falls_back_to_the_principal_area():
    areas = [{"area": {"code": "130010"}, "pops": ["10"]}]
    assert W._match_area(areas, "nope")["pops"] == ["10"]


# --------------------------------------------------------------------------
# Numeric coercion
# --------------------------------------------------------------------------
def test_ints_drops_bad_values_without_leaving_an_empty_bucket():
    """`setdefault(d, []).append(int(x))` created the bucket before int() could
    fail, and the later max() on that empty list took the whole forecast down."""
    out = W._ints([("2026-08-05T00:00", "10"), ("2026-08-05T06:00", "bad"),
                   ("2026-08-06T00:00", ""), ("2026-08-06T06:00", None)])
    assert out == {"2026-08-05": [10]}
    assert all(v for v in out.values()), "an empty bucket survived"


def test_parse_survives_a_non_numeric_temperature():
    data = [{"timeSeries": [
        {"areas": [{"area": {"code": "130010"}, "weatherCodes": ["100"], "weathers": ["晴"]}]},
        {"areas": [{"area": {"code": "130010"}, "pops": ["x"]}], "timeDefines": ["2026-08-05T00:00"]},
        {"areas": [{"area": {"name": "東京"}, "temps": ["not-a-number"]}], "timeDefines": ["2026-08-05T00:00"]},
    ]}]
    import config
    out = W._parse(data, config.CITIES[0])            # must not raise
    assert out["today"]["tempMax"] is None


# --------------------------------------------------------------------------
# Today's low: AMeDAS observation, never the forecast's placeholder
# --------------------------------------------------------------------------
def test_todays_forecast_slot_is_not_a_low(cfg):
    """JMA's 11:00 issue, verbatim (2026-12-01): today's two slots are both the high.
    Taking min() of them put "20° / 20°" on the card all day."""
    data = [{"timeSeries": [
        {"areas": [{"area": {"code": cfg["class10_code"]}, "weatherCodes": ["100"], "weathers": ["晴れ"]}]},
        {"areas": [{"area": {"code": cfg["class10_code"]}, "pops": ["0"]}],
         "timeDefines": ["2026-12-01T12:00:00+09:00"]},
        {"timeDefines": ["2026-12-01T09:00:00+09:00", "2026-12-01T00:00:00+09:00",
                         "2026-12-02T00:00:00+09:00", "2026-12-02T09:00:00+09:00"],
         "areas": [{"area": {"name": "東京", "code": "44132"}, "temps": ["20", "20", "8", "17"]}]},
    ]}]
    out = W._parse(data, cfg, today="2026-12-01")
    assert (out["today"]["tempMax"], out["today"]["forecastMin"]) == (20, None)
    assert W._station_code(data, cfg) == "44132"
    assert W._shortterm_temps(data[0]["timeSeries"], cfg)["2026-12-02"] == (17, 8), "tomorrow's real low lost"


def test_after_midnight_the_card_shows_today_not_last_night(cfg):
    """JMA's 17:00 issue, verbatim (2026-12-14), is still the current one at 03:00
    on the 15th: slot 0 is last night. The card must show the 15th's slot."""
    data = [{"timeSeries": [
        {"timeDefines": ["2026-12-14T17:00:00+09:00", "2026-12-15T00:00:00+09:00", "2026-12-16T00:00:00+09:00"],
         "areas": [{"area": {"code": cfg["class10_code"]}, "weatherCodes": ["302", "201", "201"],
                    "weathers": ["雨　夜のはじめ頃　くもり", "くもり　昼前　から　夕方　晴れ", "くもり　時々　晴れ"]}]},
    ]}]
    assert W._parse(data, cfg, today="2026-12-15")["today"]["code"] == "201"
    assert W._parse(data, cfg, today="2026-12-15")["today"]["text"] == "くもり 昼前から夕方晴れ"
    assert W._parse(data, cfg, today="2026-12-14")["today"]["code"] == "302", "evening: tonight is today"
    data[0]["timeSeries"][0]["areas"][0]["weatherCodes"] = ["302"]              # short list: no IndexError
    assert W._parse(data, cfg, today="2026-12-15")["today"]["code"] == ""


def test_station_code_comes_from_the_forecast_itself(jma_tokyo, cfg):
    assert W._station_code(jma_tokyo, cfg) == "44132"
    assert W._station_code([{"timeSeries": []}], cfg) is None


NOTHING = {"now": None, "max": None, "min": None}


def _amedas(latest, point=None, fail=False):
    """A fake httpx client serving latest_time.txt and one station file."""
    class Resp:
        def __init__(self, text="", payload=None):
            self.text, self._payload = text, payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    class Client:
        def __init__(self):
            self.asked = []

        async def get(self, url, **kw):
            self.asked.append(url)
            if fail:
                raise httpx.ConnectTimeout("down")
            return Resp(text=latest) if url.endswith("latest_time.txt") else Resp(payload=point)

    return Client()


@pytest.mark.parametrize("raw,expect", [(5.2, 5), (5.5, 6), (-2.5, -2), (-0.4, 0)])
def test_observed_reads_the_newest_slot(at, raw, expect):
    t = at("2026-12-23T15:50")
    c = _amedas(t.isoformat(), {
        "20261223154000": {"temp": [1.0, 0], "minTemp": [99.0, 0], "maxTemp": [-99.0, 0]},
        "20261223155000": {"temp": [17.1, 0], "humidity": [43, 0], "wind": [2.6, 0],
                           "minTemp": [raw, 0], "maxTemp": [20.7, 0]}})
    assert asyncio.run(W._observed(c, "44132")) == {
        "now": {"temp": 17.1, "humidity": 43, "wind": 2.6, "time": "15:50"}, "max": 21, "min": expect}


@pytest.mark.parametrize("now,slot,block,extremes", [
    ("2026-12-23T00:03", "2026-12-22T23:50", "20261222_21", False),   # still yesterday's slot
    ("2026-12-23T00:13", "2026-12-23T00:00", "20261223_00", False),   # JMA's day ends at 24:00
    ("2026-12-23T00:23", "2026-12-23T00:10", "20261223_00", True),
    ("2026-12-23T08:59", "2026-12-23T08:50", "20261223_06", True),
    ("2026-12-23T15:00", "2026-12-23T14:50", "20261223_12", True),
    ("2027-01-01T00:03", "2026-12-31T23:50", "20261231_21", False),
])
def test_yesterdays_extremes_are_never_todays(at, now, slot, block, extremes):
    """Just after midnight the newest slot still carries the day that ended; its
    temperature is current all the same."""
    at(now)
    t = datetime.datetime.fromisoformat(slot)
    c = _amedas(f"{slot}:00+09:00", {f"{t:%Y%m%d%H%M}00": {"temp": [3.4, 0], "minTemp": [1.2, 0], "maxTemp": [9.9, 0]}})
    out = asyncio.run(W._observed(c, "44132"))
    assert c.asked[-1].endswith(f"/point/44132/{block}.json"), "wrong 3-hour file"
    assert out["now"] == {"temp": 3.4, "humidity": None, "wind": None, "time": slot[-5:]}
    assert (out["max"], out["min"]) == ((10, 1) if extremes else (None, None))


def test_an_old_observation_is_not_the_current_temperature(at):
    """latest_time.txt can stand still while everything still answers 200."""
    slot = {"20261223120000": {"temp": [17.1, 0], "minTemp": [3.0, 0], "maxTemp": [18.0, 0]}}
    at("2026-12-23T12:40")
    assert asyncio.run(W._observed(_amedas("2026-12-23T12:00:00+09:00", slot), "44132"))["now"]
    at("2026-12-23T12:41")
    assert asyncio.run(W._observed(_amedas("2026-12-23T12:00:00+09:00", slot), "44132")) == NOTHING


def test_observed_gives_up_quietly(at):
    t = at("2026-12-23T15:50").isoformat()
    slot = "20261223155000"
    run = lambda c, code="44132": asyncio.run(W._observed(c, code))
    assert run(_amedas(t, fail=True)) == NOTHING, "an outage must not fail the forecast"
    assert run(_amedas(t, {})) == NOTHING, "slot missing"
    assert run(_amedas(t, {slot: None})) == NOTHING
    for odd in ([], "x", {slot: []}, {slot: {"temp": 5}}, {slot: {"temp": {}}}):
        assert run(_amedas(t, odd)) == NOTHING, f"{odd!r} cost the forecast"
    assert run(_amedas("garbage")) == NOTHING
    assert run(_amedas(t), None) == NOTHING, "no station"
    # a sensor out of service is a null with a flag, or no key at all: each part on its own
    assert run(_amedas(t, {slot: {"minTemp": [None, 5], "maxTemp": [9.0, 0]}})) == {**NOTHING, "max": 9}
    assert run(_amedas(t, {slot: {"temp": [None, 6], "humidity": [50, 0]}})) == NOTHING
    assert run(_amedas(t, {slot: {"temp": [0.0, 0]}}))["now"]["temp"] == 0.0, "0° is a temperature"


def _forecast(cfg, day, temps):
    """A short-term report for `day` whose temperature series is {time: value}."""
    return [{"timeSeries": [
        {"timeDefines": [f"{day}T05:00:00+09:00"],
         "areas": [{"area": {"code": cfg["class10_code"]}, "weatherCodes": ["100"], "weathers": ["晴れ"]}]},
        {"timeDefines": [f"{day}T12:00:00+09:00"], "areas": [{"area": {"code": cfg["class10_code"]}, "pops": ["0"]}]},
        {"timeDefines": list(temps),
         "areas": [{"area": {"name": cfg["city_name"], "code": "44132"}, "temps": list(temps.values())}]},
    ]}]


def _today_card(monkeypatch, cfg, forecast, latest, slot):
    """fetch_weather()'s today card, with `slot` as the station's reading at `latest`."""
    t = datetime.datetime.fromisoformat(latest)

    def handler(req):
        if "/forecast/" in req.url.path:
            return httpx.Response(200, json=forecast)
        if req.url.path.endswith("latest_time.txt"):
            return httpx.Response(200, text=f"{latest}:00+09:00")
        return httpx.Response(200, json={f"{t:%Y%m%d%H%M}00": {k: [v, 0] for k, v in slot.items()}})
    serve(monkeypatch, handler)
    return asyncio.run(W.fetch_weather(cfg))["today"]


@pytest.mark.parametrize("forecast,obs_max,obs_min,expect", [
    ("20", 18.4, 5.2, (20, 5)),      # forecast high still ahead: keep it
    ("20", 20.7, 5.2, (21, 5)),      # the day already beat its forecast
    ("11", 14.2, 9.0, (14, 9)),      # cold front: midnight was warmest — never "11° / 14°"
])
def test_todays_high_is_at_least_what_was_measured(monkeypatch, at, cfg, forecast, obs_max, obs_min, expect):
    at("2026-12-23T15:55")
    data = _forecast(cfg, "2026-12-23", {"2026-12-23T09:00:00+09:00": forecast, "2026-12-23T00:00:00+09:00": forecast})
    today = _today_card(monkeypatch, cfg, data, "2026-12-23T15:50", {"maxTemp": obs_max, "minTemp": obs_min})
    assert (today["tempMax"], today["tempMin"]) == expect


def test_before_dawn_the_low_is_the_forecast_one(monkeypatch, at, cfg):
    """At 00:30 the lowest temperature so far is the evening's 5°; the morning is
    heading for 1°, and yesterday's 17:00 issue says so."""
    at("2026-12-23T00:30")
    data = _forecast(cfg, "2026-12-23", {"2026-12-23T00:00:00+09:00": "1", "2026-12-23T09:00:00+09:00": "12"})
    today = _today_card(monkeypatch, cfg, data, "2026-12-23T00:20", {"temp": 5.3, "maxTemp": 6.1, "minTemp": 5.2})
    assert (today["tempMax"], today["tempMin"]) == (12, 1)
    assert today["now"]["temp"] == 5.3
    assert "forecastMin" not in today, "an internal value reached the tablets"


def test_the_forecast_low_counts_until_nine(at, cfg):
    import config
    low = lambda time, forecast, observed, c=cfg: (at(f"2026-12-23T{time}"), W._todays_low(c, forecast, observed))[1]
    assert low("00:03", 1, None) == 1, "no reading of the new day yet"
    assert low("00:30", 1, 5) == 1
    assert low("05:10", None, 3) == 1, "the 05:00 issue drops today's low; the memo keeps it"
    assert low("06:00", None, 0) == 0, "colder than forecast"
    W._today_memo(cfg)["tempMin"] = 0                    # what _apply_today_temp_memo keeps
    assert low("06:10", None, None) == 0, "a missed observation undid what was measured"
    W._today_memo(cfg)["tempMin"] = None
    assert low("08:59", None, 3) == 1
    assert low("09:00", None, 3) == 3, "the night is over: what was measured stands"
    assert low("23:55", None, 3) == 3
    assert low("03:00", None, 7, config.CITIES[1]) == 7, "another city's forecast low leaked"
    at("2026-12-24T00:20")
    assert W._todays_low(cfg, None, 4) == 4, "yesterday's forecast low leaked"
    W._today_temp_memo.clear()
    assert W._todays_low(cfg, None, None) is None


# --------------------------------------------------------------------------
# Tomorrow, 05:00–11:00: the weekly report is yesterday evening's
# --------------------------------------------------------------------------
def _new_years_eve(cfg, short_at, week_at, tomorrow=("3", "9")):
    """Both reports on 2026-12-31: the short-term one says 雪 for 1/1, the weekly 晴."""
    c10, st = {"code": cfg["class10_code"]}, {"name": cfg["city_name"], "code": "44132"}
    days = [f"{d}T00:00:00+09:00" for d in ("2026-12-31", "2027-01-01", "2027-01-02")]
    return [
        {"reportDatetime": short_at, "timeSeries": [
            {"timeDefines": ["2026-12-31T05:00:00+09:00", days[1]],
             "areas": [{"area": c10, "weatherCodes": ["200", "400"], "weathers": ["くもり", "雪"]}]},
            {"timeDefines": ["2026-12-31T18:00:00+09:00", days[1], "2027-01-01T06:00:00+09:00"],
             "areas": [{"area": c10, "pops": ["10", "60", "80"]}]},
            {"timeDefines": [days[1], "2027-01-01T09:00:00+09:00"], "areas": [{"area": st, "temps": list(tomorrow)}]}]},
        {"reportDatetime": week_at, "timeSeries": [
            {"timeDefines": days, "areas": [{"area": c10, "weatherCodes": ["200", "100", "101"], "pops": ["", "20", "30"]}]},
            {"timeDefines": days, "areas": [{"area": st, "tempsMin": ["", "5", "2"], "tempsMax": ["", "14", "11"]}]}]},
    ]


def test_a_newer_short_term_report_overrides_tomorrow(cfg):
    data = _new_years_eve(cfg, "2026-12-31T05:00:00+09:00", "2026-12-30T17:00:00+09:00")
    tomorrow, after = W._parse(data, cfg, today="2026-12-31")["weekly"]
    assert (tomorrow["md"], tomorrow["weekday"], tomorrow["code"]) == ("1/1", "金", "400")
    assert (tomorrow["icon"], tomorrow["text"]) == W._icon("400"), "code, picture and label from one report"
    assert (tomorrow["tempMin"], tomorrow["tempMax"], tomorrow["pop"]) == (3, 9, 80)
    assert (after["code"], after["tempMin"], after["tempMax"], after["pop"]) == ("101", 2, 11, 30)


@pytest.mark.parametrize("short_at", ["2026-12-31T11:00:00+09:00", "2026-12-30T17:00:00+09:00"])
def test_a_weekly_report_as_new_or_newer_stands(cfg, short_at):
    data = _new_years_eve(cfg, short_at, "2026-12-31T11:00:00+09:00")
    tomorrow = W._parse(data, cfg, today="2026-12-31")["weekly"][0]
    assert (tomorrow["code"], tomorrow["tempMin"], tomorrow["tempMax"], tomorrow["pop"]) == ("100", 5, 14, 20)


def test_a_missing_weekly_report_is_not_a_crash(cfg):
    data = _new_years_eve(cfg, "2026-12-31T05:00:00+09:00", "2026-12-30T17:00:00+09:00")
    data[1] = None
    assert W._parse(data, cfg, "2026-12-31")["weekly"] == []


def test_the_override_never_invents_a_low(cfg):
    """One temperature is one of the day's two values, not both."""
    data = _new_years_eve(cfg, "2026-12-31T05:00:00+09:00", "2026-12-30T17:00:00+09:00", tomorrow=("", "9"))
    tomorrow = W._parse(data, cfg, today="2026-12-31")["weekly"][0]
    assert (tomorrow["code"], tomorrow["tempMin"], tomorrow["tempMax"]) == ("400", 5, 14)


# --------------------------------------------------------------------------
# Today's high/low memo
# --------------------------------------------------------------------------
def test_memo_keeps_todays_temps_after_jma_drops_them(cfg):
    """JMA removes today's high/low around 17:00 JST. Without the memo the frontend
    falls back to the hourly strip and reports an evening reading as the day's high."""
    today = {"tempMax": 34, "tempMin": 26}
    W._apply_today_temp_memo(cfg, today)              # remember while JMA still has them
    later = {"tempMax": None, "tempMin": None}
    W._apply_today_temp_memo(cfg, later)
    assert later == {"tempMax": 34, "tempMin": 26}


def test_memo_is_dropped_when_the_jst_day_rolls_over(cfg):
    W._apply_today_temp_memo(cfg, {"tempMax": 34, "tempMin": 26})
    W._today_temp_memo[cfg["id"]]["date"] = "1999-01-01"
    fresh = {"tempMax": None, "tempMin": None}
    W._apply_today_temp_memo(cfg, fresh)
    assert fresh == {"tempMax": None, "tempMin": None}, "yesterday's temperatures leaked"


def test_memo_is_per_city(cfg):
    import config
    other = config.CITIES[1]
    W._apply_today_temp_memo(cfg, {"tempMax": 34, "tempMin": 26})
    out = {"tempMax": None, "tempMin": None}
    W._apply_today_temp_memo(other, out)
    assert out["tempMax"] is None


def test_live_values_always_win_over_the_memo(cfg):
    W._apply_today_temp_memo(cfg, {"tempMax": 30, "tempMin": 20})
    fresh = {"tempMax": 35, "tempMin": 25}
    W._apply_today_temp_memo(cfg, fresh)
    assert fresh == {"tempMax": 35, "tempMin": 25}


# --------------------------------------------------------------------------
# Precipitation probability
# --------------------------------------------------------------------------
def test_today_pop_takes_the_peak_of_todays_blocks(cfg):
    ts = [{}, {"timeDefines": ["2026-08-05T06:00", "2026-08-05T12:00", "2026-08-06T00:00"],
               "areas": [{"area": {"code": cfg["class10_code"]}, "pops": ["10", "70", "90"]}]}]
    assert W._today_pop(ts, cfg, "2026-08-05") == 70


def test_today_pop_falls_forward_once_jma_rolls_the_series(cfg):
    ts = [{}, {"timeDefines": ["2026-08-06T00:00", "2026-08-06T06:00"],
               "areas": [{"area": {"code": cfg["class10_code"]}, "pops": ["40", "80"]}]}]
    assert W._today_pop(ts, cfg, "2026-08-05") == 40


def test_today_pop_is_none_when_there_is_nothing(cfg):
    assert W._today_pop([], cfg, "2026-08-05") is None


@pytest.mark.parametrize("now,expect", [
    ("2026-12-31T05:10", [(6, 12, 10), (12, 18, 20), (18, 24, 30), (0, 6, 40)]),
    ("2026-12-31T11:59", [(6, 12, 10), (12, 18, 20), (18, 24, 30), (0, 6, 40)]),
    ("2026-12-31T12:00", [(12, 18, 20), (18, 24, 30), (0, 6, 40), (6, 12, 50)]),
    ("2026-12-31T23:55", [(18, 24, 30), (0, 6, 40), (6, 12, 50)]),          # on into the new year
    ("2027-01-01T00:03", [(0, 6, 40), (6, 12, 50)]),
    ("2027-01-01T12:00", []),
])
def test_next_pops_start_with_the_block_we_are_in(at, cfg, now, expect):
    starts = ["2026-12-31T06", "2026-12-31T12", "2026-12-31T18", "2027-01-01T00", "2027-01-01T06"]
    ts = [{}, {"timeDefines": [f"{s}:00:00+09:00" for s in starts],
               "areas": [{"area": {"code": cfg["class10_code"]}, "pops": ["10", "20", "30", "40", "50"]}]}]
    at(now)
    assert [(b["from"], b["to"], b["pop"]) for b in W._next_pops(ts, cfg)] == expect


def test_next_pops_leave_out_blanks(cfg):
    now = datetime.datetime(2026, 12, 23, 13, tzinfo=W.JST)
    ts = [{}, {"timeDefines": ["2026-12-23T12:00:00+09:00", None, "2026-12-23T18:00:00+09:00", "x",
                               "2026-12-24T00:00:00"],                    # no offset: not comparable
               "areas": [{"area": {"code": cfg["class10_code"]}, "pops": ["", "20", "0", "10", "30"]}]}]
    assert W._next_pops(ts, cfg, now) == [{"from": 18, "to": 24, "pop": 0}]
    for empty in ([], [{}], [{}, {}], [{}, {"timeDefines": None, "areas": []}]):
        assert W._next_pops(empty, cfg, now) == []


# --------------------------------------------------------------------------
# Icons
# --------------------------------------------------------------------------
# what frontend/icons.js has a drawing for; anything else renders as no picture at all
KINDS = {"sun", "moon", "cloud", "rain", "heavy", "storm", "snow", "blizzard", "sleet", "thunder", "fog"}
ONE = f"({'|'.join(KINDS)})"
SPEC = re.compile(rf"{ONE}([+>]{ONE})?")
# met.no's symbol list: https://api.met.no/weatherapi/weathericon/2.0/documentation
MET_SYMBOLS = ["clearsky", "fair", "partlycloudy", "cloudy", "fog"] + [
    f"{how}{what}{when}{thunder}" for how in ("light", "", "heavy") for what in ("rain", "sleet", "snow")
    for when in ("", "showers") for thunder in ("", "andthunder")]


def test_every_icon_is_one_the_tablets_can_draw():
    """A kind icons.js does not know draws nothing, silently: a hole in the card on the
    one day of the year that code comes up."""
    specs = {code: icon for code, (icon, _) in {**W.WEATHER_CODES, **W.FALLBACK}.items()}
    specs.update({(s, night, mm): W._met_icon(s, night, mm)[0]
                  for s in MET_SYMBOLS for night in (False, True) for mm in (0, 1, 5)})
    assert {k: v for k, v in specs.items() if not SPEC.fullmatch(v)} == {}
    js = (pathlib.Path(W.__file__).parents[1] / "frontend" / "icons.js").read_text()
    assert [k for k in KINDS if not re.search(rf"\b{k}\b", js)] == [], "icons.js no longer draws these"


@pytest.mark.parametrize("code,spec", [("100", "sun"), ("101", "sun+cloud"), ("200", "cloud"), ("300", "rain"),
                                       ("400", "snow"), ("114", "sun>rain"), ("407", "blizzard")])
def test_known_weather_codes(code, spec):
    assert W._icon(code)[0] == spec


@pytest.mark.parametrize("code", ["199", "299", "399", "499"])
def test_unknown_codes_fall_back_by_first_digit(code):
    assert W._icon(code) == W.FALLBACK[code[0]]


@pytest.mark.parametrize("code", [None, "", "999", "abc", "0"])
def test_unmappable_codes_render_as_unknown(code):
    """"999" still starts with 9, which has no family — unknown rather than a guess."""
    assert W._icon(code) == ("", "—")


def test_a_numeric_code_is_coerced_before_the_family_lookup():
    assert W._icon(12345) == W._icon("12345") == W.FALLBACK["1"]


# --------------------------------------------------------------------------
# Hourly strip (met.no)
# --------------------------------------------------------------------------
def _met(start, hours):
    """A met.no document: hourly entries from `start` (JST) of (symbol, mm)."""
    t0 = datetime.datetime.fromisoformat(start).replace(tzinfo=W.JST).astimezone(datetime.timezone.utc)
    return {"properties": {"timeseries": [
        {"time": f"{t0 + datetime.timedelta(hours=i):%Y-%m-%dT%H:%M:%SZ}",
         "data": {"instant": {"details": {"air_temperature": float(i)}},
                  "next_1_hours": {"summary": {"symbol_code": sym}, "details": {"precipitation_amount": mm}}}}
        for i, (sym, mm) in enumerate(hours)]}}


def test_hourly_respects_count_and_step(cfg):
    now = datetime.datetime(2026, 8, 5, 20, 40, tzinfo=W.JST)             # when the fixture was captured
    out = W.hourly_points(load_json("metno_tokyo.json"), cfg, 12, 2, now)
    assert [h["hour"] for h in out] == [20, 22, 0, 2, 4, 6, 8, 10, 12, 14, 16, 18]
    assert [h["night"] for h in out] == [True] * 5 + [False] * 7
    for h in out:
        assert set(h) == {"hour", "temp", "icon", "text", "night", "precip"}
        assert isinstance(h["temp"], int) and h["icon"] and h["precip"] >= 0
        assert not (h["night"] and "sun" in h["icon"]), "a sun at night"


def test_rain_in_the_odd_hour_is_not_lost(cfg):
    """The strip shows every second hour: a shower at 13:00 fell between 12 and 14."""
    now = datetime.datetime(2026, 12, 23, 12, 0, tzinfo=W.JST)
    doc = _met("2026-12-23T12:00", [("cloudy", 0.0), ("heavyrain", 5.2), ("lightrain", 0.4), ("rain", 1.3),
                                    ("clearsky_day", 0.0), ("partlycloudy_day", 0.0)])
    twelve, fourteen, sixteen = W.hourly_points(doc, cfg, 3, 2, now)
    assert (twelve["hour"], twelve["temp"], twelve["precip"], twelve["icon"]) == (12, 0, 5.2, "heavy")
    assert (fourteen["precip"], fourteen["icon"]) == (1.7, "rain"), "summed; the wettest hour is the picture"
    assert sixteen["icon"] == "sun+cloud", "both dry: the cloudier hour"
    assert [h["precip"] for h in W.hourly_points(doc, cfg, 3, 1, now)] == [0, 5.2, 0.4]


def test_an_hour_without_a_symbol_does_not_blank_its_neighbour(cfg):
    now = datetime.datetime(2026, 12, 23, 12, 0, tzinfo=W.JST)
    doc = _met("2026-12-23T12:00", [("", 0.0), ("clearsky_day", 0.0)])
    assert W.hourly_points(doc, cfg, 1, 2, now)[0]["icon"] == "sun"


def test_the_strip_starts_at_the_current_hour_when_it_is_asked_for(cfg, at):
    """The document is cached for half an hour and through any met.no outage; picked at
    fetch time, 「今」 was an hour behind — or many."""
    doc = _met("2026-12-31T21:00", [("cloudy", 0.0)] * 8)
    for now, hours in [("2026-12-31T21:59", [21, 23, 1, 3]), ("2026-12-31T23:55", [23, 1, 3]),
                       ("2027-01-01T00:03", [0, 2, 4]), ("2027-01-01T04:59", [4]), ("2027-01-01T05:00", [])]:
        at(now)
        assert [h["hour"] for h in W.hourly_points(doc, cfg, 12, 2)] == hours, now


def test_past_the_hourly_range_the_six_hour_outlook_gives_the_icon(cfg):
    doc = _met("2026-12-23T12:00", [("", 0)])
    d = doc["properties"]["timeseries"][0]["data"]
    del d["next_1_hours"]
    d["next_6_hours"] = {"summary": {"symbol_code": "snow"}, "details": {"precipitation_amount": 3.0}}
    now = datetime.datetime(2026, 12, 23, 12, tzinfo=W.JST)
    assert W.hourly_points(doc, cfg, 1, 2, now)[0]["icon"] == "snow"
    del d["next_6_hours"], d["instant"]["details"]["air_temperature"]     # the document's very last entry
    last = W.hourly_points(doc, cfg, 1, 2, now)[0]
    assert (last["icon"], last["text"], last["temp"], last["precip"]) == ("", "—", None, 0)


@pytest.mark.parametrize("data", [None, {}, {"properties": {"timeseries": []}}])
def test_no_forecast_is_an_empty_strip(cfg, data):
    assert W.hourly_points(data, cfg) == []


@pytest.mark.parametrize("sym,night,mm,expect", [
    ("clearsky_day", False, 0, "sun"), ("clearsky_night", True, 0, "moon"),
    ("partlycloudy_night", True, 0, "moon+cloud"), ("lightrainshowers_day", False, 0.3, "sun+rain"),
    ("heavyrain", False, 1.2, "rain"), ("heavyrain", True, 8, "heavy"),     # met.no says "heavy" from ~1 mm/h
    ("lightrain", False, 0.2, "cloud+rain"), ("rainandthunder", False, 9, "thunder"),
    ("snow", False, 9, "snow"), ("heavysleetshowers_day", False, 2, "sleet"), ("fog", True, 0, "fog"),
    ("", False, 0, ""), ("somethingnew", True, 0, ""),
])
def test_met_icons(sym, night, mm, expect):
    assert W._met_icon(sym, night, mm)[0] == expect


@pytest.mark.parametrize("lat,lon,day,rise,sset", [
    (35.69, 139.69, "2026-12-23", "06:47", "16:31"),       # almanac times, good to a minute or two
    (35.69, 139.69, "2026-06-21", "04:25", "19:00"),
    (26.21, 127.68, "2026-12-23", "07:13", "17:43"),       # 那覇: well behind Tokyo, both ends
    (26.21, 127.68, "2026-06-21", "05:38", "19:25"),
])
def test_night_follows_the_sun(lat, lon, day, rise, sset):
    tolerance = datetime.timedelta(minutes=10)
    for clock, before, after in ((rise, True, False), (sset, False, True)):
        t = datetime.datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=W.JST)
        assert W._is_night(lat, lon, t - tolerance) is before, f"{clock} − 10 min"
        assert W._is_night(lat, lon, t + tolerance) is after, f"{clock} + 10 min"
    for hour in (0, 3, 22):
        assert W._is_night(lat, lon, datetime.datetime.fromisoformat(f"{day}T{hour:02d}:00").replace(tzinfo=W.JST))


def test_hourly_polls_met_no_conditionally(monkeypatch, cfg):
    """met.no's terms ask for If-Modified-Since; a 304 must hand back the cached
    forecast, never blank the strip or re-download it."""
    payload, calls = load_json("metno_tokyo.json"), []

    def handler(req):
        calls.append(req.headers.get("if-modified-since"))
        if calls[-1]:
            return httpx.Response(304)
        return httpx.Response(200, json=payload, headers={"last-modified": "Thu, 17 Sep 2026 00:00:00 GMT"})
    serve(monkeypatch, handler)
    assert asyncio.run(W.fetch_hourly(cfg)) == payload
    assert asyncio.run(W.fetch_hourly(cfg)) == payload, "the 304 path produced a different forecast"
    assert calls == [None, "Thu, 17 Sep 2026 00:00:00 GMT"]


def test_hourly_304_without_a_cached_body_is_an_error_not_a_crash(monkeypatch, cfg):
    serve(monkeypatch, lambda req: httpx.Response(304))
    W._met_cache[cfg["id"]] = {"cond": {"etag": "stale"}, "data": None}
    with pytest.raises(ValueError):
        asyncio.run(W.fetch_hourly(cfg))
    assert W._met_cache[cfg["id"]]["cond"] == {}, "stale validators were kept"


@pytest.mark.parametrize("body", ["<html>", "null", "[]", "{}", '{"properties": {"timeseries": [{"time": "x"}]}}',
                                  '{"properties": {"timeseries": null}}'])
def test_an_unreadable_forecast_is_asked_for_again_in_full(monkeypatch, cfg, body):
    """An error page answered 200 with an ETag: a 304 to that ETag would otherwise stand
    in for a forecast we never had. Valid JSON of another shape is no better: stored, it
    replaced the last good strip and failed every /api/weather/hourly after it."""
    serve(monkeypatch, lambda req: httpx.Response(200, text=body, headers={"etag": '"bad"'}))
    with pytest.raises(ValueError):
        asyncio.run(W.fetch_hourly(cfg))
    assert W._met_cache[cfg["id"]] == {"cond": {}, "data": None}
