import pytest

from sources.base import SourceError
from sources.plex_adapter import PlexSource


def station(slug, key="/library/parts/abc/file.m3u8", **extra):
    item = {
        "call_sign": slug.upper(),
        "slug": slug,
        "name": slug.title(),
        "logo": "https://img.example/" + slug + ".png",
        "id": "id-" + slug,
        "key": key,
        "gridKey": "grid-" + slug,
        "group": ["News", "Live"],
    }
    item.update(extra)
    return item


class StubClient:
    def __init__(self, by_geo, keychain=None, error=None, new_tokens=None):
        self.by_geo = by_geo
        self.token_keychain = dict(keychain or {})
        self.error = error
        self.new_tokens = new_tokens or {}
        self.channel_calls = []
        self.token_calls = []

    def channels(self, args):
        self.channel_calls.append(args)
        if self.error:
            return None, self.error
        return self.by_geo, None

    def token(self, args):
        self.token_calls.append(args)
        geo = args["regions"]
        if geo in self.new_tokens:
            self.token_keychain[geo] = {"access_token": self.new_tokens[geo]}
        return self.token_keychain, None


def by_geo():
    return {
        "local": {"g1": station("news-now", tmsid="12345"), "g2": station("movies")},
        "ca": {"g3": station("maple"), "g1": station("news-now")},
    }


def test_ids_come_from_slugs():
    client = StubClient(by_geo())
    source = PlexSource(client)
    channels = source.load_channels()
    by_id = {c["id"]: c for c in channels}
    assert sorted(by_id) == ["plex-maple", "plex-movies", "plex-news-now"]
    news = by_id["plex-news-now"]
    assert news["source"] == "plex"
    assert news["guide_id"] == "id-news-now"
    assert news["tmsid"] == "12345"
    assert news["url"] is None
    assert news["name"] == "News-Now"
    assert client.channel_calls == [{}]
    assert source.name == "plex"
    assert source.guide_urls() == []


def test_stream_url_uses_the_regions_token():
    client = StubClient(
        by_geo(),
        keychain={"local": {"access_token": "tok-local"}, "ca": {"access_token": "tok-ca"}},
    )
    source = PlexSource(client)
    source.load_channels()
    assert (
        source.stream_url("plex-maple")
        == "https://epg.provider.plex.tv/library/parts/abc/file.m3u8?X-Plex-Token=tok-ca"
    )
    assert source.stream_url("plex-movies").endswith("X-Plex-Token=tok-local")
    assert source.stream_url("plex-unknown") is None


def test_an_error_from_channels_raises_source_error():
    client = StubClient({}, error="[ERROR - PLEX] secret detail with token=abc")
    with pytest.raises(SourceError) as info:
        PlexSource(client).load_channels()
    assert info.value.kind == "PlexError"
    assert "secret" not in str(info.value)


def test_a_missing_token_asks_the_client_once():
    client = StubClient(by_geo(), new_tokens={"ca": "fresh"})
    source = PlexSource(client)
    source.load_channels()
    first = source.stream_url("plex-maple")
    second = source.stream_url("plex-maple")
    assert first.endswith("X-Plex-Token=fresh")
    assert second == first
    assert client.token_calls == [{"regions": "ca"}]


def test_no_key_or_no_token_gives_none():
    data = {"local": {"g1": station("nokey", key=""), "g2": station("notoken")}}
    client = StubClient(data)
    source = PlexSource(client)
    source.load_channels()
    assert source.stream_url("plex-nokey") is None
    assert source.stream_url("plex-notoken") is None
