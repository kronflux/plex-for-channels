from tests.conftest import PLEX_PLAYLIST, FakeSource, hide


def test_plex_playlist_is_unchanged_when_nothing_is_hidden(server, make_hub):
    server.hub = make_hub(FakeSource("plex", ["One", "Two", "Three"]))
    body = server.app.test_client().get("/plex/playlist.m3u").get_data(as_text=True)
    assert body == PLEX_PLAYLIST


def test_plex_playlist_is_unchanged_before_the_sources_start(server):
    assert server.hub is None
    body = server.app.test_client().get("/plex/playlist.m3u").get_data(as_text=True)
    assert body == PLEX_PLAYLIST


def test_a_hidden_plex_stream_loses_its_three_lines(server):
    from registry import filter_plex_playlist
    expected = PLEX_PLAYLIST.replace(
        '#EXTINF:-1 channel-id="plex-two" tvg-id="id2",Two\nhttp://localhost/stream/two\n\n', "")
    assert filter_plex_playlist(PLEX_PLAYLIST, {"two"}) == expected
    assert filter_plex_playlist(PLEX_PLAYLIST, {"one"}).count("#EXTINF") == 2
    assert "hls/one.m3u8" not in filter_plex_playlist(PLEX_PLAYLIST, {"one"})


def test_hidden_plex_stream_is_filtered_by_the_route(server, make_hub):
    plex = FakeSource("plex", ["One", "Two", "Three"])
    for item, slug in zip(plex.items, ["one", "two", "three"]):
        item["id"] = f"plex-{slug}"
    hub = make_hub(plex)
    hide(hub.store, "plex-two")
    server.hub = hub
    client = server.app.test_client()
    body = client.get("/plex/playlist.m3u").get_data(as_text=True)
    assert "stream/two" not in body and body.count("#EXTINF") == 2
    assert client.get("/plex/playlist.m3u?health=all").get_data(as_text=True) == PLEX_PLAYLIST
