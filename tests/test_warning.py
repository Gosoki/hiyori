"""気象警報・注意報 from JMA's data/r8/ feed.

The one mistake this parser must not make is reading "I could not tell" as "nothing in
force": the previous feed answered 200 for months after JMA had stopped updating it.
"""
import asyncio

import httpx
import pytest

import config
import warning as WA
from conftest import load_json


def city(cid):
    return next(c for c in config.CITIES if c["id"] == cid)


def report(kinds, code="1310400", field="class20Items"):
    return {"warning": {field: [{"areaCode": code, "kinds": kinds}]}}


@pytest.fixture(autouse=True)
def _fresh_cache():
    WA._cache.clear()
    yield
    WA._cache.clear()


# --------------------------------------------------------------------------
# Whose warnings
# --------------------------------------------------------------------------
def test_the_municipality_decides_not_its_region():
    """2026-12-22 20:07, verbatim: 濃霧注意報 for 京都府南部, but not for 京都市 itself."""
    doc = load_json("jma_warning_kyoto.json")
    assert WA.parse(doc, city("kyoto")) == []
    region_only = {**city("kyoto"), "city_code": None}
    assert [w["name"] for w in WA.parse(doc, region_only)] == ["濃霧注意報"], "no city_code: the sub-region's"


def test_the_reports_of_an_office_add_up():
    """2026-12-21 16:16, verbatim: thunder in force, wind and waves lifted in the reports
    of their own — which stay in the document with 解除."""
    assert WA.parse(load_json("jma_warning_kanazawa.json"), city("kanazawa")) == [
        {"code": "14", "name": "雷注意報", "level": 2, "leveled": False}]


def test_a_report_that_lists_only_the_region_still_counts():
    doc = [report([{"code": "15", "status": "発表"}], "130010", "class10Items"),
           report([{"status": "発表警報・注意報はなし"}])]
    assert [w["name"] for w in WA.parse(doc, city("tokyo"))] == ["強風注意報"]


# --------------------------------------------------------------------------
# What is in force
# --------------------------------------------------------------------------
def test_most_severe_first():
    doc = [report([{"code": "14", "status": "継続"}, {"code": "43", "status": "発表"}]),
           report([{"code": "35", "status": "特別警報から警報"}, {"code": "08", "status": "発表"}])]
    assert [(w["name"], w["level"], w["leveled"]) for w in WA.parse(doc, city("tokyo"))] == [
        ("暴風特別警報", 5, False), ("大雨危険警報", 4, True), ("高潮警報", 3, True), ("雷注意報", 2, False)]


def test_a_kind_newer_than_our_table_still_shows():
    """JMA added a whole level in 2026-05: an unknown code is a warning we cannot name,
    not one we may drop."""
    out = WA.parse([report([{"code": "99", "status": "発表"}, {"code": 14, "status": None}])], city("tokyo"))
    assert [(w["code"], w["name"], w["level"]) for w in out] == [("14", "雷注意報", 2), ("99", "気象警報・注意報", 2)]


@pytest.mark.parametrize("kinds", [[], None, [{"status": "発表警報・注意報はなし"}], [{"code": "14", "status": "解除"}],
                                   [{"code": None, "status": None}], [{}]])
def test_nothing_in_force_is_an_answer(kinds):
    assert WA.parse([report(kinds)], city("tokyo")) == []


@pytest.mark.parametrize("doc", [None, [], {}, "x", [{}], [{"warning": None}], [report([], "2710000")],
                                 [{"warning": {"class10Items": None, "class20Items": []}}]])
def test_a_document_without_the_city_is_an_error_not_an_all_clear(doc):
    with pytest.raises(ValueError):
        WA.parse(doc, city("tokyo"))


def test_levels_follow_the_official_names():
    """The full-width banner opens at level 4: a wrong number here is a missed one."""
    for code, (name, level, _) in WA.KINDS.items():
        want = 5 if "特別警報" in name else 4 if "危険警報" in name else 3 if name.endswith("警報") else 2
        assert level == want, (code, name)


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------
@pytest.fixture
def upstream(monkeypatch):
    """`answers` are handed out in turn; `asked` collects the requests."""
    state = {"answers": [], "asked": []}
    real = httpx.AsyncClient

    def handler(req):
        state["asked"].append(req)
        return state["answers"].pop(0)
    monkeypatch.setattr(WA.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return state


def test_an_unchanged_feed_keeps_the_warnings(upstream):
    upstream["answers"] = [httpx.Response(200, json=load_json("jma_warning_kanazawa.json"), headers={"etag": '"a"'}),
                           httpx.Response(304)]
    first = asyncio.run(WA.fetch_warnings(city("kanazawa")))
    assert first and asyncio.run(WA.fetch_warnings(city("kanazawa"))) == first, "a 304 read as no warnings"
    assert upstream["asked"][0].url.path.endswith("/data/r8/170000.json"), "not the feed that froze in 2026-05"
    assert upstream["asked"][1].headers["if-none-match"] == '"a"'


def test_an_unreadable_document_is_asked_for_again_in_full(upstream):
    upstream["answers"] = [httpx.Response(200, text="<html>", headers={"etag": '"bad"'}),
                           httpx.Response(200, json=[report([])])]
    with pytest.raises(ValueError):
        asyncio.run(WA.fetch_warnings(city("tokyo")))
    assert asyncio.run(WA.fetch_warnings(city("tokyo"))) == []
    assert "if-none-match" not in upstream["asked"][1].headers


def test_an_outage_is_an_error(upstream):
    upstream["answers"] = [httpx.Response(503)]
    with pytest.raises(httpx.HTTPError):
        asyncio.run(WA.fetch_warnings(city("tokyo")))
