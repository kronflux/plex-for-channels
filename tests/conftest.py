import json
import sys
import types

import pytest

from sources.base import Source, SourceError, make_channel


class FakeResponse:
    """Stands in for requests.Response in tests."""

    def __init__(self, status=200, body=b"", headers=None, url=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.status_code = status
        self.content = body
        self.headers = headers or {}
        self.url = url
        self.closed = False

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)

    def iter_content(self, chunk_size=8192):
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start:start + chunk_size]

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code} error", response=self)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


@pytest.fixture
def data_dir(tmp_path):
    path = tmp_path / "data"
    path.mkdir()
    return path


class FakeSource(Source):
    """A source with a fixed channel list, or one that always fails to load."""

    def __init__(self, name, names=(), error=None, guides=(), urls=None, extra=None):
        self.name = name
        self.error = error
        self.guides = list(guides)
        self.urls = dict(urls or {})
        self.items = []
        for index, channel_name in enumerate(names, start=1):
            fields = dict((extra or {}).get(str(index), {}))
            fields.setdefault("guide_id", f"g{index}")
            self.items.append(make_channel(name, str(index), channel_name, **fields))

    def load_channels(self):
        if self.error is not None:
            raise self.error
        return list(self.items)

    def stream_url(self, channel_id):
        return self.urls.get(channel_id, f"https://{self.name}.test/{channel_id}.m3u8")

    def guide_urls(self):
        return list(self.guides)


PLEX_PLAYLIST = (
    "#EXTM3U\r\n\r\n"
    '#EXTINF:-1 channel-id="plex-one" tvg-id="id1",One\n'
    "http://localhost/hls/one.m3u8\n\n"
    '#EXTINF:-1 channel-id="plex-two" tvg-id="id2",Two\n'
    "http://localhost/stream/two\n\n"
    '#EXTINF:-1 channel-id="plex-three" tvg-id="id3",Three\n'
    "http://localhost/hls/three.m3u8\n\n"
)


class StubPlexClient:
    """Replaces plex.Client so the server module can be imported without Plex."""

    def __init__(self):
        self.token_keychain = {}
        self.proxy_map = {}
        self.playlist_text = PLEX_PLAYLIST

    def generate_playlist(self, provider, args, host):
        return self.playlist_text, None

    def channels(self, args):
        return {}, None

    def token(self, args):
        return {}, None

    def body_text(self, provider, host, geo_code_list):
        return ""


@pytest.fixture
def server(tmp_path, monkeypatch):
    """The pywsgi module, imported with a stub Plex client and an empty working folder."""
    monkeypatch.chdir(tmp_path)
    fake_plex = types.ModuleType("plex")
    fake_plex.Client = StubPlexClient
    monkeypatch.setitem(sys.modules, "plex", fake_plex)
    sys.modules.pop("pywsgi", None)
    import pywsgi
    pywsgi.app.root_path = str(tmp_path)
    yield pywsgi
    sys.modules.pop("pywsgi", None)


@pytest.fixture
def make_hub(tmp_path):
    """Build a Hub over fake sources, loaded and grouped, with no checker."""
    def build(*sources, check_streams=True):
        from health import HealthStore
        from registry import Hub, Registry
        store = HealthStore(tmp_path / "data" / "health.json", log=lambda *a: None)
        hub = Hub(Registry(list(sources), log=lambda *a: None), store, tmp_path / "data",
                  check_streams=check_streams, log=lambda *a: None)
        hub.registry.load_all(timeout=5)
        hub.regroup({})
        return hub
    return build


def hide(store, channel_id, last="gone"):
    store.streams[channel_id] = {"fails": 2, "hidden": True, "last": last,
                                 "checked_at": "2026-12-11T00:00:00Z", "height": None,
                                 "bandwidth": None, "seen_at": "2026-12-11T00:00:00Z"}


def passed(store, channel_id, height=1080, bandwidth=5_000_000):
    store.streams[channel_id] = {"fails": 0, "hidden": False, "last": "ok",
                                 "checked_at": "2026-12-11T00:00:00Z", "height": height,
                                 "bandwidth": bandwidth, "seen_at": "2026-12-11T00:00:00Z"}
