from sources.base import SourceError
from tests.conftest import FakeSource, hide


def test_each_source_lists_its_channels(server, make_hub):
    server.hub = make_hub(FakeSource("roku", ["A", "B"]), FakeSource("m3u-test", ["C"]))
    client = server.app.test_client()
    roku = client.get("/roku/playlist.m3u")
    assert roku.status_code == 200
    body = roku.get_data(as_text=True)
    assert body.startswith("#EXTM3U")
    assert body.count("#EXTINF") == 2
    assert "http://localhost/play/roku-1\n" in body
    assert "/play/m3u-test-1" in client.get("/m3u-test/playlist.m3u").get_data(as_text=True)


def test_one_failing_source_leaves_the_others_serving(server, make_hub):
    server.hub = make_hub(FakeSource("roku", error=SourceError("ConnectionError")),
                          FakeSource("samsung", ["A"]))
    client = server.app.test_client()
    status = client.get("/status.json").get_json()
    assert status["sources"]["roku"]["error"] == "ConnectionError"
    assert status["sources"]["roku"]["channels"] == 0
    assert client.get("/samsung/playlist.m3u").status_code == 200
    empty = client.get("/roku/playlist.m3u")
    assert empty.status_code == 200 and empty.get_data(as_text=True).strip() == "#EXTM3U"


def test_hidden_channels_leave_the_source_playlist(server, make_hub):
    hub = make_hub(FakeSource("roku", ["A", "B"]))
    hide(hub.store, "roku-2")
    server.hub = hub
    client = server.app.test_client()
    assert client.get("/roku/playlist.m3u").get_data(as_text=True).count("#EXTINF") == 1
    assert client.get("/roku/playlist.m3u?health=all").get_data(as_text=True).count("#EXTINF") == 2


def test_unknown_source_is_404(server, make_hub):
    server.hub = make_hub(FakeSource("roku", ["A"]))
    client = server.app.test_client()
    for path in ["/nosuch/playlist.m3u", "/nosuch/channels.json", "/nosuch/epg.xml",
                 "/roku/token", "/roku/rebuild_epg", "/roku/build_epg", "/roku/watch/1"]:
        assert client.get(path).status_code == 404, path


def test_channels_json_has_no_url_or_headers(server, make_hub):
    server.hub = make_hub(FakeSource("roku", ["A"]))
    rows = server.app.test_client().get("/roku/channels.json").get_json()
    assert rows[0]["id"] == "roku-1"
    assert "url" not in rows[0] and "headers" not in rows[0]


def test_combined_playlist_is_empty_but_valid_before_start(server):
    response = server.app.test_client().get("/all/playlist.m3u")
    assert response.status_code == 200
    assert response.get_data(as_text=True).strip() == "#EXTM3U"


def test_no_checker_job_when_checks_are_off(server, make_hub):
    on = [name for name, *_ in server.background_jobs(make_hub(FakeSource("roku", ["A"])))]
    off = [name for name, *_ in server.background_jobs(
        make_hub(FakeSource("roku", ["A"]), check_streams=False))]
    assert on == ["channels", "guides", "guide-sync", "checker"]
    assert off == ["channels", "guides", "guide-sync"]


def test_index_links_the_sources(server, make_hub):
    server.hub = make_hub(FakeSource("roku", ["A"]))
    body = server.app.test_client().get("/").get_data(as_text=True)
    assert "/roku/playlist.m3u" in body and "/all/playlist.m3u" in body and "/status" in body


def test_jobs_keep_their_period_whatever_a_run_takes(server, monkeypatch):
    naps = []
    clock = iter([100.0, 130.0, 200.0, 215.0])

    class Stop(Exception):
        pass

    def fake_sleep(seconds):
        naps.append(seconds)
        if len(naps) == 3:
            raise Stop

    monkeypatch.setattr(server.time, "sleep", fake_sleep)
    monkeypatch.setattr(server.time, "monotonic", lambda: next(clock))
    try:
        server.run_forever("job", lambda: None, 5, 60)
    except Stop:
        pass
    # first delay, then 60 minus the 30 second run, then 60 minus the 15 second run
    assert naps == [5, 30.0, 45.0]
