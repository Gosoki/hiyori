"""HTTP + WebSocket surface, driven in-process through the ASGI app.

No live server and no lifespan, so the background refresh loops never start and
nothing here touches the network: state is seeded directly.
"""
import asyncio
import logging
import time

import httpx
import pytest

import config
import main


@pytest.fixture
def client():
    """A factory, not a live client: each request gets its own AsyncClient so a
    test can make several without the first `async with` closing the transport."""
    def make():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url="http://test")
    return make


def get(client, url, **kw):
    async def go():
        async with client() as c:
            return await c.get(url, **kw)
    return asyncio.run(go())


def answering(monkeypatch, feed, fetch):
    """`feed` with a clean slate, fetching from `fetch`."""
    for attr in ("cache", "locks", "fail_ts", "asked"):
        monkeypatch.setattr(feed, attr, {})
    monkeypatch.setattr(feed, "health", main.FeedHealth(feed.name))
    monkeypatch.setattr(feed, "fetch", fetch)


# --------------------------------------------------------------------------
# Metadata
# --------------------------------------------------------------------------
def test_config_exposes_every_boot_default(client):
    body = get(client, "/api/config").json()
    assert set(body) == {"language", "city", "aiSource", "minScale", "recentCount", "customLink", "build"}
    assert body["city"] == config.DEFAULT_CITY
    assert body["recentCount"] == config.EARTHQUAKE_RECENT_COUNT


def test_build_changes_with_the_frontend(client, monkeypatch, tmp_path):
    """A wall tablet's page stays open for months: this is what makes it reload after an
    upgrade — and what must not change on a mere restart, or it reloads for nothing."""
    assert get(client, "/api/config").json()["build"] == get(client, "/api/health").json()["build"] == main.BUILD
    monkeypatch.setattr(main, "FRONTEND_DIR", str(tmp_path))
    (tmp_path / "app.js").write_text("1")
    (tmp_path / "style.css").write_text("2")
    before = main.frontend_build()
    assert before and main.frontend_build() == before
    (tmp_path / "style.css").write_text("3")
    assert main.frontend_build() != before


def test_cities_and_sources_match_config(client):
    cities = get(client, "/api/cities").json()
    assert [c["id"] for c in cities] == [c["id"] for c in config.CITIES]
    sources = get(client, "/api/ai-sources").json()
    assert [s["id"] for s in sources] == [s["id"] for s in config.AI_SOURCES]
    assert all("lang" in s for s in sources)


# --------------------------------------------------------------------------
# Data endpoints degrade instead of erroring
# --------------------------------------------------------------------------
@pytest.mark.parametrize("url,empty", [
    ("/api/fx", {}), ("/api/anime", []), ("/api/holiday", []),
    ("/api/earthquake/current", {}), ("/api/earthquake/latest", {}),
    ("/api/earthquake/recent", []),
])
def test_cold_start_returns_an_empty_shape_not_an_error(client, url, empty):
    main.latest.update({"fx": None, "anime": None, "holiday": None, "japan": None})
    main.eq_service.current = None
    main.eq_service.recent = []
    r = get(client, url)
    assert r.status_code == 200 and r.json() == empty


def test_widgets_serve_seeded_state(client):
    main.latest["fx"] = {"base": "CNY", "quote": "JPY", "rate": 23.3}
    main.latest["anime"] = [{"time": "21:00", "title": "x"}]
    main.latest["anime_day"] = main.datetime.datetime.now(main.JST).date().isoformat()
    main.latest["holiday"] = [{"date": "2026-08-11", "name": "山の日"}]
    assert get(client, "/api/fx").json()["rate"] == 23.3
    assert get(client, "/api/anime").json()[0]["time"] == "21:00"
    assert get(client, "/api/holiday").json()[0]["name"] == "山の日"


@pytest.mark.parametrize("city", ["", "nope", "__proto__", "../../etc/passwd", "x" * 5000])
def test_unknown_city_falls_back_to_the_default(client, monkeypatch, city):
    """An unbounded cache key would be a memory leak; junk must normalize."""
    calls = []

    async def fake(cfg):
        calls.append(cfg["id"])
        return {"city": cfg["city_name"]}

    monkeypatch.setattr(main.weather_feed, "fetch", fake)
    main.weather_feed.cache.clear()
    r = get(client, "/api/weather", params={"city": city})
    assert r.status_code == 200
    assert calls == [config.DEFAULT_CITY]
    assert set(main.weather_feed.cache) <= {c["id"] for c in config.CITIES}


def test_news_returns_both_columns(client, monkeypatch):
    async def fake(sid):
        return [{"title": "ai item"}]

    monkeypatch.setattr(main.ai_feed, "fetch", fake)
    main.ai_feed.cache.clear()
    main.latest["japan"] = [{"title": "jp item"}]
    body = get(client, "/api/news").json()
    assert body["ai"][0]["title"] == "ai item" and body["aiPending"] is False
    assert body["japan"][0]["title"] == "jp item"


def test_a_slow_ai_source_does_not_hold_up_the_news(client, monkeypatch):
    """hnrss can take 8 s for its first answer; the main column, tsunami rows included,
    waited with it. Now: what there is, `aiPending`, and the fetch carries on."""
    calls = []

    async def go():
        gate = asyncio.Event()

        async def slow(sid):
            calls.append(sid)
            await gate.wait()
            return [{"title": "ai item"}]
        answering(monkeypatch, main.ai_feed, slow)

        async def news():
            async with client() as c:
                return (await c.get("/api/news", params={"ai": "global"})).json()
        first = await news()
        gate.set()
        await asyncio.sleep(0)
        second = await news()
        gate.clear()
        main.ai_feed.cache["global"]["ts"] = 0
        return first, second, await news()
    monkeypatch.setattr(main, "AI_WAIT", 0.05)
    monkeypatch.setitem(main.latest, "japan", [{"title": "jp item"}])
    first, second, stale = asyncio.run(go())
    assert first["ai"] == [] and first["aiPending"] is True and first["japan"][0]["title"] == "jp item"
    assert second["ai"] == [{"title": "ai item"}] and second["aiPending"] is False
    assert stale["ai"] == [{"title": "ai item"}], "a slow refresh blanked the column"
    assert calls == ["global", "global"], "the first request's fetch was thrown away"


def test_a_failing_ai_source_is_not_pending(client, monkeypatch):
    """`aiPending` makes the tablet ask again within seconds: not during an outage."""
    async def down(sid):
        raise httpx.ConnectError("down")
    answering(monkeypatch, main.ai_feed, down)
    body = get(client, "/api/news").json()
    assert body["ai"] == [] and body["aiPending"] is False


# --------------------------------------------------------------------------
# QR code of a headline
# --------------------------------------------------------------------------
@pytest.fixture
def board(monkeypatch):
    """What /api/news currently shows: one AI headline and one main one."""
    async def fetch(sid):
        raise AssertionError("a QR code must not fetch anything")
    answering(monkeypatch, main.ai_feed, fetch)
    monkeypatch.setattr(main, "served_links", {})
    main.ai_feed.cache["cn"] = {"data": [{"title": "a", "link": "https://example.com/ai?a=1&b=日本"}], "ts": time.time()}
    monkeypatch.setitem(main.latest, "alerts", [])
    monkeypatch.setitem(main.latest, "japan", [{"title": "b", "link": "https://news.google.com/" + "x" * 1000}])


def test_qr_of_a_headline_a_tablet_shows(client, board, monkeypatch):
    news = get(client, "/api/news", params={"ai": "cn"}).json()
    links = [news["ai"][0]["link"], news["japan"][0]["link"]]
    monkeypatch.setitem(main.latest, "japan", [])           # replaced since; the wall still shows it
    codes = [get(client, "/api/news/qr.svg", params={"u": u}) for u in links]
    for r in codes:
        assert r.status_code == 200 and r.headers["content-type"] == "image/svg+xml"
        assert r.headers["cache-control"] == "public, max-age=86400"
        assert r.content.startswith(b"<svg") and b"<script" not in r.content
    assert codes[0].content != codes[1].content


@pytest.mark.parametrize("u", ["https://example.com/", "https://example.com/ai", "javascript:alert(1)", "", "x" * 5000])
def test_qr_is_not_an_open_generator(client, board, u):
    get(client, "/api/news", params={"ai": "cn"})
    assert get(client, "/api/news/qr.svg", params={"u": u}).status_code == 404


def test_a_link_too_long_for_a_qr_code_is_a_404_not_a_500(client, board, monkeypatch):
    """…even when it is on the board: past ~2,900 bytes there is no QR code to draw."""
    u = "https://news.google.com/" + "x" * 5000
    monkeypatch.setitem(main.latest, "japan", [{"title": "b", "link": u}, {"title": "c", "link": ""}])
    get(client, "/api/news", params={"ai": "cn"})
    assert u in main.served_links
    assert get(client, "/api/news/qr.svg", params={"u": u}).status_code == 404
    assert get(client, "/api/news/qr.svg", params={"u": ""}).status_code == 404


def test_links_handed_out_long_ago_are_forgotten(client, board):
    get(client, "/api/news", params={"ai": "cn"})
    main.served_links["https://example.com/old"] = time.time() - main.QR_LINK_TTL - 1
    assert len(main.served_links) == 3
    get(client, "/api/news", params={"ai": "cn"})
    assert len(main.served_links) == 2


def test_earthquake_current_rewrites_holdfor_to_the_remaining_time(client):
    main.eq_service.current = {"kind": "quake", "id": "1", "bulletin": "r",
                               "expiresAt": time.time() + 42, "holdFor": 90}
    body = get(client, "/api/earthquake/current").json()
    assert 40 <= body["holdFor"] <= 42, "clients count down on their own clock"


def test_expired_event_is_not_served(client):
    main.eq_service.current = {"kind": "quake", "expiresAt": time.time() - 1}
    assert get(client, "/api/earthquake/current").json() == {}


# --------------------------------------------------------------------------
# Weather: hourly strip, warnings
# --------------------------------------------------------------------------
def test_hourly_strip_is_cut_from_the_cached_document(client, monkeypatch):
    start = main.datetime.datetime.now(main.datetime.timezone.utc).replace(minute=0, second=0, microsecond=0)
    doc = {"properties": {"timeseries": [
        {"time": f"{start + main.datetime.timedelta(hours=i):%Y-%m-%dT%H:%M:%SZ}",
         "data": {"instant": {"details": {"air_temperature": 3.2}},
                  "next_1_hours": {"summary": {"symbol_code": "rain"}, "details": {"precipitation_amount": 1.0}}}}
        for i in range(-2, 48)]}}
    calls = []

    async def fetch(cfg):
        calls.append(cfg["id"])
        return doc
    answering(monkeypatch, main.hourly_feed, fetch)
    for _ in range(2):
        strip = get(client, "/api/weather/hourly", params={"city": "naha"}).json()
        assert len(strip) == config.HOURLY_COUNT and strip[0]["temp"] == 3
        assert strip[0]["precip"] == config.HOURLY_STEP, "every hour a point stands for counts"
    assert calls == ["naha"]


def test_hourly_strip_is_empty_on_a_cold_start_failure(client, monkeypatch):
    async def down(cfg):
        raise httpx.ConnectError("down")
    answering(monkeypatch, main.hourly_feed, down)
    r = get(client, "/api/weather/hourly")
    assert r.status_code == 200 and r.json() == []


GALE = {"code": "15", "name": "強風注意報", "level": 2, "leveled": False}


def test_unknown_warnings_are_not_no_warnings(client, monkeypatch):
    """An empty list alone cannot tell "none in force" from "no answer for hours"."""
    state = {"answer": httpx.ConnectError("down")}

    async def fetch(cfg):
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return state["answer"]
    answering(monkeypatch, main.warning_feed, fetch)
    warnings = lambda: get(client, "/api/weather/warnings", params={"city": "osaka"}).json()
    assert warnings() == {"known": False, "items": []}, "cold start"

    main.warning_feed.fail_ts.clear()
    state["answer"] = [GALE]
    assert warnings() == {"known": True, "items": [GALE]}

    state["answer"] = httpx.ConnectError("down")
    ent = main.warning_feed.cache["osaka"]
    ent["ts"] -= config.WARNING_MAX_AGE - 60
    assert warnings() == {"known": True, "items": [GALE]}, "a short outage keeps them up"
    ent["ts"] -= 120
    assert warnings() == {"known": False, "items": []}, "an old warning still shown as in force"

    main.warning_feed.fail_ts.clear()
    state["answer"] = []
    assert warnings() == {"known": True, "items": []}


def test_a_changed_warning_is_pushed_to_the_tablets(monkeypatch):
    """At once, for every city in use, and only when something did change."""
    class Stop(Exception):
        pass

    rounds = [[], [GALE], [GALE], httpx.ConnectError("down"), [GALE], []]
    pushed, after_round = [], []

    async def fetch(cfg):
        answer = rounds[len(after_round)] if cfg["id"] == "osaka" else []
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(seconds):
        after_round.append(len(pushed))
        if len(after_round) == len(rounds):
            raise Stop
    assert main.warning_feed.ttl < config.WARNING_REFRESH, "every other round would be served from the cache"
    answering(monkeypatch, main.warning_feed, fetch)
    monkeypatch.setattr(main.warning_feed, "ttl", -1)
    monkeypatch.setattr(main, "FAIL_COOLDOWN", 0)
    monkeypatch.setattr(main, "enqueue", pushed.append)
    osaka = main.find_city("osaka")
    main.warning_feed.asked["osaka"] = (main.time.time(), (osaka,))
    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    with pytest.raises(Stop):
        asyncio.run(main.warning_loop())
    assert after_round == [0, 1, 1, 1, 1, 2]
    assert pushed == [{"type": "warnings"}] * 2


# --------------------------------------------------------------------------
# Health
# --------------------------------------------------------------------------
def test_health_reports_feeds_and_the_quake_connection(client):
    body = get(client, "/api/health").json()
    assert set(body) >= {"status", "degraded", "uptime", "clients", "quake", "feeds"}
    assert body["status"] in ("ok", "degraded")
    assert set(body["quake"]) >= {"connected", "offlineFor", "fallbackActive"}


def test_health_flags_a_broken_feed(client):
    main.health("test.broken").failed(RuntimeError("boom"))
    body = get(client, "/api/health").json()
    assert "test.broken" in body["degraded"]
    assert body["status"] == "degraded"
    del main.HEALTH["test.broken"]


def test_health_flags_the_live_quake_feed_when_it_is_down(client):
    main.eq_service.connected = False
    body = get(client, "/api/health").json()
    assert "earthquake.live" in body["degraded"]


@pytest.mark.parametrize("path,status,logged", [
    ("/api/health", 200, False), ("/api/earthquake/current?_=1", 200, False),
    ("/api/health", 500, True), ("/api/earthquake/current", 404, True),        # a failed poll is news
    ("/api/weather", 200, True), ("/api/healthz", 200, True), ("/", 304, True),
])
def test_successful_polls_stay_out_of_the_access_log(path, status, logged):
    """43,000 lines a day buried everything else in the journal."""
    access = logging.getLogger("uvicorn.access")
    record = access.makeRecord(access.name, logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("10.0.0.5:51234", "GET", path, "1.1", status), None)
    assert bool(access.filter(record)) is logged


@pytest.mark.parametrize("args", [(), ("only one",), ({"a": 1},), ("a", "b", None, "d", "e")])
def test_lines_that_are_not_access_lines_pass(args):
    access = logging.getLogger("uvicorn.access")
    assert access.filter(access.makeRecord(access.name, logging.INFO, "", 0, "x", args, None))


# --------------------------------------------------------------------------
# Headers and static serving
# --------------------------------------------------------------------------
def test_security_headers_on_every_response(client):
    r = get(client, "/api/config")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    # frame-ancestors is ignored inside a <meta> CSP by spec, so it must be a header
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_frontend_is_revalidated_but_the_map_asset_is_cached(client):
    assert get(client, "/index.html").headers["cache-control"] == "no-cache"
    assert main.LONG_CACHED
    for path in main.LONG_CACHED:
        r = get(client, path)
        assert r.status_code == 200 and "max-age=86400" in r.headers["cache-control"], path


@pytest.mark.parametrize("path", [
    "/../backend/config.py", "/..%2fbackend%2fconfig.py", "/%2e%2e/backend/config.py",
    "/../../etc/passwd",
])
def test_static_mount_refuses_path_traversal(client, path):
    assert get(client, path).status_code in (403, 404)


def test_index_declares_a_strict_csp():
    from pathlib import Path
    html = (Path(main.FRONTEND_DIR) / "index.html").read_text()
    assert "default-src 'self'" in html
    assert "connect-src 'self'" in html


def test_every_script_referenced_by_index_exists():
    """The split into modules made load ORDER the only contract; a typo here is a
    blank dashboard."""
    import re
    from pathlib import Path
    fe = Path(main.FRONTEND_DIR)
    scripts = re.findall(r'<script src="([^"]+)"></script>', (fe / "index.html").read_text())
    assert scripts, "no scripts referenced"
    for s in scripts:
        assert (fe / s).exists(), f"index.html references a missing {s}"
    assert scripts[0] == "i18n.js" and scripts[1] == "core.js", scripts
    assert scripts[-1] == "app.js", "app.js runs init(); it has to load last"


# --------------------------------------------------------------------------
# WebSocket
# --------------------------------------------------------------------------
def test_websocket_replays_an_active_event_and_survives_a_binary_frame():
    from fastapi.testclient import TestClient
    main.eq_service.current = {"kind": "quake", "id": "1", "bulletin": "r",
                               "expiresAt": time.time() + 60, "holdFor": 90}
    main.clients.clear()
    client = TestClient(main.app)             # not as a context manager: that starts the real feeds
    with client.websocket_connect("/ws") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "earthquake" and msg["event"]["kind"] == "quake"
        ws.send_bytes(b"\x00\x01")          # receive_text() used to kill the socket here
        ws.send_text("ping")
    main.eq_service.current = None


def test_broadcast_fans_out_concurrently():
    """Sending in sequence made every screen wait out the timeout of each wedged one
    ahead of it — n stalled tablets meant 5n seconds before the last screen saw an EEW."""

    class Wedged:
        async def send_json(self, m):
            await asyncio.sleep(3600)

    class Fine:
        def __init__(self):
            self.at = None

        async def send_json(self, m):
            self.at = time.time()

    good = Fine()
    main.clients.clear()
    for _ in range(4):
        main.clients.add(Wedged())
    main.clients.add(good)

    start = time.time()
    asyncio.run(main.broadcast({"type": "earthquake"}))
    elapsed = time.time() - start
    assert good.at is not None, "the healthy client never received the alert"
    assert good.at - start < 1.0, "the healthy client waited behind the wedged ones"
    assert elapsed < main.SEND_TIMEOUT + 2, f"fan-out took {elapsed:.1f}s"
    assert main.clients == {good}, "wedged sockets were not evicted"
    main.clients.clear()


def test_client_cap_is_enforced():
    from fastapi.testclient import TestClient
    main.clients.clear()
    for _ in range(config.MAX_WS_CLIENTS):
        main.clients.add(object())
    client = TestClient(main.app)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
    main.clients.clear()


# --------------------------------------------------------------------------
# Demo endpoints
# --------------------------------------------------------------------------
@pytest.mark.skipif(not config.ENABLE_DEMO, reason="demo endpoints not mounted")
def test_demo_endpoints_are_unauthenticated_GETs(client):
    """Documenting the exposure, not endorsing it: while ENABLE_DEMO is on, a plain
    GET from anyone who can reach the port puts a fake alert on every screen."""
    assert get(client, "/api/demo/quake").json() == {"ok": True}
    assert main.eq_service.active() is not None
    main.eq_service.current = None


def test_a_broken_config_local_fails_loudly_a_missing_one_is_fine(tmp_path):
    """config_local.py holds this server's overrides (CUSTOM_LINK, …). A typo'd import
    inside it used to be swallowed as "no config_local", silently dropping them all."""
    import subprocess
    import sys
    backend = str(config.__file__).rsplit("/", 1)[0]

    def load(local=None):
        if local is not None:
            (tmp_path / "config_local.py").write_text(local)
        return subprocess.run([sys.executable, "-c", "import config; print(config.CUSTOM_LINK)"],
                              cwd=tmp_path, env={"PYTHONPATH": f"{tmp_path}:{backend}"},
                              capture_output=True, text=True)

    assert load().returncode == 0, "no config_local.py must be fine"
    ok = load('CUSTOM_LINK = "http://lan/x"\n')
    assert ok.returncode == 0 and ok.stdout.strip() == "http://lan/x"
    bad = load('import no_such_module_xyz\nCUSTOM_LINK = "http://lan/x"\n')
    assert bad.returncode != 0 and "no_such_module_xyz" in bad.stderr
