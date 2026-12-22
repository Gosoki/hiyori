"""P and S arrival times for the EEW screen: a countdown that is wrong is worse than none."""
import datetime
import json

import pytest

import config
import travel as T
from conftest import load_json
from earthquake import normalize_eew

TOKYO = config.CITIES[0]


def quake(lat=35.69, lon=139.69, depth=10, magnitude=7.0, time="2026/12/23 00:03:10", **extra):
    return {"originTime": time, "hypocenter": {"latitude": lat, "longitude": lon, "depth": depth,
                                               "magnitude": magnitude}, **extra}


def test_wave_speeds_are_those_of_the_earth():
    w = T.wave(quake(), [])
    at = {km: (p, s) for km, p, s in zip(w["km"], w["p"], w["s"])}
    for km in (200, 300, 600, 1000):
        p, s = at[km]
        assert 6 <= km / p <= 8, f"P at {km} km: {km / p:.2f} km/s"
        assert 3.5 <= km / s <= 4.5, f"S at {km} km: {km / s:.2f} km/s"


@pytest.mark.parametrize("depth", [0, 7, 10, 55, 100, 333, 700, 9999])
def test_fronts_move_outwards_and_p_leads(depth):
    w = T.wave(quake(depth=depth), [])
    assert len(w["km"]) == len(w["p"]) == len(w["s"])
    for front in (w["p"], w["s"]):
        assert all(a <= b for a, b in zip(front, front[1:])) and front[0] < front[-1]
    assert all(p < s for p, s in zip(w["p"][1:], w["s"][1:]))
    assert w["p"][0] >= min(depth, 700) / 9, "a deep quake is not at the surface at once"


def test_deeper_is_later_right_above():
    above = [T.wave(quake(depth=d), [TOKYO])["arrive"]["tokyo"] for d in (0, 10, 40, 60, 150)]
    assert above == sorted(above) and above[0] == 0


def test_each_city_gets_its_own_arrival():
    """2011-03-11, M9.0 off 三陸: under a minute for 仙台, about a minute and a half for 東京."""
    w = T.wave(quake(38.1, 142.9, 24, 9.0, "2011/03/11 14:46:18"), config.CITIES)
    a = w["arrive"]
    assert a["sendai"] < a["tokyo"] < a["nagoya"] < a["osaka"]
    assert 40 <= a["sendai"] <= 60 and 85 <= a["tokyo"] <= 110
    assert "naha" not in a, "beyond the travel-time table: no number rather than a guess"
    assert w["origin"] == datetime.datetime(2011, 3, 11, 5, 46, 18, tzinfo=datetime.timezone.utc).timestamp()


def test_no_countdown_to_nothing():
    """M4 under 熊本 must not count down to a shake nobody in Tokyo will notice."""
    small = T.wave(quake(32.8, 130.7, 10, 4.0), config.CITIES)
    assert "tokyo" not in small["arrive"] and "fukuoka" in small["arrive"]
    assert T.wave(quake(32.8, 130.7, 10, 1.0), config.CITIES)["arrive"] == {}
    for unknown in (None, -1):
        assert "tokyo" in T.wave(quake(32.8, 130.7, 10, unknown), config.CITIES)["arrive"], "unknown counts as yes"


@pytest.mark.parametrize("event", [
    {}, {"hypocenter": None}, quake(lat=None), quake(lon=None), quake(lat="35.6"),
    quake(lat=-200, lon=-200),                        # P2P's "unknown"
    quake(time=None), quake(time=""), quake(time="2026-12-23T00:03:10"),
    quake(assumed=True),                              # 仮定震源要素: the hypocentre is a placeholder
])
def test_no_usable_hypocentre_is_no_wave(event):
    assert T.wave(event, config.CITIES) is None


@pytest.mark.parametrize("depth", [None, -1, "10"])
def test_an_unknown_depth_is_taken_as_shallow(depth):
    assert T.wave(quake(depth=depth), config.CITIES) == T.wave(quake(depth=T.DEFAULT_DEPTH), config.CITIES)


def test_captured_eews():
    """The format the normalizer really writes (originTime above all), end to end."""
    events = [normalize_eew(m) for m in load_json("p2p_556.json")]
    waves = [T.wave(e, config.CITIES) for e in events]
    assert [w is None for w in waves] == [e["assumed"] for e in events]
    located = [w for w in waves if w]
    assert located and all("fukuoka" in w["arrive"] and "sapporo" not in w["arrive"] for w in located)   # all in 熊本
    assert json.loads(json.dumps(waves, allow_nan=False)) == waves, "not what the tablets would receive"


def test_the_table_is_monotonic():
    """Hand-copied numbers: a dropped digit would put a dent in the front."""
    for table in (T.P_TIMES, T.S_TIMES):
        assert len(table) == len(T.DEPTHS) and all(len(row) == len(T.KM) for row in table)
        assert all(a <= b for row in table for a, b in zip(row, row[1:]))
        assert all(a < b for a, b in zip([row[0] for row in table], [row[0] for row in table[1:]]))
    assert all(p < s for pr, sr in zip(T.P_TIMES, T.S_TIMES) for p, s in zip(pr[1:], sr[1:]))
