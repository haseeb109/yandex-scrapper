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
        content = json.dumps(data).encode(); headers = {"Content-Type": "application/json"}
        def json(self): return data
    def fake_get(url, params=None, timeout=None, **k):
        seen.update(params); return R()
    monkeypatch.setattr(c.s, "get", fake_get)
    vids = c.search("f-16", pages=1, duration="long", hd=True, within=2)
    assert seen["format"] == "json" and seen["hd"] == 1 and seen["duration"] == "long" and seen["within"] == 2
    assert json.loads(seen["request"])["blocks"][0]["block"] == "video-app"
    assert len(vids) == 3
