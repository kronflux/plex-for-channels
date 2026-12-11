import gzip
import json

import pytest
import requests

from sources import SourceError
from sources.roku import RokuSource
from sources.samsung import SamsungSource
from tests.conftest import FakeResponse

ROKU_FEED = {
    "headers": {"User-Agent": "test-agent"},
    "channels": {
        "r1": {"name": "Roku One", "logo": "http://l/1.png", "group": "News", "chno": 101},
        "r2": {"name": "Roku Two", "slug": "custom-{id}.m3u8"},
        "r3": {"name": "Locked", "license_url": "http://drm/x"},
    },
}

SAMSUNG_FEED = {
    "regions": {
        "us": {"channels": {
            "ABC": {"name": "Alpha", "logo": "http://l/a.png", "group": "News", "chno": 5},
            "DRM": {"name": "Locked", "license_url": "http://drm/x"},
            "DUP": {"name": "Dup US"},
        }},
        "ca": {"channels": {
            "DUP": {"name": "Dup CA"},
            "CAN": {"name": "Canuck"},
        }},
    }
}


def serve(monkeypatch, feed, gz=False):
    body = json.dumps(feed).encode()
    if gz:
        body = gzip.compress(body)
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return FakeResponse(200, body)

    monkeypatch.setattr("sources.base.requests.get", fake_get)
    return calls


def test_roku_lists_non_drm_channels(monkeypatch):
    serve(monkeypatch, ROKU_FEED)
    source = RokuSource()
    channels = source.load_channels()
    assert [c["id"] for c in channels] == ["roku-r1", "roku-r2"]
    first = channels[0]
    assert first["guide_id"] == "r1"
    assert first["number"] == 101
    assert first["headers"] == {"User-Agent": "test-agent"}
    assert source.stream_url("r1") == "https://jmp2.uk/rok-r1.m3u8"
    assert source.stream_url("roku-r2") == "https://jmp2.uk/custom-r2.m3u8"
    assert source.stream_url("missing") is None
    assert source.guide_urls() == ["https://i.mjh.nz/Roku/all.xml.gz"]


def test_samsung_drops_licence_channels(monkeypatch):
    calls = serve(monkeypatch, SAMSUNG_FEED, gz=True)
    source = SamsungSource(["us"])
    channels = source.load_channels()
    assert calls == ["https://i.mjh.nz/SamsungTVPlus/.channels.json.gz"]
    assert [c["id"] for c in channels] == ["samsung-ABC", "samsung-DUP"]
    assert channels[0]["url"] == "https://jmp2.uk/stvp-ABC"
    assert source.stream_url("ABC") == "https://jmp2.uk/stvp-ABC"
    assert source.guide_urls() == ["https://i.mjh.nz/SamsungTVPlus/us.xml.gz"]


def test_samsung_two_regions_skips_a_repeated_id(monkeypatch):
    serve(monkeypatch, SAMSUNG_FEED, gz=True)
    source = SamsungSource(["us", "ca"])
    channels = source.load_channels()
    assert [c["id"] for c in channels] == ["samsung-ABC", "samsung-DUP", "samsung-CAN"]
    assert [c["name"] for c in channels if c["id"] == "samsung-DUP"] == ["Dup US"]
    assert source.guide_urls() == [
        "https://i.mjh.nz/SamsungTVPlus/us.xml.gz",
        "https://i.mjh.nz/SamsungTVPlus/ca.xml.gz",
    ]


def test_an_unknown_region_gives_an_empty_list_not_an_error(monkeypatch):
    serve(monkeypatch, SAMSUNG_FEED, gz=True)
    assert SamsungSource(["zz"]).load_channels() == []


def test_feed_failure_raises_source_error_without_the_url(monkeypatch):
    def boom(url, **kwargs):
        raise requests.ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr("sources.base.requests.get", boom)
    with pytest.raises(SourceError) as info:
        RokuSource().load_channels()
    assert "mjh.nz" not in str(info.value)
    assert "http" not in str(info.value)


def test_samsung_uses_the_slug_the_feed_declares(monkeypatch):
    feed = dict(SAMSUNG_FEED, slug="stvp2-{id}")
    serve(monkeypatch, feed, gz=True)
    channels = SamsungSource(["us"]).load_channels()
    assert channels[0]["url"] == "https://jmp2.uk/stvp2-ABC"
