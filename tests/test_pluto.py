import json

import pytest

from sources import pluto
from sources.base import SourceError
from tests.conftest import FakeResponse


def boot_body(token, country="DE"):
    return json.dumps({
        "sessionToken": token,
        "servers": {"stitcher": "https://stitch.example"},
        "stitcherParams": "a=1&b=2",
        "session": {"countryCode": country},
    })


CHANNELS = {"data": [
    {"id": "c1", "name": "One", "number": 5, "stitched": {"path": "/stitch/c1/master.m3u8"}},
    {"id": "c2", "name": "No path", "number": 6, "stitched": {}},
    {"id": "c3", "name": "Missing stitched", "number": 7},
]}


class Net:
    """Serves boot and channel responses and records each request."""

    def __init__(self, tokens=("tok1", "tok2"), boot_status=200, country="DE"):
        self.tokens = list(tokens)
        self.boot_status = boot_status
        self.country = country
        self.boots = 0
        self.calls = []

    def __call__(self, url, *, headers=None, timeout=None):
        self.calls.append((url, dict(headers or {})))
        if url.startswith("https://boot.pluto.tv/v4/start"):
            self.boots += 1
            if self.boot_status != 200:
                raise SourceError("HTTPError", self.boot_status)
            return FakeResponse(body=boot_body(self.tokens[self.boots - 1], self.country))
        if url.startswith("https://service-channels.clusters.pluto.tv/v2/guide/channels?"):
            return FakeResponse(body=json.dumps(CHANNELS))
        raise AssertionError("unexpected url")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def net(monkeypatch):
    n = Net()
    monkeypatch.setattr(pluto, "http_get", n)
    return n


def test_channels_need_a_stitched_path(net):
    channels = pluto.PlutoSource().load_channels()
    assert [c["id"] for c in channels] == ["pluto-c1"]
    assert channels[0]["url"] is None
    assert channels[0]["name"] == "One"
    channel_call = [c for c in net.calls if "service-channels" in c[0]][0]
    assert channel_call[1]["Authorization"] == "Bearer tok1"
    assert "limit=1000" in channel_call[0]
    assert all("X-Forwarded-For" not in h for _, h in net.calls)


def test_stream_url_carries_the_current_token(net):
    source = pluto.PlutoSource()
    source.load_channels()
    assert source.stream_url("pluto-c1") == (
        "https://stitch.example/v2/stitch/c1/master.m3u8"
        "?a=1&b=2&jwt=tok1&masterJWTPassthrough=true")
    assert source.stream_url("pluto-c2") is None


def test_session_renews_after_55_minutes(net):
    clock = Clock()
    source = pluto.PlutoSource(clock=clock)
    source.load_channels()
    clock.now += 54 * 60
    assert "jwt=tok1" in source.stream_url("pluto-c1")
    assert net.boots == 1
    clock.now += 2 * 60
    assert "jwt=tok2" in source.stream_url("pluto-c1")
    assert net.boots == 2


def test_boot_failure_raises_source_error(monkeypatch):
    monkeypatch.setattr(pluto, "http_get", Net(boot_status=503))
    with pytest.raises(SourceError) as info:
        pluto.PlutoSource().load_channels()
    assert info.value.status == 503


def test_guide_url_follows_region_or_boot_country(net, monkeypatch):
    assert pluto.PlutoSource("gb").guide_urls() == ["https://i.mjh.nz/PlutoTV/gb.xml.gz"]
    assert pluto.PlutoSource().guide_urls() == ["https://i.mjh.nz/PlutoTV/de.xml.gz"]
    monkeypatch.setattr(pluto, "http_get", Net(country=""))
    assert pluto.PlutoSource().guide_urls() == ["https://i.mjh.nz/PlutoTV/us.xml.gz"]
