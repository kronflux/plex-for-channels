import hashlib

from sources.m3u import M3USource, parse_m3u, parse_m3u_urls
from tests.conftest import FakeResponse

PLAYLIST = """#EXTM3U
#EXTINF:-1 tvg-id="CBC.ca" tvg-logo="http://img.example/cbc.png" group-title="News" tvg-chno="5",CBC, Toronto
#EXTVLCOPT:http-user-agent=TestAgent/1.0
#EXTVLCOPT:http-referrer=http://ref.example/
http://s.example/live/cbc.m3u8?a=1&b=2,3
#EXTINF:-1 group-title="Misc",No Url Channel
#EXTINF:-1,Second
https://s.example/two.m3u8
"""


def test_pairs_split_at_the_first_equals():
    result = parse_m3u_urls("one=http://a.example/x?k=v|two=http://b.example/")
    assert result == {"one": "http://a.example/x?k=v", "two": "http://b.example/"}


def test_a_url_with_commas_and_equals_survives():
    url = "http://a.example/p.m3u?x=1,2&y=a=b"
    assert parse_m3u_urls("one=" + url) == {"one": url}
    entries = parse_m3u(PLAYLIST)
    assert entries[0]["url"] == "http://s.example/live/cbc.m3u8?a=1&b=2,3"


def test_a_bad_name_is_skipped(caplog):
    with caplog.at_level("INFO"):
        result = parse_m3u_urls("Bad_Name=http://secret.example/t|ok1=http://c.example/|noequals")
    assert result == {"ok1": "http://c.example/"}
    assert "secret.example" not in caplog.text


def test_extvlcopt_headers_are_attached():
    first = parse_m3u(PLAYLIST)[0]
    assert first["headers"] == {"User-Agent": "TestAgent/1.0", "Referer": "http://ref.example/"}
    assert first["name"] == "Toronto"
    assert first["guide_id"] == "CBC.ca"
    assert first["logo"] == "http://img.example/cbc.png"
    assert first["group"] == "News"
    assert first["number"] == "5"


def test_an_extinf_without_a_url_is_dropped():
    names = [entry["name"] for entry in parse_m3u(PLAYLIST)]
    assert names == ["Toronto", "Second"]


def test_ids_are_stable_across_parses(monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(200, PLAYLIST))
    source = M3USource("test", "http://list.example/p.m3u")
    first = source.load_channels()
    second = source.load_channels()
    assert [c["id"] for c in first] == [c["id"] for c in second]
    digest = hashlib.sha1(b"https://s.example/two.m3u8").hexdigest()[:12]
    assert first[1]["id"] == "m3u-test-" + digest
    assert source.name == "m3u-test"
    assert first[0]["guide_id"] == "CBC.ca" and first[1]["guide_id"] is None
    assert source.guide_urls() == []
    assert source.stream_url(first[1]["id"]) == "https://s.example/two.m3u8"
