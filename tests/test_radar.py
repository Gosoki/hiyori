"""雨雲レーダー: frame selection from JMA's target-time lists, the tile fetcher and
the images stitched from the tiles.

Offline: the target-time lists are hand-built in the shape JMA serves (captured
2026-11-22), and every upstream fetch is replaced. The one `live` test checks the
real indexes still look like that.
"""
import asyncio
import datetime
import io

import httpx
import pytest
from PIL import Image

import config
import main
import radar

UTC = datetime.timezone.utc
NEWEST = datetime.datetime(2026, 11, 22, 12, 5, tzinfo=UTC)     # 21:05 JST
IS_CURRENT = radar.is_current                                    # the real one; tests see a fixed clock


def stamp(dt):
    return dt.strftime("%Y%m%d%H%M%S")


def mins(n):
    return datetime.timedelta(minutes=n)


def n1_list(newest=NEWEST, count=37):
    """targetTimes_N1: newest first, 5-minutely, basetime == validtime, ~3 h."""
    return [{"basetime": stamp(newest - mins(5 * i)), "validtime": stamp(newest - mins(5 * i)),
             "elements": ["hrpns", "hrpns_nd"]} for i in range(count)]


def n2_list(base=NEWEST):
    """targetTimes_N2: one basetime, validtime +5..+60 min, newest first."""
    return [{"basetime": stamp(base), "validtime": stamp(base + mins(5 * i)),
             "elements": ["hrpns", "hrpns_nd"]} for i in range(12, 0, -1)]


def rasrf_run(base, member, hours, extra=("rasrf_point", "rasrf_nd")):
    return [{"basetime": stamp(base), "validtime": stamp(base + datetime.timedelta(hours=h)),
             "member": member, "elements": ["rasrf", *extra]} for h in hours]


def rasrf_list():
    """rasrf/targetTimes as JMA lists it: the newest 10-minute run still incomplete
    (one frame), the previous one complete to +6 h, an hourly "none" run with only
    its analysis and +8..+15 h, single-frame analyses, and unrelated elements."""
    b = datetime.datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    return (
        rasrf_run(b + mins(10), "immed", [0])                       # incomplete: tiles 404
        + rasrf_run(b, "immed", range(0, 7))                        # 12:00..18:00 UTC
        + rasrf_run(b - mins(10), "immed", range(0, 7))             # older complete run
        + rasrf_run(b - mins(60), "none", [0, *range(8, 16)])       # hourly run, +8..+15 h
        + rasrf_run(b - mins(30), "none", [0])                      # 解析雨量 only
        + [{"basetime": stamp(b), "validtime": stamp(b), "member": "none", "elements": ["sjfcstmap"]}]
    )


@pytest.fixture(autouse=True)
def _reset():
    def clear():
        radar.cache.clear()
        radar.images.clear()
        radar._inflight.clear()
        radar._failing = False
        radar._down_until.clear()
        radar._failures.clear()
        for feed in (main.radar_feed, main.rain_feed):
            feed.cache.clear()
            feed.fail_ts.clear()
    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def _ten_minute_steps(monkeypatch):
    """The frame-by-frame expectations below are written for a 10-minute step;
    pin it so they test the selection logic, not today's config default (the
    default's own cadence is covered by test_step_and_past_window)."""
    monkeypatch.setattr(config, "RADAR_STEP_MIN", 10)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The canned lists' newest observation is NEWEST; the route judges its age
    against this clock rather than the wall clock."""
    state = {"now": NEWEST + mins(5)}
    monkeypatch.setattr(radar, "is_current", lambda data: IS_CURRENT(data, now=state["now"]))
    return state


def run(coro):
    return asyncio.run(coro)


def times(frames):
    return [f["time"] for f in frames]


# --------------------------------------------------------------------------
# Frame selection
# --------------------------------------------------------------------------
def test_frames_past_hour_then_nowcast_then_hourly_forecast():
    out = radar.build_frames(n1_list(), n2_list(), rasrf_list())
    frames = out["frames"]
    assert times(frames) == [
        "2026-11-22T20:05:00+09:00", "2026-11-22T20:15:00+09:00", "2026-11-22T20:25:00+09:00",
        "2026-11-22T20:35:00+09:00", "2026-11-22T20:45:00+09:00", "2026-11-22T20:55:00+09:00",
        "2026-11-22T21:05:00+09:00",                                            # newest observation
        "2026-11-22T21:15:00+09:00", "2026-11-22T21:25:00+09:00", "2026-11-22T21:35:00+09:00",
        "2026-11-22T21:45:00+09:00", "2026-11-22T21:55:00+09:00", "2026-11-22T22:05:00+09:00",
        "2026-11-22T23:00:00+09:00", "2026-11-23T00:00:00+09:00", "2026-11-23T01:00:00+09:00",
        "2026-11-23T02:00:00+09:00", "2026-11-23T03:00:00+09:00",               # rasrf, ≤ +6 h
    ]
    assert out["now"] == 6
    assert [f["kind"] for f in frames] == ["obs"] * 7 + ["fcst"] * 11


def test_layers_carry_their_own_basetime_and_member():
    frames = radar.build_frames(n1_list(), n2_list(), rasrf_list())["frames"]
    assert frames[0]["layer"] == "nowc/none/20261122110500/20261122110500"
    assert frames[6]["layer"] == "nowc/none/20261122120500/20261122120500"
    assert frames[7]["layer"] == "nowc/none/20261122120500/20261122121500"
    assert frames[12]["layer"] == "nowc/none/20261122120500/20261122130500"
    # the complete 12:00 run, not the newer one-frame 12:10 run, and its member is
    # "immed" — "none" in that URL segment is a 404 upstream
    assert frames[13]["layer"] == "rasrf/immed/20261122120000/20261122140000"
    assert frames[-1]["layer"] == "rasrf/immed/20261122120000/20261122180000"


def test_frames_are_strictly_increasing_and_never_overlap_the_nowcast():
    frames = radar.build_frames(n1_list(), n2_list(), rasrf_list())["frames"]
    ts = [datetime.datetime.fromisoformat(f["time"]) for f in frames]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)
    # 13:00 UTC is listed by the rasrf run but the nowcast already reaches 13:05
    assert "2026-11-22T22:00:00+09:00" not in times(frames)


def test_times_are_jst():
    late = datetime.datetime(2026, 11, 22, 15, 0, tzinfo=UTC)          # 00:00 JST next day
    frames = radar.build_frames(n1_list(late, 1), [], [])["frames"]
    assert times(frames) == ["2026-11-23T00:00:00+09:00"]


@pytest.mark.parametrize("step,past,n_obs,n_fcst", [(5, 60, 13, 12), (10, 60, 7, 6), (30, 60, 3, 2), (10, 30, 4, 6)])
def test_step_and_past_window(monkeypatch, step, past, n_obs, n_fcst):
    monkeypatch.setattr(config, "RADAR_STEP_MIN", step)
    monkeypatch.setattr(config, "RADAR_PAST_MIN", past)
    out = radar.build_frames(n1_list(), n2_list(), [])
    kinds = [f["kind"] for f in out["frames"]]
    assert kinds.count("obs") == n_obs and kinds.count("fcst") == n_fcst
    assert out["now"] == n_obs - 1


def test_a_gap_in_the_observations_is_skipped_not_invented():
    n1 = [e for e in n1_list() if e["validtime"] != "20261122113500"]
    frames = radar.build_frames(n1, [], [])["frames"]
    assert "2026-11-22T20:35:00+09:00" not in times(frames)
    assert len(frames) == 6


def test_forecast_grid_follows_the_newest_observation_when_n2_lags():
    # N1 already moved to 12:10 while N2 is still the 12:05 run
    n1 = n1_list(NEWEST + mins(5))
    frames = radar.build_frames(n1, n2_list(NEWEST), [])["frames"]
    fcst = [f for f in frames if f["kind"] == "fcst"]
    assert times(fcst) == ["2026-11-22T21:20:00+09:00", "2026-11-22T21:30:00+09:00",
                           "2026-11-22T21:40:00+09:00", "2026-11-22T21:50:00+09:00",
                           "2026-11-22T22:00:00+09:00"]
    assert all("/20261122120500/" in f["layer"] for f in fcst)


def test_horizon_follows_radar_hours(monkeypatch):
    monkeypatch.setattr(config, "RADAR_HOURS", 3)
    frames = radar.build_frames(n1_list(), n2_list(), rasrf_list())["frames"]
    assert times(frames)[-2:] == ["2026-11-22T23:00:00+09:00", "2026-11-23T00:00:00+09:00"]


def test_immed_run_is_preferred_over_a_newer_hourly_run():
    b = datetime.datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    rasrf = rasrf_run(b, "none", [0, *range(7, 16)]) + rasrf_run(b - mins(10), "immed", range(0, 7))
    frames = radar.build_frames(n1_list(), n2_list(), rasrf)["frames"]
    assert frames[13]["layer"] == "rasrf/immed/20261122115000/20261122135000"


def test_hourly_run_is_the_fallback_and_keeps_member_none(monkeypatch):
    monkeypatch.setattr(config, "RADAR_HOURS", 15)
    b = datetime.datetime(2026, 11, 22, 11, 0, tzinfo=UTC)
    rasrf = rasrf_run(b + mins(70), "immed", [0]) + rasrf_run(b, "none", [0, *range(8, 16)])
    rain = [f for f in radar.build_frames(n1_list(), n2_list(), rasrf)["frames"] if f["layer"].startswith("rasrf/")]
    assert rain and all(f["layer"].startswith("rasrf/none/20261122110000/") for f in rain)
    assert times(rain)[0] == "2026-11-23T04:00:00+09:00"            # +8 h of the run


def test_no_complete_rasrf_run_leaves_just_the_nowcast():
    b = datetime.datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    frames = radar.build_frames(n1_list(), n2_list(), rasrf_run(b, "immed", [0, 1, 2]))["frames"]
    assert len(frames) == 13 and not frames[-1]["layer"].startswith("rasrf/")


def test_junk_entries_are_ignored():
    n1 = n1_list() + [{"basetime": "x", "validtime": "x"}, {"validtime": "20261399000000", "basetime": "20261399000000",
                                                            "elements": ["hrpns"]}, {}]
    rasrf = rasrf_list() + [{"basetime": stamp(NEWEST), "validtime": stamp(NEWEST + mins(600)),
                             "member": "../../x", "elements": ["rasrf"]}]
    out = radar.build_frames(n1, n2_list() + [{"basetime": None}], rasrf)
    assert len(out["frames"]) == 18
    assert all("../" not in f["layer"] for f in out["frames"])


def test_no_observation_at_all_is_an_error_not_an_empty_list():
    with pytest.raises(ValueError):
        radar.build_frames([], n2_list(), rasrf_list())


# --------------------------------------------------------------------------
# /api/radar/frames
# --------------------------------------------------------------------------
@pytest.fixture
def client():
    def make():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
    return make


def get(client, url, **kw):
    async def go():
        async with client() as c:
            return await c.get(url, **kw)
    return asyncio.run(go())


def fake_lists(monkeypatch, fail=False):
    calls = []
    payload = {radar.N1_URL: n1_list(), radar.N2_URL: n2_list(), radar.RASRF_URL: rasrf_list()}

    async def fake(url):
        calls.append(url)
        if fail:
            raise httpx.ConnectError("down")
        return payload[url]
    monkeypatch.setattr(radar, "_get_json", fake)
    return calls


def test_frames_route_names_the_city_and_shares_one_cache(client, monkeypatch):
    calls = fake_lists(monkeypatch)
    osaka = get(client, "/api/radar/frames", params={"city": "osaka"}).json()
    junk = get(client, "/api/radar/frames", params={"city": "../../nope"}).json()
    assert set(osaka) == {"city", "now", "frames"}
    assert osaka["city"] == "osaka"
    assert junk["city"] == config.CITIES[0]["id"]
    assert get(client, "/api/radar/frames").json()["city"] == config.DEFAULT_CITY
    assert osaka["now"] == 6 and len(osaka["frames"]) == 18
    assert osaka["frames"] == junk["frames"]
    assert len(calls) == 3, "the frame list is country-wide: one fetch, whatever the city"
    assert set(main.radar_feed.cache) == {"jma"}


def test_frames_route_cold_failure_is_an_empty_list_not_an_error(client, monkeypatch):
    fake_lists(monkeypatch, fail=True)
    r = get(client, "/api/radar/frames")
    assert r.status_code == 200
    assert r.json()["frames"] == [] and r.json()["city"] == config.DEFAULT_CITY


def test_frames_route_keeps_last_good(client, monkeypatch):
    fake_lists(monkeypatch)
    good = get(client, "/api/radar/frames").json()
    fake_lists(monkeypatch, fail=True)
    main.radar_feed.cache["jma"]["ts"] = 0                           # expire it
    assert get(client, "/api/radar/frames").json()["frames"] == good["frames"]
    assert main.HEALTH["radar"].fails == 1


def test_list_age_bound():
    data = radar.build_frames(n1_list(), n2_list(), rasrf_list())
    assert IS_CURRENT(data, now=NEWEST + mins(5))
    assert IS_CURRENT(data, now=NEWEST + datetime.timedelta(seconds=radar.MAX_LIST_AGE))
    assert not IS_CURRENT(data, now=NEWEST + datetime.timedelta(seconds=radar.MAX_LIST_AGE + 1))
    assert not IS_CURRENT({"now": 0, "frames": []}, now=NEWEST)


def test_frames_route_refuses_an_hours_old_last_good(client, monkeypatch, clock):
    """Nothing refreshes the radar between opens, so last-good can be from this
    morning: looping it as 実況 would be worse than saying there is no data."""
    fake_lists(monkeypatch)
    assert get(client, "/api/radar/frames").json()["frames"]
    fake_lists(monkeypatch, fail=True)
    main.radar_feed.cache["jma"]["ts"] = 0
    clock["now"] = NEWEST + datetime.timedelta(hours=9)
    r = get(client, "/api/radar/frames").json()
    assert r["frames"] == [] and r["now"] == 0
    assert main.radar_feed.cache["jma"]["data"]["frames"], "the feed's own last-good is untouched"


def test_frames_route_refuses_a_list_that_answers_but_stopped_updating(client, monkeypatch, clock):
    fake_lists(monkeypatch)
    clock["now"] = NEWEST + datetime.timedelta(hours=2)
    assert get(client, "/api/radar/frames").json()["frames"] == []


def test_a_radar_failure_nobody_rechecks_stops_counting_as_degraded(client, monkeypatch):
    """Only an open re-tries the radar; one blip must not leave /api/health
    degraded for days on a wall tablet."""
    fake_lists(monkeypatch)
    get(client, "/api/radar/frames")
    fake_lists(monkeypatch, fail=True)
    main.radar_feed.cache["jma"]["ts"] = 0
    get(client, "/api/radar/frames")
    assert "radar" in get(client, "/api/health").json()["degraded"], "a current failure must show"
    t0 = main.time.time()
    forget = 10 * main.radar_feed.ttl
    monkeypatch.setattr(main.time, "time", lambda: t0 + forget - 5)
    assert "radar" in get(client, "/api/health").json()["degraded"]
    monkeypatch.setattr(main.time, "time", lambda: t0 + forget + 5)
    feed = get(client, "/api/health").json()["feeds"]["radar"]
    assert feed["ok"] and feed["consecutiveFails"] == 1, "counters still tell the truth"
    assert "radar" not in get(client, "/api/health").json()["degraded"]


def test_radar_health_appears_only_once_someone_has_looked(client, monkeypatch):
    """Nothing keeps the radar warm; "never opened" must not read as degraded."""
    main.HEALTH.pop("radar", None)
    assert "radar" not in get(client, "/api/health").json()["feeds"]
    fake_lists(monkeypatch)
    get(client, "/api/radar/frames")
    feed = get(client, "/api/health").json()["feeds"]["radar"]
    assert feed["ok"] and not feed["stale"]


# --------------------------------------------------------------------------
# Earthquake-map outlook (/api/radar/quake)
# --------------------------------------------------------------------------
def hours(n):
    return datetime.timedelta(hours=n)


def quake_times(frames):
    return [f["time"][11:16] for f in frames]


def test_quake_outlook_is_immed_to_6h_then_hourly_to_12h():
    frames = radar.build_quake_frames(rasrf_list(), NEWEST)
    # immed 12:00 UTC run (the newer 12:10 one is unfinished) → 22:00..03:00 JST,
    # then the hourly 11:00 run from its next frame up to NEWEST + 12 h (09:05 JST)
    assert quake_times(frames) == ["22:00", "23:00", "00:00", "01:00", "02:00", "03:00",
                                   "04:00", "05:00", "06:00", "07:00", "08:00", "09:00"]
    assert [f["coarse"] for f in frames] == [False] * 6 + [True] * 6
    assert frames[0]["image"] == "/api/radar/outlook/immed/20261122120000/20261122130000.png"
    assert frames[5]["image"] == "/api/radar/outlook/immed/20261122120000/20261122180000.png"
    assert frames[6]["image"] == "/api/radar/outlook/none/20261122110000/20261122190000.png"
    assert frames[-1]["image"] == "/api/radar/outlook/none/20261122110000/20261123000000.png"
    assert times(frames) == sorted(times(frames)) and len(set(times(frames))) == 12
    assert all(f["time"].endswith("+09:00") for f in frames)


def test_quake_outlook_skips_hourly_runs_that_stop_short_of_the_horizon():
    b = datetime.datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    rasrf = (rasrf_run(b, "immed", range(1, 7))
             + rasrf_run(b, "none", [0])                              # newest hourly: analysis only
             + rasrf_run(b - hours(1), "none", [0, *range(7, 12)])    # ends at 22:00 UTC < NEWEST + 12 h
             + rasrf_run(b - hours(2), "none", [0, *range(7, 16)]))   # older, but covers it
    frames = radar.build_quake_frames(rasrf, NEWEST)
    coarse = [f for f in frames if f["coarse"]]
    assert len(coarse) == 6
    assert all(f["image"].startswith("/api/radar/outlook/none/20261122100000/") for f in coarse)


def test_quake_outlook_keeps_the_hourly_part_hourly():
    """A 10-minute run at hh:50 ends at hh:50 + 6 h; the hourly run's frame ten
    minutes later would make one 10-minute step in an hourly loop."""
    b = datetime.datetime(2026, 11, 22, 11, 0, tzinfo=UTC)
    rasrf = rasrf_run(b + mins(50), "immed", range(1, 7)) + rasrf_run(b, "none", [0, *range(7, 16)])
    frames = radar.build_quake_frames(rasrf, NEWEST)
    assert quake_times(frames)[5:7] == ["02:50", "04:00"], "18:00 UTC sits 10 min after the last immed frame"
    gaps = [datetime.datetime.fromisoformat(b2["time"]) - datetime.datetime.fromisoformat(a["time"])
            for a, b2 in zip(frames, frames[1:])]
    assert min(gaps) >= radar.QUAKE_MIN_GAP


@pytest.mark.parametrize("n, last, count", [(12, "09:00", 12), (8, "05:00", 8), (3, "00:00", 3)])
def test_quake_outlook_stops_at_radar_quake_hours(monkeypatch, n, last, count):
    monkeypatch.setattr(config, "RADAR_QUAKE_HOURS", n)
    frames = radar.build_quake_frames(rasrf_list(), NEWEST)
    assert quake_times(frames)[-1] == last and len(frames) == count
    assert datetime.datetime.fromisoformat(frames[-1]["time"]) <= NEWEST + hours(n)


def test_quake_outlook_halves_stand_alone():
    b = datetime.datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    only_hourly = radar.build_quake_frames(rasrf_run(b, "immed", [0]) + rasrf_run(b, "none", [0, *range(7, 16)]), NEWEST)
    assert quake_times(only_hourly) == ["04:00", "05:00", "06:00", "07:00", "08:00", "09:00"]
    assert all(f["coarse"] for f in only_hourly)
    only_immed = radar.build_quake_frames(rasrf_run(b, "immed", range(0, 7)), NEWEST)
    assert len(only_immed) == 6 and not any(f["coarse"] for f in only_immed)
    assert radar.build_quake_frames([], NEWEST) == []
    assert radar.build_quake_frames(rasrf_run(b, "immed", [0, 1, 2]), NEWEST) == []


def test_quake_route_shape_and_shared_cache(client, monkeypatch):
    calls = fake_lists(monkeypatch)
    r = get(client, "/api/radar/quake")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"box", "frames"} and body["box"] == list(radar.QUAKE_BOX)
    assert len(body["frames"]) == 12
    assert all(set(f) == {"time", "image", "coarse"} for f in body["frames"])
    assert all(f["image"].startswith("/api/radar/outlook/") for f in body["frames"])
    get(client, "/api/radar/frames")
    assert len(calls) == 3, "the quake outlook rides on the radar's own cached lists"
    assert "quake" not in get(client, "/api/radar/frames").json()


def test_quake_route_failure_is_an_empty_list(client, monkeypatch, clock):
    fake_lists(monkeypatch, fail=True)
    r = get(client, "/api/radar/quake")
    assert r.status_code == 200 and r.json() == {"box": list(radar.QUAKE_BOX), "frames": []}
    fake_lists(monkeypatch)
    main.radar_feed.fail_ts.clear()
    assert get(client, "/api/radar/quake").json()["frames"]
    clock["now"] = NEWEST + hours(2)                  # last-good that stopped updating
    assert get(client, "/api/radar/quake").json()["frames"] == []


# --------------------------------------------------------------------------
# Tile URLs: what may ever be asked upstream
# --------------------------------------------------------------------------
Z = str(config.RADAR_ZOOM)
NZ = str(config.RADAR_QUAKE_ZOOM)
X, Y = 227, 100          # Tokyo at z8
B = "20261122120500"
PNG = radar.PNG_MAGIC + b"\x00" * 400


@pytest.mark.parametrize("args", [
    ("foo", "none", B, B, Z, str(X), str(Y)),                       # product
    ("nowc", "immed", B, B, Z, str(X), str(Y)),                     # nowc is none only
    ("rasrf", "xx", B, B, Z, str(X), str(Y)),                       # member
    ("nowc", "none", B[:-1], B, Z, str(X), str(Y)),                 # 13 digits
    ("nowc", "none", B, B[:-1] + "a", Z, str(X), str(Y)),
    ("nowc", "none", B + "0", B, Z, str(X), str(Y)),                # 15 digits
    ("nowc", "none", B, B, "7", str(X // 2), str(Y // 2)),          # zoom
    ("nowc", "none", B, B, "9", str(X * 2), str(Y * 2)),
    ("nowc", "none", B, B, "5", "27", "12"),
    ("nowc", "none", B, B, Z, "0", "0"), ("nowc", "none", B, B, Z, str(X), "0"),     # outside Japan
    ("nowc", "none", B, B, Z, "210", str(Y)), ("nowc", "none", B, B, Z, "239", str(Y)),
    ("nowc", "none", B, B, Z, str(X), "115"), ("nowc", "none", B, B, Z, str(X), "85"),
    ("nowc", "none", B, B, NZ, "51", "24"), ("nowc", "none", B, B, NZ, "60", "24"),
    ("nowc", "none", B, B, NZ, "55", "20"), ("nowc", "none", B, B, NZ, "55", "29"),
    ("nowc", "none", B, B, Z, "-1", str(Y)), ("nowc", "none", B, B, Z, str(X), "1e2"),
    ("nowc", "none", B, B, Z, str(X), "１００"),
])
def test_invalid_rain_tiles_have_no_url(args):
    assert radar.rain_tile_url(*args) is None


@pytest.mark.parametrize("zxy", [("7", str(X), str(Y)), (Z, "300", str(Y)), (Z, str(X), "x"),
                                 (NZ, "56", "25"), ("5", "27", "12"), (Z, str(X), f"0{Y}0")])
def test_base_tiles_are_z8_over_japan_only(zxy):
    assert radar.base_tile_url(*zxy) is None


def test_tile_urls():
    assert radar.rain_tile_url("nowc", "none", B, B, Z, str(X), str(Y)) == \
        f"https://www.jma.go.jp/bosai/jmatile/data/nowc/{B}/none/{B}/surf/hrpns/{Z}/{X}/{Y}.png"
    # a 降水短時間予報 run's URL carries its member
    assert radar.rain_tile_url("rasrf", "immed", "20261122120000", "20261122140000", Z, str(X), str(Y)) == \
        f"https://www.jma.go.jp/bosai/jmatile/data/rasrf/20261122120000/immed/20261122140000/surf/rasrf/{Z}/{X}/{Y}.png"
    assert radar.base_tile_url(Z, str(X), str(Y)) == f"https://cyberjapandata.gsi.go.jp/xyz/pale/{Z}/{X}/{Y}.png"
    for x, y in ((211, 86), (238, 114), (211, 114), (238, 86)):     # lon 118/156, lat 50/18 at z8
        assert radar.rain_tile_url("nowc", "none", B, B, Z, str(x), str(y)), (x, y)
    for x in range(54, 58):                                           # z6: main islands to Okinawa 本島
        for y in range(22, 28):
            assert radar.rain_tile_url("rasrf", "immed", B, B, NZ, str(x), str(y)), (x, y)


# --------------------------------------------------------------------------
# Stitched images
# --------------------------------------------------------------------------
def png(color, mode="RGBA", block=None):
    """A 256-px tile PNG: all `color`, or transparent with `color` only in `block`
    (x0, y0, x1, y1)."""
    if block is None:
        im = Image.new(mode, (256, 256), color)
    else:
        im = Image.new(mode, (256, 256), (0, 0, 0, 0))
        im.paste(Image.new(mode, (block[2] - block[0], block[3] - block[1]), color), block[:2])
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


RED, CLEAR = png((255, 0, 0, 255)), png((0, 0, 0, 0))
PAPER = png((255, 255, 255), "RGB")
TOKYO = next(c for c in config.CITIES if c["id"] == "tokyo")
VIEW = "/api/radar/view/tokyo/1280x832"
LAYER = f"nowc/none/{B}/{B}"


@pytest.fixture
def upstream(monkeypatch):
    """Replaces the network: `answers[url]` is (status, body) or an exception;
    anything else is a transparent rain tile / a blank base-map tile."""
    state = {"calls": [], "answers": {}}

    async def fake(url):
        state["calls"].append(url)
        ans = state["answers"].get(url, (200, PAPER if "gsi" in url else CLEAR))
        if isinstance(ans, Exception):
            raise ans
        return ans
    monkeypatch.setattr(radar, "_download", fake)
    return state


def city_tile(city, z=config.RADAR_ZOOM):
    """(tile x, tile y, pixel x, pixel y within it) of a city at zoom z."""
    n = 1 << z
    fx, fy = (city["lon"] + 180) / 360 * n, radar._merc_y(city["lat"], n)
    return int(fx), int(fy), int((fx % 1) * 256), int((fy % 1) * 256)


def image(r):
    return Image.open(io.BytesIO(r.content))


def test_rain_view_is_one_image_with_the_city_at_its_centre(client, upstream):
    tx, ty, _, _ = city_tile(TOKYO)
    upstream["answers"][radar.rain_tile_url("nowc", "none", B, B, Z, str(tx), str(ty))] = (200, RED)
    r = get(client, f"{VIEW}/{LAYER}.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "public, max-age=86400"
    im = image(r).convert("RGBA")
    assert im.size == (1280, 832)
    # the city's tile is the red one: it sits under the centre, at the baked-in opacity
    assert im.getpixel((640, 416)) == (255, 0, 0, round(255 * radar.VIEW_RAIN_ALPHA))
    assert im.getpixel((0, 0))[3] == 0 and im.getpixel((1279, 831))[3] == 0
    # every tile under the view, asked once, all z8 nowcast
    (_, _, cols, rows), _ = radar._view_grid(TOKYO["lat"], TOKYO["lon"], 1280, 832)
    assert len(upstream["calls"]) == len(set(upstream["calls"])) == cols * rows
    assert all(f"/surf/hrpns/{Z}/" in u for u in upstream["calls"])


def test_base_view_is_a_dark_jpeg(client, upstream):
    r = get(client, f"{VIEW}/base.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    im = image(r).convert("RGB")
    assert im.size == (1280, 832)
    # blank 淡色地図 paper, darkened the way the old CSS filter did (#0d0d0d)
    assert all(abs(c - 13) <= 2 for c in im.getpixel((640, 416)))
    assert all("cyberjapandata.gsi.go.jp/xyz/pale/8/" in u for u in upstream["calls"])


def view_tiles(layer=("nowc", "none", B, B)):
    """The upstream URLs of every rain tile under VIEW."""
    (x0, y0, cols, rows), _ = radar._view_grid(TOKYO["lat"], TOKYO["lon"], 1280, 832)
    return [radar.rain_tile_url(*layer, Z, str(x0 + i), str(y0 + j)) for i in range(cols) for j in range(rows)]


def later(monkeypatch, seconds):
    """Move the caches' clock on (it is asyncio's too, so it has to keep running)."""
    real = radar.time.monotonic
    monkeypatch.setattr(radar.time, "monotonic", lambda: real() + seconds)


def test_a_missing_base_tile_is_blank_map(client, upstream):
    """GSI has no 淡色地図 tile for open sea."""
    upstream["answers"][radar.base_tile_url(Z, str(X), str(Y))] = (404, b"")
    r = get(client, f"{VIEW}/base.jpg")
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=86400"


def test_a_lost_rain_tile_is_a_hole_for_a_minute_not_a_day(client, upstream, monkeypatch):
    """One 404 used to take the whole frame out of the loop. But JMA serves every tile of
    a published frame over Japan (a 200, transparent when dry), so the hole is not "dry"
    either: kept for a day in the browser and here, it would hide the rain that is there."""
    tiles = view_tiles()
    tx, ty, _, _ = city_tile(TOKYO)
    lost = radar.rain_tile_url("nowc", "none", B, B, Z, str(tx), str(ty))
    upstream["answers"] = {u: (200, RED) for u in tiles} | {lost: (404, b"")}
    r = get(client, f"{VIEW}/{LAYER}.png")
    assert r.status_code == 200 and r.headers["cache-control"] == f"public, max-age={radar.NEGATIVE_TTL}"
    im = image(r).convert("RGBA")
    assert im.getpixel((640, 416))[3] == 0 and im.getpixel((0, 0))[3] > 0, "a hole there, the rest drawn"
    again = get(client, f"{VIEW}/{LAYER}.png").headers["cache-control"]
    assert 0 < int(again.rpartition("=")[2]) <= radar.NEGATIVE_TTL, "from our cache it was promised for a day"

    upstream["answers"][lost] = (200, RED)
    later(monkeypatch, radar.NEGATIVE_TTL + 1)
    r = get(client, f"{VIEW}/{LAYER}.png")
    assert image(r).convert("RGBA").getpixel((640, 416))[3] > 0, "the hole outlived the 404"
    assert r.headers["cache-control"] == "public, max-age=86400"


def test_a_frame_full_of_holes_is_not_out_yet(client, upstream, monkeypatch):
    tiles = view_tiles()
    most = int(len(tiles) * radar.MAX_HOLES)
    upstream["answers"] = {u: (404, b"") for u in tiles[:most + 1]}
    r = get(client, f"{VIEW}/{LAYER}.png")
    assert r.status_code == 502 and r.headers["cache-control"] == "no-cache"
    assert not radar.images.entries, "a half-published frame was kept"
    del upstream["answers"][tiles[most]]
    later(monkeypatch, radar.NEGATIVE_TTL + 1)                # the tiles' 404s are only remembered briefly
    assert get(client, f"{VIEW}/{LAYER}.png").status_code == 200, "the frame, once out, must show"


def test_an_outsized_tile_is_refused_before_it_is_decoded(client, upstream):
    """A 20000×20000 PNG compresses to a few hundred KB and decodes to 1.6 GB."""
    buf = io.BytesIO()
    Image.new("RGBA", (512, 512)).save(buf, "PNG")
    upstream["answers"][radar.rain_tile_url("nowc", "none", B, B, Z, str(X), str(Y))] = (200, buf.getvalue())
    assert get(client, f"{VIEW}/{LAYER}.png").status_code == 502


@pytest.mark.parametrize("answer", [httpx.ConnectError("down"), ValueError("tile larger than MAX_BODY"),
                                    (500, b""), (403, b""), (200, b"<html>maintenance</html>"),
                                    (200, radar.PNG_MAGIC + b"garbage")])
def test_a_tile_that_fails_fails_the_image_and_nothing_is_kept(client, upstream, answer, monkeypatch):
    monkeypatch.setattr(radar, "HOST_COOLDOWN", 0)
    upstream["answers"][radar.rain_tile_url("nowc", "none", B, B, Z, str(X), str(Y))] = answer
    r = get(client, f"{VIEW}/{LAYER}.png")
    assert r.status_code == 502 and r.headers["cache-control"] == "no-cache"
    assert not radar.images.entries
    n = len(upstream["calls"])
    upstream["answers"].clear()
    assert get(client, f"{VIEW}/{LAYER}.png").status_code == 200, "the next ask tries again"
    assert len(upstream["calls"]) > n


def test_an_image_is_made_once(client, upstream, monkeypatch):
    made = []
    real = radar._make_view_rain
    monkeypatch.setattr(radar, "_make_view_rain", lambda *a: made.append(1) or real(*a))

    async def go():
        async with client() as c:
            return await asyncio.gather(*(c.get(f"{VIEW}/{LAYER}.png") for _ in range(5)))
    assert {r.status_code for r in asyncio.run(go())} == {200}
    assert get(client, f"{VIEW}/{LAYER}.png").status_code == 200
    assert made == [1], "concurrent and later asks share one image"
    (_, _, cols, rows), _ = radar._view_grid(TOKYO["lat"], TOKYO["lon"], 1280, 832)
    assert len(upstream["calls"]) == cols * rows


@pytest.mark.parametrize("path", [
    f"/api/radar/view/nope/1280x832/{LAYER}.png", f"/api/radar/view/..%2Fx/1280x832/base.jpg",
    f"/api/radar/view/tokyo/1280x830/{LAYER}.png", f"/api/radar/view/tokyo/2112x832/base.jpg",   # size
    f"/api/radar/view/tokyo/0x0/base.jpg", f"/api/radar/view/tokyo/1280/base.jpg",
    f"/api/radar/view/tokyo/1280x832/base.png", f"/api/radar/view/tokyo/1280x832/{LAYER}.jpg",
    f"{VIEW}/foo/none/{B}/{B}.png", f"{VIEW}/nowc/immed/{B}/{B}.png", f"{VIEW}/rasrf/xx/{B}/{B}.png",
    f"{VIEW}/nowc/none/{B[:-1]}/{B}.png", f"{VIEW}/nowc/none/{B}/{B}0.png",
    f"/api/radar/outlook/xx/{B}/{B}.png", f"/api/radar/outlook/immed/{B}/{B[:-1]}.png",
    f"/api/radar/outlook/immed/{B}/{B}.jpg",
    "/api/radar/tile/nowc/none/20261122120500/20261122120500/8/227/100.png",   # the old tile routes are gone
    "/api/radar/base/8/227/100.png",
])
def test_invalid_image_requests_404_without_touching_upstream(client, upstream, path):
    assert get(client, path).status_code == 404
    assert upstream["calls"] == []


def test_view_sizes():
    assert radar.view_size("1280x832") == (1280, 832)
    assert radar.view_size("64x2048") == (64, 2048)
    for bad in ("1280x800", "2112x64", "0x64", "64x", "x64", "1280X832", "", None, "１２８０x832"):
        assert radar.view_size(bad) is None, bad


def test_outlook_is_reprojected_onto_the_maps_lon_lat_grid(client, upstream):
    """A rain spot at Tokyo on JMA's Web-Mercator z6 tile lands at Tokyo's lon/lat
    in the image, and the image covers QUAKE_BOX on a plain lon/lat grid."""
    run_ = ("immed", "20261122120000", "20261122130000")
    tx, ty, px, py = city_tile(TOKYO, 6)
    spot = png((0, 0, 255, 255), block=(px - 2, py - 2, px + 3, py + 3))
    upstream["answers"][radar.rain_tile_url("rasrf", *run_, NZ, str(tx), str(ty))] = (200, spot)
    r = get(client, "/api/radar/outlook/{}/{}/{}.png".format(*run_))
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    im = image(r).convert("RGBA")
    w_, s_, e_, n_ = radar.QUAKE_BOX
    k = radar.QUAKE_PX_PER_DEG
    assert im.size == (round((e_ - w_) * k), round((n_ - s_) * k))
    x, y = round((TOKYO["lon"] - w_) * k), round((n_ - TOKYO["lat"]) * k)
    assert im.getpixel((x, y)) == (0, 0, 255, round(255 * radar.QUAKE_RAIN_ALPHA))
    assert im.getpixel((x + 12, y))[3] == 0 and im.getpixel((x, y + 12))[3] == 0
    assert all("/surf/rasrf/6/" in u for u in upstream["calls"])


def test_failures_are_logged_on_the_transition_only(upstream, caplog, monkeypatch):
    monkeypatch.setattr(radar, "HOST_COOLDOWN", 0)
    upstream["answers"] = {}
    tile = lambda y: radar.rain_tile_url("nowc", "none", B, B, Z, str(X), str(y))   # noqa: E731
    with caplog.at_level("WARNING", logger="hiyori.radar"):
        for y in (100, 101, 102):
            upstream["answers"][tile(y)] = httpx.ConnectError("down")
            assert run(radar.get_tile(tile(y)))[0] == 502
        assert run(radar.get_tile(tile(103)))[0] == 200
    msgs = [r.getMessage() for r in caplog.records if r.name == "hiyori.radar"]
    assert len(msgs) == 2 and "failed" in msgs[0] and "recovered" in msgs[1]


def test_a_per_tile_answer_does_not_cool_the_host_down(upstream):
    bad = radar.rain_tile_url("nowc", "none", B, B, Z, str(X), str(Y))
    upstream["answers"][bad] = (500, b"")
    assert run(radar.get_tile(bad))[0] == 502
    assert run(radar.get_tile(radar.rain_tile_url("nowc", "none", B, B, Z, str(X), str(Y + 1))))[0] == 200
    assert not radar._down_until


def test_a_404_tile_is_briefly_remembered(upstream, monkeypatch):
    url = radar.rain_tile_url("nowc", "none", B, B, Z, str(X), str(Y))
    upstream["answers"][url] = (404, b"")
    assert run(radar.get_tile(url)) == (404, b"")
    run(radar.get_tile(url))
    assert len(upstream["calls"]) == 1, "a 404 should be cached for a moment"
    now = radar.time.monotonic()
    monkeypatch.setattr(radar.time, "monotonic", lambda: now + radar.NEGATIVE_TTL + 1)
    run(radar.get_tile(url))
    assert len(upstream["calls"]) == 2, "…and only for a moment: an incomplete run fills in"


# --------------------------------------------------------------------------
# Rain over the city in the next hour (/api/weather/rain)
# --------------------------------------------------------------------------
BLUE = (33, 140, 255, 255)           # hrpns 5–10 mm/h


@pytest.mark.parametrize("color,mm", [
    ((242, 242, 255, 255), 0.5), ((160, 210, 255, 255), 1), (BLUE, 5), ((180, 0, 104, 255), 80),
    ((33, 140, 255, 0), 0),          # transparent, whatever its colour bytes say
    ((1, 2, 3, 255), 0),             # not one of JMA's classes
])
def test_a_tile_colour_is_a_rain_class(color, mm):
    assert radar._rain_at(png(color), 128, 128) == mm
    assert radar._rain_at(png(color), 0, 255) == mm, "the window is cut off at the tile's edge"


def test_a_stray_echo_is_not_rain():
    r = radar.POINT_RADIUS
    assert radar._rain_at(png(BLUE, block=(100, 100, 101, 101)), 100, 100) == 0
    assert radar._rain_at(png(BLUE, block=(99, 99, 102, 102)), 100, 100) == 0
    quarter = (100 - r, 100 - r, 103 - r, 101 + r)              # 3 of the window's 9 columns: a cell moving in
    assert radar._rain_at(png(BLUE, block=quarter), 100, 100) == 5
    assert radar._rain_at(png(BLUE, block=quarter), 100 + 2 * r, 100) == 0, "beside the city, not over it"


def point_tile(ahead):
    """The z10 tile over Tokyo `ahead` minutes after NEWEST (0 = the observation)."""
    x, y, _, _ = city_tile(TOKYO, radar.POINT_ZOOM)
    return radar.rain_tile_url("nowc", "none", stamp(NEWEST), stamp(NEWEST + mins(ahead)),
                               str(radar.POINT_ZOOM), str(x), str(y))


def test_point_rain_is_the_observation_then_the_next_hour(upstream, monkeypatch):
    fake_lists(monkeypatch)
    _, _, px, py = city_tile(TOKYO, radar.POINT_ZOOM)
    upstream["answers"][point_tile(20)] = (200, png(BLUE, block=(px - 4, py - 4, px + 5, py + 5)))
    points = run(radar.fetch_point(TOKYO))
    t0 = int(NEWEST.timestamp())
    assert points == [{"ts": t0 + 600 * i, "mm": 5 if i == 2 else 0} for i in range(7)]
    assert sorted(upstream["calls"]) == sorted(point_tile(m) for m in range(0, 61, 10))


@pytest.mark.parametrize("answer", [(404, b""), (500, b""), httpx.ConnectError("down")])
def test_point_rain_without_its_observation_is_a_failure_not_a_dry_sky(upstream, monkeypatch, answer):
    fake_lists(monkeypatch)
    upstream["answers"][point_tile(0)] = answer
    with pytest.raises(ValueError):
        run(radar.fetch_point(TOKYO))


def test_an_undecodable_point_tile_is_not_kept(upstream, monkeypatch):
    """Cut off after its header a PNG still looks like one, and a tile lives for hours."""
    fake_lists(monkeypatch)
    upstream["answers"][point_tile(0)] = (200, png(BLUE)[:60])
    with pytest.raises(Exception):
        run(radar.fetch_point(TOKYO))
    del upstream["answers"][point_tile(0)]
    assert len(run(radar.fetch_point(TOKYO))) == 7


def test_point_rain_leaves_out_what_it_does_not_know(upstream, monkeypatch):
    fake_lists(monkeypatch)
    upstream["answers"][point_tile(30)] = (404, b"")
    minutes = [(p["ts"] - NEWEST.timestamp()) / 60 for p in run(radar.fetch_point(TOKYO))]
    assert minutes == [0, 10, 20, 40, 50, 60], "a missing forecast tile must not read as 0 mm"


def test_point_rain_needs_an_observation(upstream, monkeypatch):
    async def lists(url):
        return [] if url == radar.N1_URL else n2_list()
    monkeypatch.setattr(radar, "_get_json", lists)
    with pytest.raises(ValueError):
        run(radar.fetch_point(TOKYO))


def test_rain_route_never_serves_an_old_observation_as_now(client, upstream, monkeypatch):
    """The feed keeps its last good list through an outage; "rain in 20 min" from two
    hours ago is wrong, not stale."""
    fake_lists(monkeypatch)
    now = {"t": NEWEST.timestamp() + radar.POINT_MAX_AGE}
    monkeypatch.setattr(main.time, "time", lambda: now["t"])
    points = get(client, "/api/weather/rain", params={"city": "tokyo"}).json()
    assert len(points) == 7 and set(points[0]) == {"ts", "mm"}
    fake_lists(monkeypatch, fail=True)
    now["t"] += 1
    assert get(client, "/api/weather/rain", params={"city": "tokyo"}).json() == []


def test_rain_route_cold_failure_is_an_empty_list(client, monkeypatch):
    fake_lists(monkeypatch, fail=True)
    r = get(client, "/api/weather/rain", params={"city": "nope"})
    assert r.status_code == 200 and r.json() == []
    assert set(main.rain_feed.fail_ts) == {config.DEFAULT_CITY}, "junk cities must share one key"


# --------------------------------------------------------------------------
# Proxy internals: coalescing, timeout, size cap, byte-bounded LRU
# --------------------------------------------------------------------------
def test_concurrent_misses_share_one_upstream_fetch(monkeypatch):
    calls = []

    async def slow(url):
        calls.append(url)
        await asyncio.sleep(0.05)
        return 200, PNG
    monkeypatch.setattr(radar, "_download", slow)

    async def go():
        return await asyncio.gather(*(radar.get_tile("u") for _ in range(20)))
    assert run(go()) == [(200, PNG)] * 20
    assert calls == ["u"] and not radar._inflight


def test_a_cancelled_waiter_does_not_cancel_the_shared_fetch(monkeypatch):
    calls = []

    async def slow(url):
        calls.append(url)
        await asyncio.sleep(0.05)
        return 200, PNG
    monkeypatch.setattr(radar, "_download", slow)

    async def go():
        quitter = asyncio.ensure_future(radar.get_tile("u"))
        stayer = asyncio.ensure_future(radar.get_tile("u"))
        await asyncio.sleep(0.01)
        quitter.cancel()
        return await stayer
    assert run(go()) == (200, PNG)
    assert calls == ["u"] and radar.cache.get("u") == (200, PNG)


def test_a_hung_upstream_is_cut_off(monkeypatch):
    async def hang(url):
        await asyncio.sleep(10)
    monkeypatch.setattr(radar, "_download", hang)
    monkeypatch.setattr(radar, "FETCH_TIMEOUT", 0.05)
    assert run(radar.get_tile("u")) == (502, b"")


def test_an_unreachable_host_fails_fast_for_a_while(monkeypatch):
    """HOST_FAILURES timeouts in a row answer the host's other tiles 502 at once for
    HOST_COOLDOWN, instead of each of ~600 holding a tablet connection for FETCH_TIMEOUT."""
    calls = []

    async def hang(url):
        calls.append(url)
        if "gsi" in url:
            await asyncio.sleep(10)
        return 200, PNG
    monkeypatch.setattr(radar, "_download", hang)
    monkeypatch.setattr(radar, "FETCH_TIMEOUT", 0.05)
    *slow, other = [radar.base_tile_url(Z, str(X + i), str(Y)) for i in range(radar.HOST_FAILURES + 1)]
    rain = radar.rain_tile_url("nowc", "none", "20261122120500", "20261122120500", Z, str(X), str(Y))
    for url in slow:
        assert run(radar.get_tile(url)) == (502, b"")
    assert calls == slow, "every one of them had its chance"
    assert run(radar.get_tile(other)) == (502, b"")
    assert calls == slow, "the cooling-down host was asked again"
    assert run(radar.get_tile(rain)) == (200, PNG), "another host is unaffected"
    radar._down_until["cyberjapandata.gsi.go.jp"] -= radar.HOST_COOLDOWN + 1   # the cooldown runs out
    # (not by patching time.monotonic: that is asyncio's clock too, and wait_for would never fire)
    run(radar.get_tile(other))
    assert calls[-1] == other, "the host is tried again after the cooldown"


def test_scattered_timeouts_do_not_cool_the_host_down(upstream):
    """One slow tile among hundreds blanked the whole radar for half a minute."""
    tiles = view_tiles()
    upstream["answers"] = {u: httpx.ReadTimeout("slow") for u in tiles[::2]}
    assert [run(radar.get_tile(u))[0] for u in tiles[:10]] == [502, 200] * 5
    assert upstream["calls"] == tiles[:10], "a tile was refused without asking"


def mock_client(monkeypatch, handler):
    monkeypatch.setattr(radar, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_download_streams_a_normal_tile(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(200, content=PNG))
    assert run(radar._download("https://example.test/t.png")) == (200, PNG)


def test_download_refuses_an_oversized_body(monkeypatch):
    monkeypatch.setattr(radar, "MAX_BODY", 1000)

    def chunks():
        for _ in range(5):
            yield PNG                                             # no content-length: streamed
    mock_client(monkeypatch, lambda req: httpx.Response(200, content=chunks()))
    assert run(radar.get_tile("https://example.test/big.png")) == (502, b"")
    mock_client(monkeypatch, lambda req: httpx.Response(200, content=b"x" * 10, headers={"content-length": "5000"}))
    assert run(radar.get_tile("https://example.test/big2.png")) == (502, b"")
    assert not radar.cache.entries


def test_download_passes_a_404_through(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(404, content=b"not found"))
    assert run(radar.get_tile("https://example.test/missing.png")) == (404, b"")


def test_cache_is_bounded_by_bytes_and_evicts_least_recently_used(monkeypatch):
    monkeypatch.setattr(radar, "ENTRY_OVERHEAD", 0)
    c = radar.TileCache(1000)
    c.put("a", 200, b"a" * 400)
    c.put("b", 200, b"b" * 400)
    assert c.get("a")                                  # a is now the most recent
    c.put("c", 200, b"c" * 400)                        # 1200 > 1000: evict b, not a
    assert set(c.entries) == {"a", "c"} and c.bytes == 800
    c.put("a", 200, b"a" * 100)                        # replacing re-counts, never double-counts
    assert c.bytes == 500
    c.put("huge", 200, b"h" * 1001)                    # bigger than the whole cache: not stored
    assert "huge" not in c.entries and c.bytes == 500
    c.put("d", 200, b"d" * 500)                        # exactly full is fine
    assert c.bytes == 1000
    c.put("e", 200, b"e" * 1)                          # one byte over: c, the oldest, goes
    assert list(c.entries) == ["a", "d", "e"] and c.bytes == 601
    c.put("f", 200, b"f" * 1000)                       # evicts as many as it takes
    assert list(c.entries) == ["f"] and c.bytes == 1000


def test_cache_charges_overhead_so_tiny_tiles_are_bounded_too():
    c = radar.TileCache(radar.ENTRY_OVERHEAD * 10)
    for i in range(50):
        c.put(str(i), 404, b"", ttl=60)
    assert len(c.entries) == 10


def test_default_cache_budgets():
    assert radar.cache.max_bytes == 32 * 1024 * 1024
    assert radar.images.max_bytes == 48 * 1024 * 1024


# --------------------------------------------------------------------------
# Live contract (deselected by default: `pytest -m live`)
# --------------------------------------------------------------------------
@pytest.mark.live
def test_live_frames_and_images():
    async def go():
        try:
            data = await radar.fetch_frames()
            frames = data["frames"]
            assert frames[data["now"]]["kind"] == "obs" and frames[-1]["kind"] == "fcst"
            assert any(f["layer"].startswith("rasrf/") for f in frames), "no 降水短時間予報 run was usable"
            assert any(f["coarse"] for f in data["quake"]) and not data["quake"][0]["coarse"], data["quake"]
            lat, lon = TOKYO["lat"], TOKYO["lon"]
            for f in (frames[0], frames[data["now"] + 1], frames[-1]):
                assert (await radar.view_rain(lat, lon, 1280, 832, *f["layer"].split("/")))[0] == 200, f["layer"]
            assert (await radar.view_base(lat, lon, 1280, 832))[0] == 200
            for f in (data["quake"][0], data["quake"][-1]):
                assert (await radar.quake_rain(*f["image"][:-4].split("/")[4:7]))[0] == 200, f["image"]
        finally:
            await radar.aclose()
    run(go())
