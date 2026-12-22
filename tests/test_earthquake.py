"""P2P bulletin normalization and the takeover state machine.

This is the only feature in the dashboard where being wrong has consequences, and
the bulletin format is not under our control — so the emphasis here is on "never
raises, never silently drops an alert" rather than on pretty output.
"""
import asyncio
import copy
import json
import random

import pytest

import earthquake as E
from conftest import load_json


# --------------------------------------------------------------------------
# Normalization
# --------------------------------------------------------------------------
def test_real_551_bulletins_all_normalize(p2p_quakes):
    assert p2p_quakes, "fixture is empty"
    for msg in p2p_quakes:
        ev = E.normalize_quake(msg)
        assert ev["kind"] == "quake"
        assert set(ev) >= {"id", "originTime", "hypocenter", "maxScale", "regions", "cancelled"}
        assert isinstance(ev["regions"], list)


def test_real_556_bulletins_all_normalize(p2p_eews):
    assert p2p_eews, "fixture is empty"
    for msg in p2p_eews:
        ev = E.normalize_eew(msg)
        assert ev["kind"] == "eew"
        assert isinstance(ev["regions"], list)


@pytest.mark.parametrize("msg", [
    {},
    {"code": 551},
    {"earthquake": None, "points": None, "issue": None},
    {"earthquake": {}, "points": [None, 3, "x"]},
    {"earthquake": {"hypocenter": None}, "points": [{"pref": None, "scale": "x"}]},
    {"issue": None, "earthquake": {"maxScale": "abc"}},
    {"points": [{"pref": "東京都", "scale": 10 ** 20}]},
])
def test_normalize_quake_survives_malformed(msg):
    """P2P sends explicit nulls; an exception here would tear down the live feed."""
    assert E.normalize_quake(msg)["kind"] == "quake"


@pytest.mark.parametrize("msg", [
    {},
    {"earthquake": None, "areas": None, "issue": None},
    {"areas": [None, "x"]},
    {"areas": [{"scaleTo": 99, "scaleFrom": 45, "pref": None, "name": "東京"}]},
    {"issue": None, "earthquake": {"hypocenter": {"reduceName": "X"}}},
])
def test_normalize_eew_survives_malformed(msg):
    assert E.normalize_eew(msg)["kind"] == "eew"


def test_eew_scale_to_99_falls_back_to_scale_from():
    """scaleTo=99 means "or above" — unmapped, so the known lower bound must show."""
    ev = E.normalize_eew({"areas": [{"pref": "東京", "scaleTo": 99, "scaleFrom": 45}]})
    assert ev["maxScale"] == 45
    assert ev["maxIntensity"] == "5弱"


def test_regions_keep_the_strongest_per_prefecture():
    ev = E.normalize_quake({"points": [
        {"pref": "東京都", "scale": 20}, {"pref": "東京都", "scale": 50},
        {"pref": "千葉県", "scale": 30}, {"pref": "", "scale": 70},
    ]})
    assert [(r["name"], r["scale"]) for r in ev["regions"]] == [("東京都", 50), ("千葉県", 30)]


@pytest.mark.parametrize("value,expected", [
    (10, "1"), (45, "5弱"), (46, "5弱"), (50, "5強"), (70, "7"),
    (-1, ""), (99, ""), (None, ""), ("x", ""), ("50", "5強"),
])
def test_scale_label(value, expected):
    assert E.scale_label(value) == expected


# --------------------------------------------------------------------------
# Identity / dedup
# --------------------------------------------------------------------------
def test_quake_key_is_always_a_string():
    assert E.quake_key({}) == ""
    assert E.quake_key({"id": "a"}) == "a"
    assert E.quake_key({"originTime": "t", "id": "a"}) == "t"   # the quake, not the bulletin


def test_an_eew_is_keyed_by_event_id_because_jma_revises_its_origin_time(p2p_eews):
    """In the captured feed the same eventId reports 16:27:18 in 第1報 and
    16:27:15 in 第2報. Keyed by time, a キャンセル報 could never retract the 第1報
    on screen, and a dismissed 第1報 would pop straight back as 第2報."""
    by_event = {}
    for m in p2p_eews:
        ev = E.normalize_eew(m)
        by_event.setdefault(ev["id"], set()).add(ev["originTime"])
    revised = [eid for eid, times in by_event.items() if len(times) > 1]
    assert revised, "fixture no longer shows a revised origin time — find another"
    for m in p2p_eews:
        ev = E.normalize_eew(m)
        assert E.quake_key(ev) == ev["id"]


def test_cancel_reaches_an_eew_whose_origin_time_was_revised():
    svc, _ = make_service()
    first = {"code": 556, "issue": {"eventId": "E9", "serial": 1},
             "earthquake": {"originTime": "2026/08/05 16:27:18"},
             "areas": [{"pref": "東京", "scaleTo": 55}]}
    asyncio.run(svc._handle(json.dumps(first)))
    assert svc.active()["kind"] == "eew"
    cancel = {"code": 556, "cancelled": True, "issue": {"eventId": "E9", "serial": 2},
              "earthquake": {"originTime": "2026/08/05 16:27:15"}, "areas": []}
    asyncio.run(svc._handle(json.dumps(cancel)))
    assert svc.active() is None, "the retraction did not reach the screen"


def test_merge_recent_replaces_an_earlier_bulletin_of_the_same_quake():
    first = {"originTime": "T1", "bulletin": "ScalePrompt"}
    second = {"originTime": "T1", "bulletin": "DetailScale"}
    other = {"originTime": "T0"}
    out = E._merge_recent([other, first], second, cap=5)
    assert out[0] == second
    assert first not in out
    assert other in out


def test_merge_recent_orders_by_origin_time_not_arrival():
    """A's 詳報 can land after B's first bulletin; "latest quake" must still be B."""
    a, b = {"originTime": "2026/08/05 18:00:00"}, {"originTime": "2026/08/05 18:03:00"}
    recent = E._merge_recent([], a, cap=5)
    recent = E._merge_recent(recent, b, cap=5)
    recent = E._merge_recent(recent, dict(a, bulletin="DetailScale"), cap=5)   # A's follow-up arrives last
    assert [e["originTime"] for e in recent] == [b["originTime"], a["originTime"]]


def test_merge_recent_honours_the_cap():
    recent = [{"originTime": f"T{i}"} for i in range(10)]
    assert len(E._merge_recent(recent, {"originTime": "NEW"}, cap=3)) == 3


# --------------------------------------------------------------------------
# Service behaviour
# --------------------------------------------------------------------------
def make_service(**kw):
    seen = []

    async def on_event(ev):
        seen.append(ev)

    svc = E.EarthquakeService("ws://test", 90, on_event, **kw)
    return svc, seen


def test_handle_publishes_and_stamps(p2p_quakes):
    svc, seen = make_service()
    asyncio.run(svc._handle(json.dumps(p2p_quakes[0])))
    assert len(seen) == 1
    ev = seen[0]
    assert ev["holdFor"] == 90 and ev["expiresAt"] > 0 and ev["receivedAt"]
    assert ev["source"] == "p2p"
    assert svc.active() is ev


@pytest.mark.parametrize("raw", ["", "null", "[]", "3", "true", "{", "\x00", '{"code":"551"}'])
def test_handle_ignores_garbage_frames(raw):
    svc, seen = make_service()
    asyncio.run(svc._handle(raw))
    assert seen == []


def test_handle_never_raises_on_mutated_bulletins(p2p_quakes, p2p_eews):
    """A malformed bulletin must not reach run()'s reconnect path: that drops the
    live feed for 5s, precisely when quakes arrive in bursts."""
    rng = random.Random(1234)
    real = p2p_quakes + p2p_eews

    def fuzz(obj, depth=0):
        if depth > 4:
            return obj
        if isinstance(obj, dict):
            out = {}
            for k, v in obj.items():
                r = rng.random()
                if r < 0.10:
                    continue
                elif r < 0.20:
                    out[k] = None
                elif r < 0.26:
                    out[k] = "☠"
                elif r < 0.30:
                    out[k] = []
                else:
                    out[k] = fuzz(v, depth + 1)
            return out
        if isinstance(obj, list):
            return [None if rng.random() < 0.15 else fuzz(v, depth + 1) for v in obj]
        return obj

    svc, _ = make_service()
    for _ in range(1500):
        msg = fuzz(copy.deepcopy(rng.choice(real)))
        asyncio.run(svc._handle(json.dumps(msg, default=str)))   # must not raise


def test_drill_eew_is_hidden_unless_configured():
    drill = {"code": 556, "test": True, "areas": [{"pref": "東京", "scaleTo": 50}]}
    svc, seen = make_service(show_test=False)
    asyncio.run(svc._handle(json.dumps(drill)))
    assert seen == []
    svc, seen = make_service(show_test=True)
    asyncio.run(svc._handle(json.dumps(drill)))
    assert len(seen) == 1


def test_cancel_only_retracts_its_own_event():
    """A cancellation must not blank an unrelated takeover that is still up."""
    svc, _ = make_service()
    quake = {"code": 551, "id": "A", "earthquake": {"time": "2026/08/05 10:00:00", "maxScale": 50},
             "issue": {"type": "DetailScale"}, "points": [{"pref": "東京都", "scale": 50}]}
    asyncio.run(svc._handle(json.dumps(quake)))
    assert svc.active()

    unrelated = {"code": 556, "cancelled": True, "issue": {"eventId": "ZZ", "serial": 1},
                 "earthquake": {"originTime": "2026/08/05 23:59:59"}, "areas": []}
    asyncio.run(svc._handle(json.dumps(unrelated)))
    assert svc.active(), "an unrelated cancel wiped the active event"

    eew = {"code": 556, "issue": {"eventId": "E1", "serial": 1},
           "earthquake": {"originTime": "2026/08/05 11:00:00"},
           "areas": [{"pref": "東京", "scaleTo": 50}]}
    asyncio.run(svc._handle(json.dumps(eew)))
    assert svc.active()["kind"] == "eew"
    asyncio.run(svc._handle(json.dumps(dict(eew, cancelled=True))))
    assert svc.active() is None, "a matching cancel should have cleared it"


def test_active_expires_on_the_servers_clock():
    svc, _ = make_service()
    svc.current = {"expiresAt": E._now() - 1}
    assert svc.active() is None
    svc.current = {"expiresAt": E._now() + 60}
    assert svc.active() is not None
    svc.current = {}                       # missing key must not raise
    assert svc.active() is None


def test_only_quakes_enter_the_browse_list():
    """The 🗾 list is 地震情報 history; an EEW is a prediction, not a record."""
    svc, _ = make_service()
    asyncio.run(svc._handle(json.dumps({
        "code": 556, "issue": {"eventId": "E", "serial": 1},
        "earthquake": {"originTime": "2026/08/05 11:00:00"},
        "areas": [{"pref": "東京", "scaleTo": 50}]})))
    assert svc.recent == []


def test_knows_recognises_a_quake_already_reported():
    svc, _ = make_service()
    svc.recent = [{"originTime": "2026/08/05 18:06:00"}]
    assert svc.knows({"originTime": "2026/08/05 18:06:00"})
    assert not svc.knows({"originTime": "2026/08/05 18:07:00"})
    assert not svc.knows({})               # keyless event is never "known"


def test_offline_for_is_zero_while_connected():
    svc, _ = make_service()
    svc.connected = True
    assert svc.offline_for() == 0
    svc.connected = False
    svc.connected_since = E._now() - 120
    assert 119 <= svc.offline_for() <= 121


def test_status_shape():
    svc, _ = make_service()
    assert set(svc.status()) == {"connected", "offlineFor", "lastMessageAge", "reconnects", "lastError"}


# --------------------------------------------------------------------------
# History
# --------------------------------------------------------------------------
def test_history_folds_the_bulletins_of_one_quake(p2p_quakes, monkeypatch):
    async def get_list(url, **params):
        return p2p_quakes if url == E.P2P_HISTORY_URL else []

    monkeypatch.setattr(E, "_get_list", get_list)
    svc, seen = make_service()
    asyncio.run(svc.refresh())
    out = svc.recent
    assert seen == [], "history is not news"
    assert 0 < len(out) <= 5
    keys = [E.quake_key(e) for e in out]
    assert len(keys) == len(set(keys)), "the same quake appears twice"
    assert keys == sorted(keys, reverse=True), "newest quake first"


# --------------------------------------------------------------------------
# What a reconnecting / polling tablet gets to see
# --------------------------------------------------------------------------
def _q551(t, scale, issue="DetailScale", points=True):
    return {"code": 551, "id": t, "earthquake": {"time": t, "maxScale": scale},
            "issue": {"type": issue},
            "points": [{"pref": "東京都", "scale": scale}] if points and scale > 0 else []}


def test_an_intensity_less_followup_does_not_hide_the_takeover():
    """The 震源に関する情報 between 震度速報 and 各地の震度 carries maxScale -1. A tablet
    that reconnects in that window must still be handed the 震度 it should show."""
    svc, _ = make_service()
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:00:00", 30, "ScalePrompt"))))
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:00:00", -1, "Destination", points=False))))
    assert svc.active()["maxScale"] == 30
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:00:00", 40, "DetailScale"))))
    assert svc.active()["maxScale"] == 40, "the detailed report should have replaced the prompt"


def test_a_weaker_aftershock_does_not_hide_a_major_takeover():
    svc, _ = make_service()
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:00:00", 55))))
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:00:40", 20))))
    assert svc.active()["maxScale"] == 55
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:01:10", 60))))
    assert svc.active()["maxScale"] == 60, "a stronger new quake must take over"


def test_anything_replaces_an_expired_takeover():
    svc, _ = make_service()
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:00:00", 55))))
    svc.current["expiresAt"] = E._now() - 1
    asyncio.run(svc._handle(json.dumps(_q551("2026/08/04 23:30:00", 10))))
    assert svc.active()["maxScale"] == 10


# --------------------------------------------------------------------------
# A flapping upstream is not "up"
# --------------------------------------------------------------------------
def test_a_flapping_connection_does_not_reset_offline_for_or_spam_the_log(monkeypatch, caplog):
    """A server that completes the handshake and drops the socket at once must not
    read as "connected 5 s ago" forever — that would keep the JMA fallback from ever
    arming — nor log a lost/reconnected pair every 5 seconds."""
    import logging
    clock = {"t": 1000.0}
    monkeypatch.setattr(E, "_now", lambda: clock["t"])

    class Flap:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration                 # server closes right after the upgrade

    monkeypatch.setattr(E.websockets, "connect", lambda *a, **kw: Flap())
    n = {"i": 0}

    async def fake_sleep(sec):
        clock["t"] += sec
        n["i"] += 1
        if n["i"] >= 50:
            raise asyncio.CancelledError

    monkeypatch.setattr(E.asyncio, "sleep", fake_sleep)
    svc, _ = make_service()
    with caplog.at_level(logging.WARNING, logger="hiyori.earthquake"):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(svc.run())
    assert svc.reconnects == 50
    assert svc.offline_for() >= 200, f"offline_for pinned at {svc.offline_for()} by the flapping"
    assert not any("lost" in r.message for r in caplog.records), "a flap was logged as an outage"


def test_a_held_session_counts_and_the_flaps_after_it_stay_quiet(monkeypatch, caplog):
    """One real session (two minutes up), then a server that flaps: the loss is
    logged once, offline_for() runs from the end of the real session, and the
    flaps neither log nor reset it."""
    import logging
    clock = {"t": 1000.0}
    monkeypatch.setattr(E, "_now", lambda: clock["t"])
    sessions = {"n": 0}

    class Sock:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            sessions["n"] += 1
            if sessions["n"] == 1:
                clock["t"] += 120                    # the first session genuinely held
            raise StopAsyncIteration                 # then every connect drops at once

    monkeypatch.setattr(E.websockets, "connect", lambda *a, **kw: Sock())
    n = {"i": 0}

    async def fake_sleep(sec):
        clock["t"] += sec
        n["i"] += 1
        if n["i"] >= 20:
            raise asyncio.CancelledError

    monkeypatch.setattr(E.asyncio, "sleep", fake_sleep)
    svc, _ = make_service()
    with caplog.at_level(logging.WARNING, logger="hiyori.earthquake"):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(svc.run())
    # down since t=1120 (the held session's end), 20 retries of 5 s → 100 s — not
    # 220 s from when it opened: that read a day-long session's drop as a day down
    # and armed the JMA fallback (and the 🗾 amber dot) a minute after any blip
    assert svc.offline_for() == 100, "offline_for should run from the end of the held session"
    assert sum("lost" in r.message for r in caplog.records) == 1
    assert not any("reconnected" in r.message for r in caplog.records), "a flap was logged as a recovery"


# ------------------------------------------------------------ Wolfx 予報 feed
def wolfx(serial=1, **over):
    """A real Wolfx frame (佐渡付近, 予報 最大震度3), re-stamped as just announced."""
    m = load_json("wolfx_jma_eew.json")
    m.update({"Serial": serial,
              "AnnouncedTime": E.datetime.datetime.now(E._JST).strftime("%Y/%m/%d %H:%M:%S")})
    m.update(over)
    return json.dumps(m, ensure_ascii=False)


def p2p_warning(p2p_eews, serial):
    """P2P's 556 (警報) for the same quake as the Wolfx fixture."""
    warn = copy.deepcopy(p2p_eews[0])
    warn["issue"].update(eventId="20261118183714", serial=str(serial))
    return json.dumps(warn)


def test_wolfx_forecast_normalizes_to_the_p2p_eew_shape(p2p_eews):
    assert set(E.normalize_wolfx_eew(json.loads(wolfx(7)))) == set(E.normalize_eew(p2p_eews[0]))
    svc, seen = make_service()
    asyncio.run(svc.handle_wolfx(wolfx(7), 180))
    [ev] = seen
    assert ev["source"] == "wolfx" and ev["kind"] == "eew" and ev["warn"] is False
    assert ev["id"] == "20261118183714" and ev["bulletin"] == "7予報"
    assert ev["maxScale"] == 30 and ev["maxIntensity"] == "3" and ev["regions"] == []
    assert ev["hypocenter"]["name"] == "佐渡付近" and ev["hypocenter"]["magnitude"] == 4.9


def test_wolfx_repeats_and_late_serials_are_dropped():
    svc, seen = make_service()
    for s in (1, 1, 3, 2, 3, 4):
        asyncio.run(svc.handle_wolfx(wolfx(s), 180))
    assert [e["bulletin"] for e in seen] == ["1予報", "3予報", "4予報"]


# Wolfx's documented WarnArea: Shindo1 is the area's upper bound, Shindo2 its lower
AREAS = [
    {"Chiiki": "新潟県佐渡", "Shindo1": "5弱", "Shindo2": "4", "Type": "警報", "Arrive": False},
    {"Chiiki": "新潟県中越", "Shindo1": "4", "Shindo2": "3", "Type": "警報", "Arrive": False},
    {"Chiiki": "北海道道南", "Shindo1": "5強", "Shindo2": "5弱", "Type": "警報", "Arrive": False},
    {"Chiiki": "伊豆諸島北部", "Shindo1": "4", "Shindo2": "3", "Type": "警報", "Arrive": False},
]


def test_a_wolfx_warning_maps_its_areas_to_prefectures():
    broken = [{"Chiiki": ["x"], "Shindo1": "6強"}, {"Chiiki": None, "Shindo1": "4"}, None, "x"]
    ev = E.normalize_wolfx_eew(json.loads(
        wolfx(3, isWarn=True, MaxIntensity="5強", WarnArea=AREAS + broken)))
    assert ev["warn"] is True and ev["bulletin"] == "3警報" and ev["maxScale"] == 50
    assert [(r["name"], r["label"]) for r in ev["regions"]] == [
        ("北海道", "5強"), ("新潟県", "5弱"), ("東京都", "4")], "a malformed area must be skipped, not fatal"


def test_an_assumed_hypocentre_shows_unknown_not_jmas_placeholders(p2p_eews):
    """仮定震源要素: JMA's M1.0 / 10 km are placeholders, not a tiny shallow quake."""
    assumed = [m for m in p2p_eews if (m.get("earthquake") or {}).get("condition") == "仮定震源要素"]
    assert assumed, "fixture no longer has a 仮定震源要素 bulletin"
    for m in assumed:
        hypo = E.normalize_eew(m)["hypocenter"]
        assert hypo["magnitude"] == -1 and hypo["depth"] == -1
    hypo = E.normalize_wolfx_eew(json.loads(wolfx(1, isAssumption=True, Magnitude=1.0)))["hypocenter"]
    assert hypo["magnitude"] == -1 and hypo["depth"] == -1
    assert E.normalize_wolfx_eew(json.loads(wolfx(1)))["hypocenter"]["magnitude"] == 4.9


def test_a_warning_goes_out_from_whichever_source_is_first(p2p_eews):
    """A 警報 outranks a 予報 (same serial included). P2P numbers only the 警報, so its
    copies cannot be placed among JMA's 第N報: once Wolfx's 警報 is up they could only
    put older numbers back, and they stay out."""
    warn = dict(isWarn=True, MaxIntensity="5弱", WarnArea=AREAS)
    svc, seen = make_service()
    asyncio.run(svc.handle_wolfx(wolfx(2), 180))                 # 予報 第2報
    asyncio.run(svc.handle_wolfx(wolfx(2, **warn), 180))         # 警報 第2報 outranks it
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 2)))           # P2P's copy: re-render
    asyncio.run(svc.handle_wolfx(wolfx(2, **warn), 180))         # repeat
    asyncio.run(svc.handle_wolfx(wolfx(3), 180))                 # a 予報 never follows a 警報
    asyncio.run(svc.handle_wolfx(wolfx(4, **warn), 180))         # newer 警報
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 3)))           # P2P late with an older one
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 4)))           # P2P's copy of the latest
    assert [(e["source"], e["bulletin"]) for e in seen] == [
        ("wolfx", "2予報"), ("wolfx", "2警報"), ("wolfx", "4警報")]

    svc, seen = make_service()                                   # P2P first this time
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 1)))
    asyncio.run(svc.handle_wolfx(wolfx(1, **warn), 180))
    asyncio.run(svc.handle_wolfx(wolfx(1), 180))
    assert [(e["source"], e["warn"]) for e in seen] == [("p2p", True), ("wolfx", True)]

    svc, seen = make_service()                                   # Wolfx's 警報 named no areas: P2P's do
    asyncio.run(svc.handle_wolfx(wolfx(1, isWarn=True, MaxIntensity="5弱"), 180))
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 1)))
    assert [e["source"] for e in seen] == ["wolfx", "p2p"] and seen[1]["areas"]

    svc, seen = make_service()                                   # a 警報 fails safe on intensity
    asyncio.run(svc.handle_wolfx(wolfx(1, isWarn=True, MaxIntensity="不明"), 180))
    assert [e["maxScale"] for e in seen] == [-1]


def test_wolfx_drops_replays_drills_unknown_intensity_and_noise():
    replay = json.dumps(load_json("wolfx_jma_eew.json"), ensure_ascii=False)   # announced long ago
    svc, seen = make_service()
    for raw in [replay, wolfx(1, isTraining=True), wolfx(2, MaxIntensity="不明"),
                wolfx(3, AnnouncedTime="garbage"), wolfx(None), wolfx(4, EventID=""),
                '{"type":"heartbeat","ver":26}', "", "null", "[]", "{", "\x00"]:
        asyncio.run(svc.handle_wolfx(raw, 180))
    assert seen == []
    svc, seen = make_service(show_test=True)
    asyncio.run(svc.handle_wolfx(wolfx(1, isTraining=True), 180))
    assert len(seen) == 1


def test_a_wolfx_cancel_always_goes_out(p2p_eews):
    """Retracting twice is harmless; a cancel lost because P2P had warned (or the
    frame is marked 警報, or carries no intensity) would leave a false alarm up."""
    svc, seen = make_service()
    asyncio.run(svc.handle_wolfx(wolfx(1), 180))
    asyncio.run(svc.handle_wolfx(wolfx(2, isCancel=True, MaxIntensity="不明"), 180))
    assert [e["cancelled"] for e in seen] == [False, True]
    assert svc.active() is None
    svc, seen = make_service()
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 1)))
    asyncio.run(svc.handle_wolfx(wolfx(2, isCancel=True, isWarn=True), 180))
    assert [(e["source"], e["cancelled"]) for e in seen] == [("p2p", False), ("wolfx", True)]
    assert svc.active() is None


def test_nothing_of_a_cancelled_eew_goes_out_again(p2p_eews):
    """JMA issues nothing after a 取消報: the slower source's late copy of the
    retracted 警報 must not put the false alarm back on every screen."""
    warn = dict(isWarn=True, MaxIntensity="5弱")
    svc, seen = make_service()
    asyncio.run(svc.handle_wolfx(wolfx(1, **warn), 180))
    asyncio.run(svc.handle_wolfx(wolfx(2, isCancel=True), 180))      # Wolfx marks its cancel 予報
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 1)))               # P2P's 第1報 arrives late
    asyncio.run(svc.handle_wolfx(wolfx(3, **warn), 180))
    asyncio.run(svc.handle_wolfx(wolfx(3), 180))
    asyncio.run(svc.handle_wolfx(wolfx(2, isCancel=True), 180))      # a cancel still always goes out
    assert [(e["source"], e["bulletin"], e["cancelled"]) for e in seen] == [
        ("wolfx", "1警報", False), ("wolfx", "2予報", True), ("wolfx", "2予報", True)]
    assert svc.active() is None


def test_a_forecast_never_takes_the_snapshot_from_a_warning(p2p_eews):
    """What a reconnecting tablet is handed must match what the live ones show:
    a 予報 never covers another quake's 警報 (quake.js), whatever their 震度."""
    svc, seen = make_service()
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 1)))
    asyncio.run(svc.handle_wolfx(wolfx(1, EventID="20261118999999", MaxIntensity="7"), 180))
    assert len(seen) == 2, "the 予報 still goes out live"
    assert svc.active()["id"] == "20261118183714", "the 予報 replaced the 警報 in the snapshot"

    svc, _ = make_service()
    asyncio.run(svc.handle_wolfx(wolfx(1, EventID="20261118999999", MaxIntensity="7"), 180))
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 1)))
    assert svc.active()["id"] == "20261118183714", "a 警報 must replace another quake's 予報"

    # the 震度速報 that follows a 警報 is a different screen (kind "quake"), and it
    # still replaces the 警報 as before: only a 予報 is held back
    svc, _ = make_service()
    asyncio.run(svc._handle(p2p_warning(p2p_eews, 1)))
    s = svc.active()["maxScale"]
    asyncio.run(svc._handle(json.dumps(_q551("2026/11/18 18:37:00", max(s, 10), "ScalePrompt"))))
    assert svc.active()["kind"] == "quake", "the 震度速報 after a 警報 was held back"


def test_wolfx_never_raises_on_mutated_frames():
    rng = random.Random(4321)
    base = json.loads(wolfx(1))
    svc, _ = make_service()
    for i in range(800):
        m = {k: rng.choice([v, None, "☠", [], {}, -1, True]) if rng.random() < 0.3 else v
             for k, v in base.items()}
        m["Serial"] = i if rng.random() < 0.9 else m.get("Serial")
        asyncio.run(svc.handle_wolfx(json.dumps(m, ensure_ascii=False), 180))   # must not raise
