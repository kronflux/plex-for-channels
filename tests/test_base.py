import pytest
import requests

from sources import Source, SourceError, make_channel
from sources import base
from tests.conftest import FakeResponse

CHANNEL_KEYS = {"id", "source", "name", "logo", "group", "number", "guide_id", "tmsid", "headers", "url"}


def test_make_channel_has_the_interface_keys():
    channel = make_channel("roku", "abc", "News", logo="l.png", guide_id="abc")
    assert set(channel) == CHANNEL_KEYS
    assert channel["id"] == "roku-abc"
    assert channel["source"] == "roku"
    assert channel["headers"] == {}
    assert channel["url"] is None


def test_source_error_text_has_no_url(monkeypatch):
    def boom(url, **kwargs):
        raise requests.ConnectionError(f"cannot reach {url}?token=SECRET123")

    monkeypatch.setattr(base.requests, "get", boom)
    with pytest.raises(SourceError) as caught:
        base.http_get("https://example.test/feed.json")
    assert "http" not in str(caught.value)
    assert "SECRET123" not in str(caught.value)
    assert caught.value.kind == "ConnectionError"
    assert caught.value.status is None


def test_http_error_keeps_only_the_status(monkeypatch):
    monkeypatch.setattr(base.requests, "get", lambda url, **kwargs: FakeResponse(status=503, url=url))
    with pytest.raises(SourceError) as caught:
        base.http_get("https://example.test/feed.json")
    assert str(caught.value) == "HTTPError 503"


def test_http_get_returns_the_response(monkeypatch):
    seen = {}

    def fake(url, **kwargs):
        seen.update(kwargs)
        return FakeResponse(body=b"ok")

    monkeypatch.setattr(base.requests, "get", fake)
    assert base.http_get("https://example.test/x", headers={"A": "b"}).content == b"ok"
    assert seen["timeout"] == (10, 30)
    assert seen["headers"] == {"A": "b"}


def test_source_defaults():
    source = Source()
    assert source.check_concurrency == 4
    assert source.guide_urls() == []
    with pytest.raises(NotImplementedError):
        source.load_channels()
