import requests

from registry import pick_stream
from sources.base import make_channel
from tests.conftest import FakeResponse, FakeSource, hide


class Store:
    def __init__(self, hidden=()):
        self.hidden = set(hidden)

    def is_hidden(self, channel_id):
        return channel_id in self.hidden


def members(*sources):
    return [make_channel(source, "1", "CBC News", headers={"Referer": f"https://{source}.test/"})
            for source in sources]


def url_for(channel):
    return f"https://{channel['source']}.test/live.m3u8"


def getter(statuses, calls):
    def get(url, **kwargs):
        calls.append((url, kwargs))
        status = statuses[url]
        if isinstance(status, Exception):
            raise status
        return FakeResponse(status, b"#EXTM3U")
    return get


def test_falls_back_to_the_first_stream_that_answers():
    calls = []
    get = getter({"https://roku.test/live.m3u8": 503, "https://pluto.test/live.m3u8": 200}, calls)
    assert pick_stream(members("roku", "pluto"), url_for, Store(), get=get) == "https://pluto.test/live.m3u8"
    assert all(kwargs["timeout"] == (3, 3) for _, kwargs in calls)
    assert calls[0][1]["headers"]["Referer"] == "https://roku.test/"


def test_all_failing_returns_the_first_stream():
    calls = []
    get = getter({"https://roku.test/live.m3u8": requests.ConnectionError("x"),
                  "https://pluto.test/live.m3u8": 404}, calls)
    assert pick_stream(members("roku", "pluto"), url_for, Store(), get=get) == "https://roku.test/live.m3u8"
    assert len(calls) == 2


def test_a_single_stream_is_not_tested():
    calls = []
    assert pick_stream(members("roku"), url_for, Store(), get=getter({}, calls)) == "https://roku.test/live.m3u8"
    assert calls == []


def test_hidden_members_are_not_tested():
    calls = []
    get = getter({"https://pluto.test/live.m3u8": 200}, calls)
    picked = pick_stream(members("roku", "pluto"), url_for, Store(hidden={"roku-1"}), get=get)
    assert picked == "https://pluto.test/live.m3u8"
    assert [url for url, _ in calls] == ["https://pluto.test/live.m3u8"]


def test_at_most_three_streams_are_tested():
    calls = []
    names = ["roku", "samsung", "pluto", "m3u-a", "m3u-b"]
    get = getter({f"https://{n}.test/live.m3u8": 503 for n in names}, calls)
    assert pick_stream(members(*names), url_for, Store(), get=get) == "https://roku.test/live.m3u8"
    assert len(calls) == 3


def test_stops_after_eight_seconds():
    calls = []
    ticks = iter([0, 0, 9, 9, 9])
    get = getter({"https://roku.test/live.m3u8": 503, "https://pluto.test/live.m3u8": 200}, calls)
    picked = pick_stream(members("roku", "pluto"), url_for, Store(), get=get, clock=lambda: next(ticks))
    assert picked == "https://roku.test/live.m3u8"
    assert len(calls) == 1


def test_play_route_redirects_and_unknown_is_404(server, make_hub, monkeypatch):
    server.hub = make_hub(FakeSource("roku", ["A"]))
    client = server.app.test_client()
    response = client.get("/play/roku-1")
    assert response.status_code == 302
    assert response.headers["Location"] == "https://roku.test/roku-1.m3u8"
    assert client.get("/play/roku-9").status_code == 404
    assert client.get("/play/all-nothing").status_code == 404


def test_each_test_is_capped_by_the_time_left():
    calls = []
    names = ["roku", "samsung", "pluto"]
    get = getter({f"https://{n}.test/live.m3u8": 503 for n in names}, calls)
    ticks = iter([0, 0, 6, 7.5])
    pick_stream(members(*names), url_for, Store(), get=get, clock=lambda: next(ticks))
    assert [kwargs["timeout"] for _, kwargs in calls] == [(3, 3), (1.0, 1.0), (0.25, 0.25)]
