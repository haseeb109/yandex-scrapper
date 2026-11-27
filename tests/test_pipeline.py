import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from yvs.yandex_api import YandexVideoClient, YandexBlocked
from yvs.models import parse_views, parse_duration, normalize_url
from yvs.ranker import dedupe, passes_filters, score_all
from yvs.config import DEFAULTS
from yvs.schema_map import to_markdown

data = json.loads((Path(__file__).parent / "fixture_yandex.json").read_text())

def test_parse():
    vids, nxt = YandexVideoClient.parse(data, "f-16 takeoff")
    assert nxt is True and len(vids) == 3
    a, b, c = vids
    assert a.title == "F-16 Takeoff Full Cockpit View HD" and a.duration == 845 and a.views == 1_200_000
    assert a.url.startswith("https://") and a.host == "youtube.com" and a.channel == "AirForceChannel"
    assert a.thumbnail.startswith("https://")
    assert b.date.startswith("2023-11-14") and b.duration == 31
    assert c.views == 3400 and c.is_hd is True and c.host == "vk.com"

def test_helpers():
    assert parse_views("15.400") == 15400 and parse_views("2,5 млн") == 2_500_000 and parse_views(77) == 77
    assert parse_duration("1:02:03") == 3723 and parse_duration("PT4M5S") == 245
    assert normalize_url("https://youtu.be/abc123") == normalize_url("http://www.youtube.com/watch?v=abc123&feature=share")

def test_filters_and_rank():
    vids, _ = YandexVideoClient.parse(data, "f-16 takeoff")
    vids = dedupe(vids + vids)
    assert len(vids) == 3
    f = DEFAULTS["filters"]
    kept = [v for v in vids if passes_filters(v, f)[0]]
    assert [v.extra["yandex_id"] for v in kept] == ["a1", "a3"]   # short + #shorts dropped
    score_all(kept, "f-16 takeoff", f)
    assert all(0 <= v.score <= 10.5 for v in kept)

def test_blocked():
    try:
        YandexVideoClient.parse({"type": "foo"}, "x"); assert False
    except YandexBlocked:
        pass

def test_schema_map():
    md = to_markdown(data)
    assert "results.clips.dups[].duration.value" in md

def test_request_params(monkeypatch):
    c = YandexVideoClient(delay=(0, 0))
    c._warmed = True
    seen = {}
    class R:
        url = "https://yandex.com/video/search"; status_code = 200
        content = json.dumps(data).encode(); text = content.decode(); headers = {"Content-Type": "application/json"}
        def json(self): return data
    def fake_get(url, params=None, timeout=None, **k):
        seen.update(params); return R()
    monkeypatch.setattr(c.s, "get", fake_get)
    vids = c.search("f-16", pages=1, duration="long", hd=True, within=2)
    assert seen["format"] == "json" and "hd" not in seen and seen["duration"] == "long" and seen["within"] == 2
    assert json.loads(seen["request"])["blocks"][0]["block"] == "video-app"
    assert len(vids) == 3


def test_extract_embedded_script_and_attribute():
    from yvs.yandex_api import extract_embedded
    import html as h
    clips = data["results"]["clips"]
    page1 = "<html><script>window.__STATE__={\"x\":1,\"clips\":" + json.dumps(clips) + ",\"hasNextPage\":true}</script></html>"
    page2 = "<div data-state=\"" + h.escape(json.dumps({"results": {"clips": clips}})) + "\"></div>"
    for page in (page1, page2):
        d = extract_embedded(page)
        vids, _ = YandexVideoClient.parse(d, "f-16")
        assert len(vids) == 3


def test_strategy_fallback(monkeypatch):
    c = YandexVideoClient(delay=(0, 0))
    c._warmed = True
    empty = {"results": {"clips": {"items": [], "dups": []}, "search": {"hasNextPage": False}}}
    calls = []
    def fake_run(name, text, page, duration, hd, within):
        calls.append(name)
        c.last_text = "{}"
        return data if name == "html" else empty
    monkeypatch.setattr(c, "_run_strategy", fake_run)
    monkeypatch.setattr(c, "_save_raw", lambda *a: None)
    vids, _ = c.search_page("f-16", hd=True)
    assert calls == ["json+ctx", "json", "html"] and len(vids) == 3 and c.strategy == "html"
    calls.clear()
    c.search_page("other", hd=True)
    assert calls[0] == "html"          # remembered


def test_dict_items_and_renamed_fields():
    """Yandex's Nov-2026 shape: items/dups as id-keyed dicts, fields under other names."""
    d = {"results": {"search": {"hasNextPage": True}, "clips": {
        "items": {
            "v1": {"title": "Drone strike full video", "player": {"poster": "//avatars.mds.yandex.net/i?id=1"},
                   "source": {"pageUrl": "https://www.youtube.com/watch?v=AAA111", "host": "youtube.com"}},
            "v2": {"meta": {"name": "FPV footage"}, "links": {"href": "https://rutube.ru/video/abc/"}},
        },
        "dups": {"v1": {"stats": {"duration": {"value": 754}, "viewCount": 12000}, "publicationDate": "2025-03-01T00:00:00Z"},
                 "v2": {"duration": "12:05"}},
    }}}
    YandexVideoClient._logged_sample = False
    vids, nxt = YandexVideoClient.parse(d, "drone")
    assert nxt and len(vids) == 2
    a, b = vids
    assert a.url == "https://www.youtube.com/watch?v=AAA111" and a.duration == 754 and a.views == 12000
    assert a.thumbnail.startswith("https://avatars") and a.title == "Drone strike full video" and a.date.startswith("2025-03-01")
    assert b.url == "https://rutube.ru/video/abc/" and b.duration == 725
