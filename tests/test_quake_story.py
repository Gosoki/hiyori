"""One quake from its first 予報 to its last 各地の震度: what the wall shows along the way.

fixtures/quake_20261218.json is the real thing — every message the two feeds sent for
the M7.2 off eastern Hokkaido on 2026-12-18 (37 EEW reports, 8 地震情報), in arrival
order; its 各地の震度 are thinned to one station per area. Before this was handled as
one story the screens flipped between the EEW and the 地震情報 ten times.
"""
import asyncio
import json
import time

import pytest

import config
import earthquake as E
import main
from conftest import load_json

STORY = load_json("quake_20261218.json")
DAY = E._jst("2026/12/18 00:00:00")


@pytest.fixture
def clock(monkeypatch):
    now = {"t": DAY}
    monkeypatch.setattr(E, "_now", lambda: now["t"])
    return now


def service(**kw):
    seen = []

    async def on_event(ev):
        seen.append(dict(ev))              # as sent: the service goes on updating its own copy

    return E.EarthquakeService("ws://test", 120, on_event, **kw), seen


async def play(svc, clock, messages=STORY):
    """Feed the messages at their own times; after each: (message, /current)."""
    for x in messages:
        clock["t"] = DAY + x["at"]
        if x["src"] == "wolfx":
            await svc.handle_wolfx(json.dumps(x["msg"]), 180)
        else:
            await svc._handle(json.dumps(x["msg"]))
        yield x["msg"], svc.active()


def collect(svc, clock, messages=STORY):
    async def go():
        return [(m, dict(c) if c else None) async for m, c in play(svc, clock, messages)]
    return asyncio.run(go())


def bulletin(svc_msg):
    return svc_msg.get("issue", {}).get("type")


# --------------------------------------------------------------------------
# 2026-12-18
# --------------------------------------------------------------------------
def test_the_screen_goes_from_the_eew_to_the_report_once(clock):
    svc, seen = service()
    steps = collect(svc, clock)
    kinds = [c["kind"] for _, c in steps if c]
    flips = sum(a != b for a, b in zip(kinds, kinds[1:]))
    assert flips == 1 and kinds[0] == "eew" and kinds[-1] == "quake"
    live = [e["kind"] for e in seen]
    assert live == sorted(live), "an EEW report followed the measured intensities"


def test_measured_beats_predicted_even_when_weaker(clock):
    svc, _ = service()
    steps = collect(svc, clock)
    first = next(c for m, c in steps if bulletin(m) == "ScalePrompt")
    assert (first["kind"], first["maxIntensity"], first["forecast"]) == ("quake", "5強", "6弱")
    assert first["eewId"] == "20261218215508"


def test_no_bulletin_blanks_what_an_earlier_one_said(clock):
    svc, _ = service()
    steps = [(bulletin(m), c) for m, c in collect(svc, clock) if m.get("code") == 551]
    prompt, dest = steps[0][1], next(c for b, c in steps if b == "Destination")
    assert prompt["hypocenter"]["fromEew"] and prompt["hypocenter"]["name"] == "北海道東方沖"
    assert dest["maxIntensity"] == "5強" and dest["areas"], "the 震源に関する情報 lost the intensities"
    assert "fromEew" not in dest["hypocenter"] and dest["hypocenter"]["depth"] == 40
    after = steps[[b for b, _ in steps].index("Destination") + 1]     # one more 震度速報, which names no epicentre
    assert after[0] == "ScalePrompt" and after[1]["hypocenter"]["depth"] == 40
    assert after[1]["tsunami"] == "NonEffective", "a 震度速報 put the tsunami row back to 調査中"
    areas = [len(c["areas"]) for _, c in steps]
    assert areas == sorted(areas), "areas disappeared from the map along the way"


def test_the_eew_names_the_same_areas_as_the_map(clock):
    svc, seen = service()
    collect(svc, clock)
    known = {a["n"] for a in json.load(open(config_path("frontend", "japan.map.json"), encoding="utf-8"))["areas"]}
    used = {a["name"] for e in seen for a in e["areas"]}
    assert used and used <= known, used - known


def config_path(*parts):
    import pathlib
    return pathlib.Path(__file__).resolve().parent.parent.joinpath(*parts)


def test_an_eew_that_grows_after_the_report_is_news_again(clock):
    """The rule that keeps later EEW reports off the screen must not hide a new danger."""
    svc, seen = service()
    collect(svc, clock, [x for x in STORY if x["msg"].get("issue", {}).get("type") != "DetailScale"])
    grown = json.loads(json.dumps(next(x["msg"] for x in STORY if x["msg"].get("Serial") == 36)))
    grown.update(Serial=99, MaxIntensity="7")
    asyncio.run(svc.handle_wolfx(json.dumps(grown), 1e6))
    clock["t"] = E._jst(grown["AnnouncedTime"])
    asyncio.run(svc.handle_wolfx(json.dumps(grown), 1e6))
    assert seen[-1]["kind"] == "eew" and svc.active()["maxIntensity"] == "7"


def test_a_report_of_another_quake_does_not_end_a_warning(clock):
    svc, _ = service()
    collect(svc, clock, STORY[:20])
    other = {"code": 551, "id": "x", "issue": {"type": "ScalePrompt"}, "points": [
        {"addr": "鹿児島県薩摩", "pref": "鹿児島県", "isArea": True, "scale": 55}],
        "earthquake": {"time": "2026/12/18 21:52:00", "maxScale": 55, "domesticTsunami": "Checking", "hypocenter": {}}}
    asyncio.run(svc._handle(json.dumps(other)))
    assert svc.active()["kind"] == "eew"
    assert svc.recent[0]["id"] == "x", "it still belongs in the list"


@pytest.mark.parametrize("late,shown", [(30, True), (600, False)])
def test_a_replayed_report_gets_only_what_is_left_of_its_hold(clock, late, shown):
    """Wolfx repeats its last report on connect: a restart must not bring an old alarm back."""
    svc, seen = service()
    msg = next(x["msg"] for x in STORY if x["msg"].get("Serial") == 28)
    clock["t"] = E._jst(msg["AnnouncedTime"]) + late
    asyncio.run(svc.handle_wolfx(json.dumps(msg), 3600))
    assert bool(seen) is shown
    if shown:
        assert seen[0]["holdFor"] == 90


# --------------------------------------------------------------------------
# Two quakes at once
# --------------------------------------------------------------------------
def eew(eid, serial=1, intensity="6強", lat=37.5, lon=137.2, warn=True):
    at = f"{eid[:4]}/{eid[4:6]}/{eid[6:8]} {eid[8:10]}:{eid[10:12]}:{eid[12:]}"
    return {"type": "jma_eew", "EventID": eid, "Serial": serial, "AnnouncedTime": at, "OriginTime": at,
            "Hypocenter": "能登半島沖", "Latitude": lat, "Longitude": lon, "Magunitude": 7.0, "Depth": 10,
            "MaxIntensity": intensity, "isWarn": warn, "isCancel": False, "isAssumption": False,
            "WarnArea": [{"Chiiki": "石川県能登", "Shindo1": intensity, "Shindo2": intensity}]}


def wolfx(svc, *messages):
    for m in messages:
        asyncio.run(svc.handle_wolfx(json.dumps(m), 180))


def flash(t, scale, area, mid, kind="ScalePrompt", **kw):
    """A 震度速報 of a quake first felt at `t` (P2P cuts it to the minute)."""
    return report(kind, scale, t=t, areas=[(area, scale)], hypo=False, mid=mid, **kw)


def test_the_report_of_the_quake_before_does_not_take_a_live_warning_down(clock):
    """A at 21:55:08, B at 21:56:10: A's 震度速報 is not about B's EEW, 70 s later."""
    svc, seen = service()
    clock["t"] = E._jst("2026/12/18 21:56:18")
    wolfx(svc, eew("20261218215610"))
    clock["t"] += 22
    give(svc, flash("2026/12/18 21:55:00", 40, "石川県能登", "a"))
    assert "eewId" not in seen[-1] and svc.active()["kind"] == "eew"
    wolfx(svc, eew("20261218215610", serial=2))
    assert seen[-1]["report"] == 2, "B's own reports must go on"


def test_a_report_goes_to_the_eew_closest_in_time(clock):
    svc, seen = service()
    clock["t"] = E._jst("2026/12/18 21:56:20")
    wolfx(svc, eew("20261218215550", intensity="4", warn=False), eew("20261218215603", intensity="5弱"))
    clock["t"] += 65
    give(svc, flash("2026/12/18 21:55:00", 40, "石川県能登", "a"))
    assert seen[-1]["eewId"] == "20261218215550"
    give(svc, flash("2026/12/18 21:56:00", 45, "石川県能登", "b"))
    assert seen[-1]["eewId"] == "20261218215603"


@pytest.mark.parametrize("other", [("2", 31.8, 131.9), ("3", 37.6, 137.4)])
@pytest.mark.parametrize("kind", ["ScalePrompt", "DetailScale"])
def test_a_report_goes_to_the_eew_that_fits_it_best_not_to_a_small_one_of_the_same_minute(clock, other, kind):
    """…neither to one far away nor to an aftershock's."""
    svc, seen = service()
    at(clock, "2026/12/18 21:56:00")
    small = dict(eew("20261218215535", intensity=other[0], lat=other[1], lon=other[2], warn=False), WarnArea=None)
    wolfx(svc, eew("20261218215508", intensity="6弱"), small)
    msg = report(kind, 50, t="2026/12/18 21:55:00", areas=[("石川県能登", 50), ("富山県西部", 40)], hypo=kind == "DetailScale")
    if kind == "DetailScale":
        sized(msg, 7.0, 37.5, 137.2)
    at(clock, "2026/12/18 21:56:40")
    give(svc, msg)
    assert seen[-1]["eewId"] == "20261218215508" and svc.active()["kind"] == "quake"
    assert seen[-1]["hypocenter"]["latitude"] == 37.5


@pytest.mark.parametrize("main_shock", ["20261218215525", "20261218215602"])
@pytest.mark.parametrize("known", [True, False])
def test_a_foreshocks_report_does_not_take_the_main_shocks_warning_down(clock, main_shock, known):
    """Same prefecture, same minute or the next; its own 予報 names no areas, or never came."""
    svc, seen = service()
    at(clock, "2026/12/18 21:55:15")
    if known:
        wolfx(svc, dict(eew("20261218215510", intensity="4", warn=False), WarnArea=None))
    clock["t"] = E._jst(f"2026/12/18 21:{main_shock[10:12]}:{main_shock[12:]}") + 10
    wolfx(svc, eew(main_shock, intensity="6強"))
    at(clock, "2026/12/18 21:56:40" if main_shock.endswith("602") or known else "2026/12/18 21:56:08")
    give(svc, flash("2026/12/18 21:55:00", 40, "石川県能登", "fore"))
    assert svc.active()["kind"] == "eew" and seen[-1].get("eewId") != main_shock
    wolfx(svc, dict(eew(main_shock, serial=5, intensity="6強"), AnnouncedTime="2026/12/18 21:56:41"))
    assert seen[-1]["report"] == 5, "its own reports must go on"


def test_an_eew_first_heard_of_after_the_report_is_no_news(clock):
    """Wolfx was away; back again, it repeats the last EEW — predicted over measured."""
    svc, seen = service()
    at(clock, "2026/12/18 21:56:40")
    give(svc, flash("2026/12/18 21:55:00", 40, "石川県能登", "a"))
    late = dict(eew("20261218215510", serial=9, intensity="5弱"), AnnouncedTime="2026/12/18 21:56:20")
    wolfx(svc, late)
    assert len(seen) == 1 and svc.active()["kind"] == "quake"
    wolfx(svc, dict(late, Serial=10, MaxIntensity="6強"))
    assert seen[-1]["kind"] == "eew", "a higher forecast still is"


def test_an_epicentre_revised_across_the_date_line_is_one_quake():
    svc, _ = service()
    for lon in (-179.8, 179.6):
        give(svc, sized(report("Foreign", -1, tsunami="None", mid=f"f{lon}"), 7.1, -20.0, lon))
    assert len(svc.recent) == 1


def test_a_time_that_is_no_text_does_not_poison_the_list():
    svc, seen = service()
    give(svc, dict(report("DetailScale", 30), earthquake={"time": 123, "maxScale": 30}), report("DetailScale", 40, mid="next"))
    assert seen[-1]["id"] == "next"


def test_a_server_that_accepts_and_drops_does_not_stand_the_fallback_down(clock):
    svc, _ = service()
    svc.connected_since = clock["t"]
    clock["t"] += 420
    svc.connected, svc.reconnects, svc._opened = True, 80, clock["t"] - 3
    assert svc.offline_for() == 420, "3 s without a frame prove nothing"
    svc.last_message = clock["t"]
    assert svc.offline_for() == 0
    svc.last_message = 0
    clock["t"] += 60
    assert svc.offline_for() == 0


def test_two_quakes_of_one_minute_do_not_lend_each_other_their_data():
    """P2P's key is the minute: 能登 6弱, then 十勝沖 in the same one."""
    svc, seen = service()
    noto = report("DetailScale", 55, areas=[("石川県能登", 55)], mid="n")
    noto["earthquake"]["hypocenter"].update(name="能登半島沖", latitude=37.5, longitude=137.2)
    give(svc, noto, flash("2026/12/08 23:15:00", 30, "十勝地方南部", "t1"))
    assert seen[-1]["maxScale"] == 30 and [r["name"] for r in seen[-1]["regions"]] == ["北海道"]
    assert svc.active()["maxScale"] == 55, "and the weaker one does not hide the stronger"
    assert sorted(e["maxScale"] for e in svc.recent) == [30, 55], "nor push it off the list"
    give(svc, dict(noto, id="n2"))
    assert [e["id"] for e in svc.recent if e["maxScale"] == 55] == ["n2"]


def test_the_waves_stay_on_through_reports_that_were_not_shown(clock):
    svc, seen = service()

    async def on_event(ev):                      # as main.on_earthquake
        if ev["kind"] == "eew":
            ev["wave"] = {"serial": ev["report"]}
        seen.append(dict(ev))

    svc.on_event = on_event
    clock["t"] = E._jst("2026/12/08 23:15:20")
    wolfx(svc, eew("20261208231510", lat=41.0, lon=142.3))
    clock["t"] += 80
    give(svc, flash("2026/12/08 23:15:00", 60, "青森県下北", "s"))
    wolfx(svc, eew("20261208231510", serial=2, lat=41.0, lon=142.3))
    assert seen[-1]["kind"] == "quake", "measured already: 第2報 is not shown"
    give(svc, report("Destination", mid="d"))
    assert seen[-1]["wave"] == {"serial": 1}


# --------------------------------------------------------------------------
# Reports that arrive in an awkward order, areas under awkward names
# --------------------------------------------------------------------------
def report(kind, scale=-1, t="2026/12/08 23:15:00", tsunami="Checking", areas=(), hypo=True, mid=None):
    return {"code": 551, "id": mid or f"{kind}{scale}{tsunami}", "time": "2026/12/08 23:20:00", "issue": {"type": kind},
            "earthquake": {"time": t, "maxScale": scale, "domesticTsunami": tsunami,
                           "hypocenter": {"name": "青森県東方沖", "latitude": 41.0, "longitude": 142.3,
                                          "depth": 50, "magnitude": 7.5} if hypo else {}},
            "points": [{"addr": n, "pref": E.area_pref(n), "isArea": True, "scale": s} for n, s in areas]}


def sized(msg, magnitude, lat=None, lon=None):
    msg["earthquake"]["hypocenter"].update({"magnitude": magnitude}, **({"latitude": lat, "longitude": lon} if lat else {}))
    return msg


def at(clock, t):
    clock["t"] = E._jst(t if len(t) > 8 else f"2026/12/08 {t}")


def give(svc, *messages):
    for m in messages:
        asyncio.run(svc._handle(json.dumps(m)))


def test_a_late_shindo_flash_does_not_thin_out_the_full_report():
    """2025-12-08 and 2022-03-16: a 震度速報 came in after the 各地の震度."""
    svc, seen = service()
    give(svc,
         report("DetailScale", 60, tsunami="Warning", areas=[("青森県三八上北", 60), ("青森県下北", 50), ("岩手県沿岸北部", 45)]),
         report("ScalePrompt", 55, hypo=False, areas=[("青森県三八上北", 55), ("北海道渡島地方東部", 40)]))
    last = seen[-1]
    assert last["maxIntensity"] == "6強" and last["hypocenter"]["magnitude"] == 7.5
    assert last["tsunami"] == "Warning"
    assert {a["name"]: a["scale"] for a in last["areas"]} == {
        "青森県三八上北": 60, "青森県下北": 50, "岩手県沿岸北部": 45, "北海道渡島地方東部": 40}
    assert last["regions"][0] == {"name": "青森県", "scale": 60, "label": "6強"}


def test_a_full_report_may_correct_an_intensity_down():
    svc, seen = service()
    give(svc, report("ScalePrompt", 50, areas=[("青森県下北", 50)]), report("DetailScale", 45, areas=[("青森県下北", 45)]))
    assert seen[-1]["maxIntensity"] == "5弱"


@pytest.mark.parametrize("name,pref,n", [
    ("根室地方南部", "北海道", 1), ("北海道道東", "北海道", 11), ("宮城", "宮城県", 3), ("宮城県", "宮城県", 3),
    ("東京", "東京都", 3), ("奄美群島", "鹿児島県", 3), ("沖縄本島", "沖縄県", 3), ("八重山", "沖縄県", 3),
    ("伊豆諸島", "東京都", 5), ("小笠原", "東京都", 1), ("知らない地方", "知らない地方", 1)])
def test_every_name_an_eew_may_use_finds_its_areas(name, pref, n):
    assert len(E.map_areas(name)) == n and E.area_pref(name) == pref


def test_an_unknown_station_takes_the_area_of_its_neighbour():
    assert E.station_area("宮崎市新設町", "宮崎県") == "宮崎県南部平野部"
    assert E.station_area("どこにもない観測点", "宮崎県") == ""
    assert E.station_area(None) == "" and E.station_area(["x"]) == ""


# --------------------------------------------------------------------------
# 津波予報 (552)
# --------------------------------------------------------------------------
def forecast(*areas, cancelled=False, t="2026/12/08 23:23:50"):
    return {"code": 552, "cancelled": cancelled, "issue": {"time": t}, "time": t,
            "areas": [{"name": n, "grade": g} for n, g in areas]}


def test_normalize_tsunami_names_the_strongest_grade():
    t = E.normalize_tsunami(forecast(("青森県太平洋沿岸", "Watch"), ("岩手県", "Warning"), ("宮城県", "Warning")))
    assert t["grade"] == "Warning" and t["title"] == "【津波警報】ただちに高台へ避難　岩手県、宮城県"
    assert E.normalize_tsunami(forecast(cancelled=True)) is None
    assert E.normalize_tsunami(forecast(("青森県", "Unknown"), (None, "Warning"))) is None
    assert "ほか3" in E.normalize_tsunami(forecast(*[(f"沿岸{i}", "Watch") for i in range(9)]))["title"]


def test_a_551_warning_shows_the_grade_in_force():
    """P2P's domesticTsunami "Warning" means some 津波予報 is out, grade unknown."""
    svc, seen = service()
    give(svc, forecast(("岩手県", "Watch")), report("Destination", 40, tsunami="Warning"))
    assert seen[-1]["tsunamiGrade"] == "Watch" and seen[-1]["tsunamiAlarm"] is False
    give(svc, forecast(("岩手県", "MajorWarning")), report("DetailScale", 40, tsunami="Warning"))
    assert seen[-1]["tsunamiGrade"] == "MajorWarning" and seen[-1]["tsunamiAlarm"] is True


def test_the_quake_on_screen_is_told_in_place():
    changes = []

    async def on_tsunami(t):
        changes.append(t and t["grade"])

    svc, seen = service(on_tsunami=on_tsunami)
    give(svc, report("ScalePrompt", 50, areas=[("青森県下北", 50)]), forecast(("岩手県", "Warning")))
    assert [e["tsunami"] for e in seen] == ["Checking", "Warning"] and seen[1]["tsunamiGrade"] == "Warning"
    assert seen[1]["bulletin"] == seen[0]["bulletin"] and seen[1]["holdFor"] <= seen[0]["holdFor"]
    give(svc, forecast(("岩手県", "Warning")))                     # said again: nothing to push
    give(svc, forecast(cancelled=True))
    assert changes == ["Warning", None]
    assert seen[-1]["tsunami"] == "Lifted" and "tsunamiGrade" not in seen[-1]
    assert svc.recent[0]["tsunami"] == "Lifted", "the list went on claiming a warning that was lifted"


def test_aftershocks_do_not_seize_the_screens_for_an_old_warning():
    """Every 551 repeats 「津波警報等を発表中」 for as long as one stands."""
    svc, seen = service()
    give(svc, forecast(("岩手県", "Warning")), report("DetailScale", 60, tsunami="Warning"),
         report("DetailScale", 20, tsunami="Warning", t="2026/12/08 23:40:00"),
         report("DetailScale", 20, tsunami="Warning", t="2026/12/08 23:50:00"))
    assert [e["tsunamiAlarm"] for e in seen] == [True, False, False]
    give(svc, forecast(("岩手県", "MajorWarning")))
    assert seen[-1]["tsunamiAlarm"] is True and seen[-1]["tsunamiGrade"] == "MajorWarning", "a raised grade is news"
    give(svc, report("DetailScale", 20, tsunami="Warning", t="2026/12/08 23:55:00"))
    assert seen[-1]["tsunamiAlarm"] is False
    give(svc, forecast(cancelled=True), report("DetailScale", 20, tsunami="Warning", t="2026/12/09 03:00:00"))
    assert seen[-1]["tsunamiAlarm"] is True, "a new warning after a lift is news"


@pytest.mark.parametrize("late", [117, 400])
def test_a_tsunami_warning_gets_a_full_hold_however_late_it_comes(clock, late):
    clock["t"] = E._jst("2026/12/08 23:20:00")
    svc, seen = service()
    give(svc, report("DetailScale", 20))
    clock["t"] += late
    give(svc, forecast(("岩手県", "Watch")))
    shown = len(seen)
    assert not seen[-1]["tsunamiAlarm"], "an advisory takes no screen"
    give(svc, forecast(("岩手県", "Warning")))
    assert len(seen) == shown + 1 and seen[-1]["tsunamiAlarm"] and seen[-1]["holdFor"] == 120
    assert svc.active()["tsunamiGrade"] == svc.recent[0]["tsunamiGrade"] == "Warning"


def test_a_warning_after_a_downgrade_is_news_again():
    svc, seen = service()
    give(svc, forecast(("岩手県", "MajorWarning")), report("DetailScale", 60, tsunami="Warning"),
         forecast(("岩手県", "Watch")))
    assert seen[-1]["tsunamiGrade"] == "Watch" and not seen[-1]["tsunamiAlarm"]
    give(svc, forecast(("青森県", "Warning")), report("DetailScale", 20, tsunami="Warning", t="2026/12/09 01:00:00"))
    assert any(e["tsunamiAlarm"] and e["tsunamiGrade"] == "Warning" for e in seen)


def test_a_tsunami_quake_takes_the_snapshot_from_a_stronger_one_without():
    """As on the screens (outranks() in quake.js), or a tablet that reconnects sees the wrong quake."""
    svc, seen = service()
    give(svc, report("DetailScale", 50, tsunami="None", t="2026/12/08 23:14:00", mid="inland"),
         report("DetailScale", 40, tsunami="Warning", mid="sea"))
    assert seen[-1]["tsunamiAlarm"] and svc.active()["id"] == "sea"
    give(svc, report("DetailScale", 50, tsunami="None", t="2026/12/08 23:14:00", mid="inland2"))
    assert svc.active()["id"] == "sea", "and keeps it"


def test_the_banner_follows_the_552_not_nervs_posts(monkeypatch):
    svc = main.eq_service
    nerv = {"title": "【津波警報】岩手県", "ts": time.time() - 60, "alert": True, "banner": True, "source": "NERV"}
    monkeypatch.setitem(main.latest, "alerts", [nerv])
    monkeypatch.setitem(main.latest, "japan", [])
    monkeypatch.setattr(svc, "tsunami", {"title": "【津波警報】ただちに高台へ避難　岩手県", "grade": "Warning", "ts": 1.0})
    monkeypatch.setattr(svc, "tsunami_known", True)
    monkeypatch.setattr(svc, "connected", True)
    first = main.japan_column()[0]
    assert first["banner"] and first["source"] == "気象庁" and not first["ts"], "it ends when lifted, not by age"
    monkeypatch.setattr(svc, "tsunami", None)                       # lifted; NERV's old post is still in its feed
    assert [a["banner"] for a in main.japan_column()] == [False]
    monkeypatch.setattr(svc, "connected", False)                    # P2P gone: NERV is what we have
    assert [a["banner"] for a in main.japan_column()] == [True]
    assert nerv["banner"], "the stored post itself must stay as it was"


def test_with_p2p_gone_the_last_552_is_only_the_last_we_heard(monkeypatch):
    svc, now = main.eq_service, time.time()
    post = lambda title, ago, banner: {"title": title, "source": "NERV", "alert": True, "banner": banner, "ts": now - ago}
    monkeypatch.setattr(svc, "tsunami", {"title": "【津波注意報】岩手県", "grade": "Watch", "ts": now - 3600})
    monkeypatch.setattr(svc, "connected", False)
    monkeypatch.setattr(svc, "tsunami_known", False)
    titles = lambda *posts: (monkeypatch.setitem(main.latest, "alerts", list(posts)), [a["title"][:7] for a in main.pinned_alerts()])[1]
    assert titles(post("【津波警報】岩手県", 60, True)) == ["【津波警報】岩", "【津波注意報】"], "NERV's is newer, and higher"
    assert titles(post("【津波警報】岩手県", 7200, True)) == ["【津波注意報】", "【津波警報】岩"]
    assert titles(post("【津波注意報 解除】", 60, False)) == ["【津波注意報 "], "lifted"
    svc.tsunami["ts"] = now - 3 * 86400
    assert titles() == [], "days old: the lift was missed"


def test_a_dropped_session_makes_the_tsunami_state_unknown(monkeypatch):
    """What is issued or lifted during the gap we do not hear of: NERV's banner counts again
    until a 552 or REST has answered."""
    def refused(*a, **kw):
        raise OSError("refused")

    monkeypatch.setattr(E.websockets, "connect", refused)
    svc, _ = service()
    svc.tsunami_known = True

    async def go():
        task = asyncio.create_task(svc.run())
        await asyncio.sleep(0.05)
        task.cancel()

    asyncio.run(go())
    assert svc.tsunami_known is False


# --------------------------------------------------------------------------
# Catching up over REST
# --------------------------------------------------------------------------
@pytest.fixture
def rest(monkeypatch):
    box = {"quakes": [], "tsunami": []}

    async def get_list(url, **params):
        data = box["tsunami" if "tsunami" in url else "quakes"]
        if isinstance(data, Exception):
            raise data
        return list(data)

    monkeypatch.setattr(E, "_get_list", get_list)
    return box


def test_a_report_missed_during_a_gap_reaches_the_screen(rest, clock):
    clock["t"] = E._jst("2026/12/08 23:20:40")                      # issued 40 s ago
    svc, seen = service()
    rest["quakes"] = [report("DetailScale", 50)]
    asyncio.run(svc.refresh())
    assert len(seen) == 1 and seen[0]["holdFor"] == 80 and svc.active()
    asyncio.run(svc.refresh())
    assert len(seen) == 1, "the same bulletin went out twice"
    clock["t"] += 3600
    svc, seen = service()
    asyncio.run(svc.refresh())
    assert seen == [] and len(svc.recent) == 1, "an hour-old quake is history, not news"


def test_history_completes_a_half_known_quake_and_keeps_a_complete_one(rest):
    svc, _ = service()
    give(svc, report("ScalePrompt", 50, hypo=False, areas=[("青森県下北", 50)]))
    assert not E._located(svc.recent[0])
    rest["quakes"] = [report("DetailScale", 50, tsunami="None", areas=[("青森県下北", 50)])]
    asyncio.run(svc.refresh())
    assert E._located(svc.recent[0]) and svc.recent[0]["tsunami"] == "None"
    held = svc.recent[0]
    rest["quakes"] = [report("DetailScale", 40)]
    asyncio.run(svc.refresh())
    assert svc.recent == [held]


def test_a_full_report_missed_in_a_gap_replaces_the_preliminary_one(rest, clock):
    clock["t"] = E._jst("2026/12/08 23:20:10")
    svc, seen = service()
    early = [flash("2026/12/08 23:15:00", 40, "青森県下北", "s"), report("Destination", mid="d")]
    give(svc, *early)
    clock["t"] += 600
    rest["quakes"] = [report("DetailScale", 45, tsunami="None", areas=[("青森県下北", 45), ("岩手県沿岸北部", 40)], mid="f")] + early[::-1]
    asyncio.run(svc.refresh())
    assert len(seen) == 2, "ten minutes old: not for the screens"
    held = svc.recent[0]
    assert (held["maxScale"], held["tsunami"], len(held["regions"])) == (45, "None", 2)


def test_a_fresh_bulletin_is_completed_from_an_older_one_of_the_same_answer(rest, clock):
    clock["t"] = E._jst("2026/12/08 23:20:40")
    svc, seen = service()
    old = dict(flash("2026/12/08 23:15:00", 55, "青森県下北", "s"), time="2026/12/08 23:18:00")   # past its hold
    rest["quakes"] = [report("Destination", mid="d"), old]
    asyncio.run(svc.refresh())
    assert [(e["maxScale"], e["holdFor"], bool(e["regions"])) for e in seen] == [(55, 80, True)]
    assert svc.active()["hypocenter"]["name"] == "青森県東方沖"


def test_what_the_fallback_has_shown_is_not_shown_again_when_p2p_returns(rest, clock):
    clock["t"] = E._jst("2026/12/08 23:21:20")
    svc, seen = service()
    by_jma(svc, clock, report("DetailScale", 50), "2026/12/08 23:19:30")
    rest["quakes"] = [report("DetailScale", 50)]
    asyncio.run(svc.refresh())
    assert [e["holdFor"] for e in seen] == [120, 120], "the second copy cut the hold short"
    clock["t"] += 3600
    svc, seen = service()
    by_jma(svc, clock, report("DetailScale", 50), "2026/12/08 23:19:30", age=1e6)
    asyncio.run(svc.refresh())
    assert seen == []


def by_jma(svc, clock, msg, issued, age=0):
    """The fallback's copy of a report, as main.quake_fallback_loop() hands it over."""
    asyncio.run(svc.publish(dict(E.normalize_quake(msg), id="jma", bulletin="1", issued=E._jst(issued)), source="jma", age=age))


@pytest.mark.parametrize("issued,scale", [("2026/12/08 23:20:20", 55), ("2026/12/08 23:18:00", 55), ("2026/12/08 23:20:20", 50)])
def test_after_the_fallback_the_fuller_report_goes_on_the_same_screen(rest, clock, issued, scale):
    """It may be nearly or wholly past its own hold; the one that is up runs to its end."""
    clock["t"] = E._jst("2026/12/08 23:21:20")
    svc, seen = service()
    by_jma(svc, clock, report("DetailScale", 50, areas=[("青森県下北", 50)]), "2026/12/08 23:17:00")
    clock["t"] += 40
    fuller = report("DetailScale", scale, tsunami="NonEffective", areas=[("青森県下北", scale), ("岩手県沿岸北部", 40)], mid="full")
    rest["quakes"] = [dict(fuller, time=issued)]
    asyncio.run(svc.refresh())
    assert seen[-1]["maxScale"] == scale and seen[-1]["holdFor"] == 80
    for ev in (svc.active(), svc.recent[0]):
        assert (ev["id"], ev["tsunami"], len(ev["regions"])) == ("full", "NonEffective", 2)


def test_a_restart_does_not_announce_a_standing_warning_again(rest, clock):
    clock["t"] = E._jst("2026/12/09 02:00:00")
    svc, seen = service()
    rest["tsunami"], rest["quakes"] = [forecast(("岩手県", "MajorWarning"))], [report("DetailScale", 60, tsunami="Warning")]
    asyncio.run(svc.refresh())
    assert seen == [] and svc.recent[0]["tsunamiGrade"] == "MajorWarning"


def test_a_late_report_never_cuts_a_hold_short(rest, clock):
    """…neither the EEW's, by a delayed copy of its next report, nor when it is the measured
    intensities that come late: the EEW is still up, so they take its place."""
    svc, seen = service()
    clock["t"] = E._jst("2026/12/08 23:15:10")
    wolfx(svc, eew("20261208231510", lat=41.0, lon=142.3))
    clock["t"] += 100
    second = dict(eew("20261208231510", serial=2, lat=41.0, lon=142.3), AnnouncedTime="2026/12/08 23:15:05")
    wolfx(svc, second)
    assert (seen[-1]["report"], seen[-1]["holdFor"]) == (2, 20)
    clock["t"] += 10
    rest["quakes"] = [dict(report("DetailScale", 50, areas=[("青森県下北", 50)]), time="2026/12/08 23:14:50")]
    asyncio.run(svc.refresh())
    assert (seen[-1]["kind"], seen[-1]["holdFor"]) == ("quake", 10) and svc.active()["kind"] == "quake"


@pytest.mark.parametrize("failing", ["both", "tsunami"])
def test_nor_when_the_first_attempt_fails(rest, clock, failing):
    """The network is often not up yet when the backend starts."""
    clock["t"] = E._jst("2026/12/09 02:00:00")
    svc, seen = service()
    standing, quakes = [forecast(("岩手県", "MajorWarning"))], [report("DetailScale", 60, tsunami="Warning")]
    rest["tsunami"], rest["quakes"] = OSError("down"), OSError("down") if failing == "both" else quakes
    with pytest.raises(OSError):
        asyncio.run(svc.refresh())
    clock["t"] += 60
    rest["tsunami"], rest["quakes"] = standing, quakes
    asyncio.run(svc.refresh())
    assert seen == [] and svc.recent[0]["tsunamiGrade"] == "MajorWarning"


@pytest.mark.parametrize("says", ["Checking", "Warning"])
@pytest.mark.parametrize("back", ["2026/12/08 23:21:50", "2026/12/08 23:35:00"])
def test_a_warning_issued_during_a_gap_does_reach_the_screens(rest, clock, says, back):
    """…for a full hold, whether or not the report missed with it spoke of it already."""
    clock["t"] = E._jst("2026/12/08 23:18:10")
    svc, seen = service()
    asyncio.run(svc.refresh())                                      # up and running, nothing on
    clock["t"] = E._jst(back)
    rest["tsunami"], rest["quakes"] = [forecast(("岩手県", "Warning"), t="2026/12/08 23:19:00")], [report("DetailScale", 20, tsunami=says)]
    asyncio.run(svc.refresh())
    assert seen[-1]["tsunamiAlarm"] and seen[-1]["holdFor"] == 120 and svc.active()["tsunami"] == "Warning"
    n = len(seen)
    clock["t"] += 300
    asyncio.run(svc.refresh())
    assert len(seen) == n, "once"


def test_a_552_that_arrives_while_rest_is_asked_finds_the_quake_rest_brings(rest, clock, monkeypatch):
    at(clock, "23:18:10")
    svc, seen = service()
    asyncio.run(svc.refresh())
    at(clock, "23:35:00")
    rest["quakes"] = [report("DetailScale", 20)]                    # missed in the gap
    answer = E._get_list

    async def slow(url, **params):
        if "tsunami" in url:
            await svc.set_tsunami(E.normalize_tsunami(forecast(("岩手県", "Warning"), t="2026/12/08 23:34:59")))
        return await answer(url, **params)

    monkeypatch.setattr(E, "_get_list", slow)
    asyncio.run(svc.refresh())
    assert seen[-1]["tsunamiAlarm"] and seen[-1]["holdFor"] == 120


@pytest.mark.parametrize("was,comes,alarm", [("Watch", "Warning", True), ("MajorWarning", "Watch", False)])
def test_rest_lagging_behind_the_socket_does_not_turn_the_forecast_back(rest, clock, was, comes, alarm):
    at(clock, "23:25:00")
    svc, seen = service()
    give(svc, report("DetailScale", 40, mid="q"), forecast(("岩手県", was), t="2026/12/08 23:24:00"))
    rest["tsunami"], rest["quakes"] = [forecast(("岩手県", was), t="2026/12/08 23:24:00")], []
    at(clock, "23:40:00")
    give(svc, forecast(("岩手県", comes), t="2026/12/08 23:40:00"))
    n = len(seen)
    clock["t"] += 1
    asyncio.run(svc.refresh())
    assert svc.tsunami["grade"] == comes and len(seen) == n and bool(svc.active()) is alarm


@pytest.mark.parametrize("restarted", [True, False])
def test_an_advisory_found_over_rest_takes_no_screen(rest, clock, restarted):
    """The 551 only says "Warning" for it: the grade has to be known before that is judged."""
    clock["t"] = E._jst("2026/12/08 23:18:10")
    svc, seen = service()
    if not restarted:
        asyncio.run(svc.refresh())
    clock["t"] = E._jst("2026/12/08 23:21:00")
    rest["tsunami"], rest["quakes"] = [forecast(("岩手県", "Watch"), t="2026/12/08 23:19:00")], [report("DetailScale", 20, tsunami="Warning")]
    asyncio.run(svc.refresh())
    assert seen and not any(e["tsunamiAlarm"] for e in seen) and seen[-1]["tsunamiGrade"] == "Watch"


# --------------------------------------------------------------------------
# Which quake a 津波予報 is about
# --------------------------------------------------------------------------
def test_a_552_ahead_of_its_quake_is_not_put_on_an_older_one(clock):
    """2024-01-01, Noto: 16:06 5強, 16:10 M7.6, 津波警報 at 16:12 — before the first 551 on it."""
    svc, seen = service()
    clock["t"] = E._jst("2026/12/08 16:09:00")
    give(svc, report("DetailScale", 55, t="2026/12/08 16:06:00", tsunami="NonEffective", mid="before"))
    clock["t"] = E._jst("2026/12/08 16:12:10")
    give(svc, forecast(("石川県能登", "MajorWarning"), t="2026/12/08 16:12:00"))
    assert len(seen) == 1 and svc.recent[0]["tsunami"] == "NonEffective"
    clock["t"] += 20
    give(svc, report("ScalePrompt", 70, t="2026/12/08 16:10:00", mid="main"))
    assert svc.active()["id"] == "main" and svc.active()["tsunamiGrade"] == "MajorWarning"
    assert seen[-1]["tsunamiAlarm"] and seen[-1]["tsunami"] == "Warning", "調査中, but the answer is here already"
    clock["t"] += 60
    give(svc, report("DetailScale", 70, t="2026/12/08 16:10:00", tsunami="Warning", mid="main2"))
    assert seen[-1]["tsunamiAlarm"] and seen[-1]["holdFor"] == 120


@pytest.mark.parametrize("small", [1, 6])
def test_a_raised_grade_goes_to_the_quake_that_brought_the_tsunami(clock, small):
    """…not to the aftershock on top of the list, even when enough of them pushed it off."""
    svc, seen = service()
    clock["t"] = E._jst("2026/12/08 23:20:00")
    give(svc, report("DetailScale", 60, mid="main"), forecast(("岩手県", "Warning"), t="2026/12/08 23:19:00"))
    for i in range(small):
        clock["t"] += 180
        give(svc, sized(report("DetailScale", 10, t=f"2026/12/08 23:{21 + i}:00", tsunami="Warning", mid=f"small{i}"), 4.1))
    assert (svc.recent[-1]["id"] == "main") is (small < 5)
    clock["t"] += 180
    give(svc, forecast(("岩手県", "MajorWarning"), t=time.strftime("%Y/%m/%d %H:%M:%S", time.gmtime(clock["t"] + 9 * 3600))))
    assert (seen[-1]["id"], seen[-1]["tsunamiAlarm"], seen[-1]["tsunamiGrade"], seen[-1]["holdFor"]) == ("main", True, "MajorWarning", 120)
    assert svc.active()["id"] == "main"
    give(svc, report("DetailScale", 65, tsunami="Warning", mid="main2"))
    assert svc.active()["id"] == "main2", "its next report was kept off its own screen"


@pytest.mark.parametrize("ends", ["runs out", "is cancelled"])
def test_a_tsunami_warning_waits_for_another_quakes_eew_and_then_comes(clock, monkeypatch, ends):
    monkeypatch.setattr(E.EarthquakeService, "ASK_AGAIN", 0.005)
    svc, seen = service()
    alarms = lambda: [e for e in seen if e.get("tsunamiAlarm")]

    async def go():
        clock["t"] = E._jst("2026/12/08 23:16:30")
        await svc._handle(json.dumps(report("DetailScale", 40, mid="sea")))
        clock["t"] = E._jst("2026/12/08 23:17:50")
        shock = eew("20261208231745", intensity="5強", lat=33.0, lon=132.0)
        await svc.handle_wolfx(json.dumps(shock), 1e9)
        assert svc.active()["kind"] == "eew"
        clock["t"] = E._jst("2026/12/08 23:18:00")
        await svc._handle(json.dumps(forecast(("青森県太平洋沿岸", "Warning"), t="2026/12/08 23:18:00")))
        await asyncio.sleep(0.05)
        assert svc.active()["kind"] == "eew" and not alarms(), "what is about to shake goes first"
        if ends == "runs out":
            clock["t"] += 125
        else:
            await svc.handle_wolfx(json.dumps(dict(shock, Serial=2, isCancel=True)), 1e9)
        await asyncio.sleep(0.05)
        assert [(e["id"], e["holdFor"]) for e in alarms()] == [("sea", 120)]
        assert svc.active()["id"] == "sea"
        clock["t"] += 130
        await asyncio.sleep(0.05)
        assert len(alarms()) == 1

    asyncio.run(go())


def test_the_waiting_warning_does_not_go_to_the_quake_it_waited_for(clock, monkeypatch):
    """B's EEW comes seconds before the 552 for A, and B's 震度速報 ends the wait: JMA cannot
    have judged B yet."""
    monkeypatch.setattr(E.EarthquakeService, "ASK_AGAIN", 0.005)
    svc, seen = service()

    async def go():
        at(clock, "23:16:30")
        await svc._handle(json.dumps(sized(report("DetailScale", 40, mid="A"), 7.0)))
        at(clock, "23:19:10")
        await svc.handle_wolfx(json.dumps(eew("20261208231908", intensity="5強", lat=33.0, lon=132.0)), 1e9)
        at(clock, "23:19:20")
        await svc._handle(json.dumps(forecast(("青森県太平洋沿岸", "Warning"), t="2026/12/08 23:19:20")))
        at(clock, "23:20:40")
        await svc._handle(json.dumps(flash("2026/12/08 23:19:00", 50, "愛媛県南予", "B")))
        assert svc.active()["id"] == "B"
        await asyncio.sleep(0.05)
        assert [(e["id"], e["holdFor"]) for e in seen if e.get("tsunamiAlarm")] == [("A", 120)]
        assert svc.active()["id"] == "A" and next(e for e in svc.recent if e["id"] == "B")["tsunami"] == "Checking"

    asyncio.run(go())


def test_a_warning_another_eew_cuts_short_comes_again(clock, monkeypatch):
    monkeypatch.setattr(E.EarthquakeService, "ASK_AGAIN", 0.005)
    svc, seen = service()

    async def go():
        at(clock, "23:16:30")
        await svc._handle(json.dumps(report("DetailScale", 30, mid="A")))
        at(clock, "23:25:00")
        await svc._handle(json.dumps(forecast(("青森県太平洋沿岸", "Warning"), t="2026/12/08 23:25:00")))
        assert svc.active()["tsunamiAlarm"]
        at(clock, "23:25:10")
        await svc.handle_wolfx(json.dumps(eew("20261208232508", intensity="5強", lat=33.0, lon=132.0)), 1e9)
        await asyncio.sleep(0.03)
        assert svc.active()["kind"] == "eew"
        at(clock, "23:27:20")
        small = sized(report("DetailScale", 10, t="2026/12/08 23:22:00", tsunami="Warning", mid="small"), 3.9, 39.0, 140.0)
        await svc._handle(json.dumps(small))
        assert seen[-1]["id"] == "small" and not seen[-1]["tsunamiAlarm"], "the next report in line is not its owner"
        await asyncio.sleep(0.05)
        assert svc.active()["id"] == "A" and svc.active()["tsunamiAlarm"] and seen[-1]["holdFor"] == 120
        at(clock, "23:29:30")
        await asyncio.sleep(0.05)
        assert svc.active() is None

    asyncio.run(go())


def test_a_distant_quake_gets_its_warning_the_next_day(clock):
    """Chile 2010: 15:34, 津波警報 at 09:33 the next morning; five felt quakes in between."""
    svc, seen = service()
    at(clock, "16:00:00")
    give(svc, sized(report("Foreign", -1, t="2026/12/08 15:34:00", mid="chile"), 8.8, -36.1, -72.9))
    for h in range(17, 23):
        at(clock, f"{h}:05:00")
        give(svc, sized(report("DetailScale", 10, t=f"2026/12/08 {h}:00:00", tsunami="None", mid=f"small{h}"), 3.2))
    assert len(svc.recent) == 5 and all(e["id"] != "chile" for e in svc.recent)
    at(clock, "2026/12/09 09:33:10")
    give(svc, forecast(("岩手県", "Warning"), t="2026/12/09 09:33:00"))
    assert (seen[-1]["id"], seen[-1]["tsunamiAlarm"], seen[-1]["holdFor"]) == ("chile", True, 120)
    at(clock, "2026/12/09 09:55:00")
    give(svc, sized(report("DetailScale", 10, t="2026/12/09 09:50:00", tsunami="Warning", mid="tiny"), 3.2))
    assert seen[-1]["id"] == "tiny" and not seen[-1]["tsunamiAlarm"]


@pytest.mark.parametrize("scale,says,magnitude", [(60, "Warning", 8.0), (40, "Checking", 8.0), (45, "Checking", -1)])
def test_under_an_advisory_the_warning_goes_to_the_bigger_quake_that_follows(clock, scale, says, magnitude):
    svc, seen = service()
    at(clock, "19:12:00")
    give(svc, sized(report("DetailScale", 45, t="2026/12/08 19:07:00", mid="A"), 7.1), forecast(("岩手県", "Watch"), t="2026/12/08 19:14:00"))
    at(clock, "19:59:00")
    give(svc, sized(report("DetailScale", scale, t="2026/12/08 19:57:00", tsunami=says, mid="B"), magnitude))
    at(clock, "20:01:00")
    give(svc, forecast(("岩手県", "Warning"), t="2026/12/08 20:01:00"))
    assert (seen[-1]["id"], seen[-1]["tsunamiAlarm"], seen[-1]["holdFor"]) == ("B", True, 120) and svc.active()["id"] == "B"


def test_a_revised_magnitude_hours_later_is_not_a_new_warning(clock):
    """Kamchatka 2025: 津波警報 at 09:40, M8.0 → 8.6 → 8.7 in the hours after."""
    svc, seen = service()
    at(clock, "08:30:00")
    give(svc, sized(report("DetailScale", 20, t="2026/12/08 08:25:00", mid="k1"), 8.0), forecast(("北海道", "Watch"), t="2026/12/08 08:37:00"))
    at(clock, "09:40:00")
    give(svc, forecast(("北海道", "Warning"), t="2026/12/08 09:40:00"))
    assert seen[-1]["tsunamiAlarm"]
    at(clock, "09:41:00")
    give(svc, sized(report("DetailScale", 20, t="2026/12/08 08:25:00", tsunami="Warning", mid="k2"), 8.1))
    assert seen[-1]["tsunamiAlarm"], "while its takeover lasts, its next report is part of it"
    at(clock, "12:00:00")
    give(svc, sized(report("DetailScale", 20, t="2026/12/08 08:25:00", tsunami="Warning", mid="k3"), 8.7))
    assert seen[-1]["id"] == "k3" and seen[-1]["tsunamiGrade"] == "Warning" and not seen[-1]["tsunamiAlarm"]


def test_a_restart_just_after_the_forecast_was_repeated_announces_nothing(rest, clock):
    """JMA repeats it as long as it is in force; only the first message of that grade is news."""
    at(clock, "16:09:00")
    standing = lambda t, grade="MajorWarning": forecast(("岩手県", grade), t=f"2026/12/08 {t}")
    main_shock = [dict(report("DetailScale", 60, t="2026/12/08 14:46:00", tsunami="Warning"), time="2026/12/08 14:55:00")]
    svc, seen = service()
    rest["tsunami"], rest["quakes"] = [standing("16:08:00"), standing("15:30:00"), standing("14:49:00")], main_shock
    asyncio.run(svc.refresh())
    assert seen == [] and svc.recent[0]["tsunamiGrade"] == "MajorWarning"
    svc, seen = service()
    rest["tsunami"] = [standing("16:08:00"), standing("15:30:00", "Warning"), standing("14:49:00", "Warning")]
    asyncio.run(svc.refresh())
    assert seen[-1]["tsunamiAlarm"], "raised a minute ago: that is news"


def test_a_warning_for_the_quake_whose_eew_is_up_is_not_put_on_a_smaller_one(clock, monkeypatch):
    """A 予報 does not stop a tsunami alarm, but this one is likely what the 552 is about."""
    monkeypatch.setattr(E.EarthquakeService, "ASK_AGAIN", 0.005)
    svc, seen = service()

    async def go():
        clock["t"] = E._jst("2026/12/08 23:16:30")
        await svc._handle(json.dumps(report("ScalePrompt", 30, t="2026/12/08 23:14:00", mid="before")))
        clock["t"] = E._jst("2026/12/08 23:17:00")
        await svc.handle_wolfx(json.dumps(eew("20261208231610", intensity="4", lat=41.0, lon=144.0, warn=False)), 1e9)
        clock["t"] = E._jst("2026/12/08 23:17:50")
        await svc._handle(json.dumps(forecast(("青森県太平洋沿岸", "Warning"), t="2026/12/08 23:17:50")))
        await asyncio.sleep(0.03)
        assert svc.active()["kind"] == "eew"
        await svc._handle(json.dumps(report("ScalePrompt", 40, t="2026/12/08 23:16:00", mid="main")))
        await asyncio.sleep(0.05)
        assert svc.active()["id"] == "main" and seen[-1]["holdFor"] == 120
        assert [e["id"] for e in seen if e.get("tsunamiAlarm")] == ["main"]

    asyncio.run(go())


def test_refresh_reports_a_failure_but_uses_the_half_that_answered(rest, clock):
    clock["t"] = E._jst("2026/12/08 23:30:00")
    svc, _ = service()
    rest["tsunami"], rest["quakes"] = [forecast(("岩手県", "Warning"))], OSError("down")
    with pytest.raises(OSError):
        asyncio.run(svc.refresh())
    assert svc.tsunami["grade"] == "Warning"
    rest["tsunami"], rest["quakes"] = OSError("down"), [report("DetailScale", 50)]
    with pytest.raises(OSError):
        asyncio.run(svc.refresh())
    assert len(svc.recent) == 1 and svc.tsunami, "an unreachable API must not read as a lift"
    clock["t"] += 3 * 86400
    rest["tsunami"] = [forecast(("岩手県", "Warning"))]
    asyncio.run(svc.refresh())
    assert svc.tsunami is None, "days old: some lift was missed upstream"


# --------------------------------------------------------------------------
# The JMA fallback
# --------------------------------------------------------------------------
def test_the_fallback_lets_a_follow_up_with_news_through():
    svc, _ = service()
    ev = lambda *a, **kw: E.normalize_quake(report(*a, **kw))
    asyncio.run(svc.publish(ev("DetailScale", 40, tsunami="Checking")))
    assert svc.knows(ev("DetailScale", 40, tsunami="None"))
    assert svc.knows(ev("DetailScale", 30))
    assert not svc.knows(ev("DetailScale", 55)), "a higher intensity"
    assert not svc.knows(ev("DetailScale", 40, tsunami="Warning")), "a tsunami warning"
    svc.recent[0]["hypocenter"]["fromEew"] = True
    assert not svc.knows(ev("DetailScale", 40)), "the measured epicentre"


@pytest.mark.parametrize("ago,shown", [(400, True), (7200, False)])
def test_the_fallback_does_not_show_hours_old_quakes_as_news(monkeypatch, ago, shown):
    """Two hours without a line, then the JMA feed answers before P2P does."""
    seen, naps = [], []

    async def on_event(ev):
        seen.append(ev)

    svc = E.EarthquakeService("ws://test", 120, on_event)
    svc.connected_since = time.time() - 9000
    monkeypatch.setattr(main, "eq_service", svc)

    async def fetch(url, known, limit, cond):
        return [dict(E.normalize_quake(report("DetailScale", 50)), issued=time.time() - ago)] if limit else []

    async def nap(s):
        naps.append(s)
        if len(naps) > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(main, "fetch_jma_reports", fetch)
    monkeypatch.setattr(main.asyncio, "sleep", nap)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.quake_fallback_loop())
    assert len(svc.recent) == 1 and "issued" not in svc.recent[0]
    assert [e["holdFor"] for e in seen] == ([120] if shown else [])


def test_what_jma_publishes_while_p2p_has_just_gone_is_not_lost(monkeypatch):
    """The standby poll used to mark it seen, and the fallback then took it for old."""
    svc, polls, naps = main.eq_service, [], []
    monkeypatch.setattr(svc, "connected", True)
    monkeypatch.setattr(svc, "recent", [])
    away = {"for": 0}
    monkeypatch.setattr(svc, "offline_for", lambda: away["for"])

    async def fetch(url, seen, limit, cond):
        polls.append((away["for"], limit))
        seen.add("u")
        return []

    async def nap(s):
        naps.append(s)
        away["for"] = [0, 100, 160, 320][min(len(naps) - 1, 3)]
        if len(naps) > 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(main, "fetch_jma_reports", fetch)
    monkeypatch.setattr(main.asyncio, "sleep", nap)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.quake_fallback_loop())
    assert polls == [(0, 0), (0, 0), (320, 20)], "no standby poll while P2P is down and the fallback has not armed"
    assert naps[2] == config.EARTHQUAKE_FALLBACK_POLL, "arming must not wait for a whole standby interval"
