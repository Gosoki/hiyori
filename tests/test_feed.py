"""The caching layer and upstream health bookkeeping.

The contract every panel depends on: Feed.get never raises and never returns
nothing. A dead upstream must degrade to the last good value, must not be hammered,
and must be *visible* in /api/health — because nothing on screen changes when it
happens.
"""
import asyncio
import logging
import time

import pytest

import config
import main
from main import Feed, FeedHealth


@pytest.fixture(autouse=True)
def _isolate_health():
    saved = dict(main.HEALTH)
    main.HEALTH.clear()
    yield
    main.HEALTH.clear()
    main.HEALTH.update(saved)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------
# Cache semantics
# --------------------------------------------------------------------------
def test_returns_fetched_data_and_caches_it():
    calls = []

    async def fetch(key):
        calls.append(key)
        return ["v"]

    f = Feed("t", ttl=60, fetch=fetch, cold_value=[])
    assert run(f.get("k")) == ["v"]
    assert run(f.get("k")) == ["v"]
    assert calls == ["k"], "the second call should have hit the cache"


def test_failure_returns_last_good_not_empty():
    state = {"fail": False}

    async def fetch(key):
        if state["fail"]:
            raise RuntimeError("upstream on fire")
        return ["good"]

    f = Feed("t", ttl=0, fetch=fetch, cold_value=[])
    assert run(f.get("k")) == ["good"]
    state["fail"] = True
    assert run(f.get("k")) == ["good"], "a blip blanked the column"


def test_cold_start_failure_returns_the_configured_empty_value():
    async def fetch(key):
        raise RuntimeError("nope")

    assert run(Feed("t", ttl=60, fetch=fetch, cold_value={}).get("k")) == {}
    assert run(Feed("t2", ttl=60, fetch=fetch, cold_value=[]).get("k")) == []


def test_cooldown_stops_a_sick_upstream_being_hammered():
    """Tablets keep polling during an outage; without the cooldown every poll would
    become an upstream request."""
    calls = []

    async def fetch(key):
        calls.append(1)
        raise RuntimeError("down")

    f = Feed("t", ttl=0, fetch=fetch, cold_value=[])
    for _ in range(10):
        run(f.get("k"))
    assert len(calls) == 1, f"{len(calls)} upstream calls during the cooldown"


def test_cooldown_expires():
    calls = []

    async def fetch(key):
        calls.append(1)
        raise RuntimeError("down")

    f = Feed("t", ttl=0, fetch=fetch, cold_value=[])
    run(f.get("k"))
    f.fail_ts["k"] = 0                      # pretend the cooldown elapsed
    run(f.get("k"))
    assert len(calls) == 2


def test_concurrent_misses_collapse_into_one_fetch():
    calls = []

    async def slow(key):
        calls.append(1)
        await asyncio.sleep(0.05)
        return [key]

    f = Feed("t", ttl=60, fetch=slow, cold_value=[])

    async def race():
        return await asyncio.gather(*[f.get("k") for _ in range(30)])

    results = run(race())
    assert len(calls) == 1, f"{len(calls)} upstream fetches for one cache miss"
    assert all(r == ["k"] for r in results)


def test_keys_are_independent():
    async def fetch(key):
        return [key]

    f = Feed("t", ttl=60, fetch=fetch, cold_value=[])
    assert run(f.get("a")) == ["a"]
    assert run(f.get("b")) == ["b"]


def test_extra_args_are_forwarded_to_the_fetcher():
    async def fetch(cfg):
        return cfg["city_name"]

    f = Feed("t", ttl=60, fetch=fetch, cold_value=None)
    assert run(f.get("tokyo", {"city_name": "東京"})) == "東京"


def test_empty_is_failure_only_when_configured():
    async def fetch(key):
        return []

    strict = Feed("strict", ttl=0, fetch=fetch, cold_value=[], empty_is_failure=True)
    run(strict.get("k"))
    assert not strict.health.report()["ok"]

    lenient = Feed("lenient", ttl=0, fetch=fetch, cold_value=[])
    run(lenient.get("k"))
    assert lenient.health.report()["ok"], "an empty list is a legitimate answer here"


def test_empty_is_failure_keeps_the_previous_headlines():
    state = {"empty": False}

    async def fetch(key):
        return [] if state["empty"] else ["headline"]

    f = Feed("t", ttl=0, fetch=fetch, cold_value=[], empty_is_failure=True)
    assert run(f.get("k")) == ["headline"]
    state["empty"] = True
    assert run(f.get("k")) == ["headline"], "an empty response blanked the column"


def test_a_refresh_in_flight_does_not_hold_up_readers():
    """An upstream taking 14 s to answer must not make every tablet wait 14 s for a panel
    whose last good data is right there."""
    async def go():
        calls, gate = [], asyncio.Event()

        async def fetch(key):
            calls.append(key)
            if len(calls) > 1:
                await gate.wait()
            return [len(calls)]

        f = Feed("t", ttl=60, fetch=fetch, cold_value=[])
        assert await f.get("k") == [1]
        f.cache["k"]["ts"] -= 100
        refresh = asyncio.ensure_future(f.get("k"))
        await asyncio.sleep(0)
        assert await asyncio.wait_for(f.get("k"), 1) == [1]
        assert len(calls) == 2, "the reader started a fetch of its own"
        f.cache["k"]["ts"] -= 100                   # past 3 × ttl: the radar list of this morning, say
        late = asyncio.ensure_future(f.get("k"))
        await asyncio.sleep(0.01)
        assert not late.done(), "hours-old data handed out while the new was on its way"
        gate.set()
        assert await refresh == await late == [2]
        assert len(calls) == 2
    run(go())


def test_age_is_that_of_the_data_not_of_the_last_attempt():
    state = {"fail": False}

    async def fetch(key):
        if state["fail"]:
            raise RuntimeError("down")
        return []

    f = Feed("t", ttl=-1, fetch=fetch, cold_value=None)
    assert f.age("k") is None
    run(f.get("k"))
    f.cache["k"]["ts"] -= 500
    state["fail"] = True
    run(f.get("k"))
    assert 500 <= f.age("k") < 510


# --------------------------------------------------------------------------
# Keys in use
# --------------------------------------------------------------------------
def test_every_key_a_tablet_uses_is_kept_warm():
    """Only the default city used to be: the first tablet to wake up in the morning on any
    other one was the one that waited out the fetch."""
    calls = []

    async def fetch(cfg):
        calls.append(cfg)
        if cfg == "broken":
            raise RuntimeError("down")
        return [cfg]

    def warmed():
        calls.clear()
        run(f.keep_warm("default", "default"))
        return list(calls)

    f = Feed("t", ttl=-1, fetch=fetch, cold_value=[])
    run(f.get("once", "once"))                       # not a tablet's request
    assert warmed() == ["default"]
    for key in ("broken", "sapporo", "default"):
        run(f.ask(key, key))
    f.fail_ts.clear()
    assert warmed() == ["default", "broken", "sapporo"], "each once, one failure not stopping the rest"
    f.asked["sapporo"] = (time.time() - main.WARM_FOR - 1, ("sapporo",))
    f.fail_ts.clear()
    assert warmed() == ["default", "broken"], "still polling for a tablet that is gone"
    assert "sapporo" not in f.asked
    assert "sapporo" not in f.cache, "days later one failed fetch would serve this as today's"
    f.asked["default"] = (time.time() - main.WARM_FOR - 1, ("default",))
    warmed()
    assert "default" in f.cache


def test_todays_forecast_is_not_fresh_after_midnight(monkeypatch):
    clock = {"t": main.datetime.datetime(2026, 12, 31, 23, 58, tzinfo=main.JST).timestamp()}
    monkeypatch.setattr(main.time, "time", lambda: clock["t"])
    for daily, fetches in ((True, 2), (False, 1)):
        clock["t"], calls = main.datetime.datetime(2026, 12, 31, 23, 58, tzinfo=main.JST).timestamp(), []

        async def fetch(key):
            calls.append(key)
            return [len(calls)]
        f = Feed("t", ttl=600, fetch=fetch, cold_value=[], daily=daily)
        run(f.get("k"))
        clock["t"] += 60
        run(f.get("k"))
        assert len(calls) == 1
        clock["t"] += 90                            # 00:00:30
        run(f.get("k"))
        assert len(calls) == fetches
    assert main.weather_feed.daily


def test_a_tablets_every_poll_gets_a_new_nowcast():
    """The tablets ask every 5 minutes and nothing else does: a TTL of exactly that long
    answered every second poll from the cache."""
    assert main.rain_feed.ttl < config.RAIN_SOON_REFRESH


# --------------------------------------------------------------------------
# Slow loops
# --------------------------------------------------------------------------
@pytest.mark.parametrize("loop,fetcher,key,refresh", [
    (main.fx_loop, "fetch_fx", "fx", config.FX_REFRESH),
    (main.holiday_loop, "fetch_holidays", "holiday", config.HOLIDAY_REFRESH),
    (main.anime_loop, "fetch_anime", "anime", None),             # sleeps to the next 6-h boundary
])
def test_a_failed_daily_feed_is_retried_soon(monkeypatch, loop, fetcher, key, refresh):
    """The server can boot before the router has its uplink; waiting for the next refresh
    then left the panel empty for half a day."""
    class Stop(Exception):
        pass

    good, sleeps = {"rate": 1}, []
    answers = [OSError("no route"), good, OSError("down"), None]

    async def fetch(*a):
        answer = answers[len(sleeps)]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == len(answers):
            raise Stop
    for k in (key, "anime_day"):
        monkeypatch.setitem(main.latest, k, None)
    monkeypatch.setattr(main, fetcher, fetch)
    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    with pytest.raises(Stop):
        run(loop())
    cold, ok, failed, empty = sleeps
    assert cold == 60
    assert ok == refresh if refresh else 60 <= ok <= config.ANIME_REFRESH
    assert failed == empty == main.RETRY_SOON
    assert main.latest[key] is good, "a failure dropped the last good data"


# --------------------------------------------------------------------------
# Health bookkeeping
# --------------------------------------------------------------------------
def test_health_starts_not_ok_until_something_succeeds():
    assert FeedHealth("x").report()["ok"] is False


def test_health_tracks_consecutive_failures_and_recovery():
    h = FeedHealth("x")
    h.succeeded()
    assert h.report()["ok"]
    h.failed(RuntimeError("boom"))
    h.failed(RuntimeError("boom"))
    r = h.report()
    assert r["ok"] is False and r["consecutiveFails"] == 2
    assert "RuntimeError" in r["lastError"]
    h.succeeded()
    assert h.report()["consecutiveFails"] == 0


def test_only_the_failure_TRANSITION_is_logged(caplog):
    """A day-long outage must not write thousands of identical journal lines."""
    h = FeedHealth("noisy")
    with caplog.at_level(logging.WARNING, logger="hiyori"):
        for _ in range(20):
            h.failed(RuntimeError("same"))
    assert sum("noisy: upstream failed" in r.message for r in caplog.records) == 1


def test_recovery_is_logged(caplog):
    h = FeedHealth("x")
    h.failed(RuntimeError("boom"))
    with caplog.at_level(logging.WARNING, logger="hiyori"):
        h.succeeded()
    assert any("recovered after" in r.message for r in caplog.records)


def test_empty_response_is_reported_as_such():
    h = FeedHealth("x")
    h.failed(None)
    assert h.report()["lastError"] == "empty response"


def test_health_registry_returns_the_same_object():
    assert main.health("dup") is main.health("dup")
