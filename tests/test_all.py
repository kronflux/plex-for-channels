from datetime import datetime, timedelta, timezone

from tests.conftest import FakeResponse, FakeSource, hide, passed

TITLES = ["News", "Weather", "Sport", "Film", "Late Show"]


def schedule_for(hub, mapping, shift_titles=()):
    """Build schedules: channel id -> titles list."""
    base = datetime(2027, 1, 1, tzinfo=timezone.utc)
    return {channel_id: {"programmes": [(base + timedelta(minutes=30 * i), title)
                                        for i, title in enumerate(titles)]}
            for channel_id, titles in mapping.items()}


def test_identical_channels_give_one_entry_with_backups(server, make_hub):
    hub = make_hub(FakeSource("roku", ["CBC News (HD)"]), FakeSource("pluto", ["CBC News"]))
    passed(hub.store, "roku-1", height=1080)
    passed(hub.store, "pluto-1", height=None, bandwidth=None)
    hub.regroup(schedule_for(hub, {"roku-1": TITLES, "pluto-1": TITLES}))
    server.hub = hub
    body = server.app.test_client().get("/all/playlist.m3u").get_data(as_text=True)
    assert body.count("#EXTINF") == 1
    assert "/play/all-cbcnews" in body
    assert [m["id"] for m in hub.members_for("all-cbcnews")] == ["roku-1", "pluto-1"]


def test_different_schedules_give_two_labelled_entries(server, make_hub):
    hub = make_hub(FakeSource("roku", ["Classic TV"]), FakeSource("pluto", ["Classic TV"]))
    hub.regroup(schedule_for(hub, {"roku-1": TITLES, "pluto-1": ["a", "b", "c", "d", "News"]}))
    server.hub = hub
    body = server.app.test_client().get("/all/playlist.m3u").get_data(as_text=True)
    assert body.count("#EXTINF") == 2
    assert ",Classic TV (Roku)" in body and ",Classic TV (Pluto)" in body
    assert "/play/roku-1" in body and "/play/pluto-1" in body
    assert len(hub.members_for("roku-1")) == 1 and len(hub.members_for("pluto-1")) == 1


def test_before_any_comparison_every_channel_is_listed(server, make_hub):
    server.hub = make_hub(FakeSource("roku", ["CBC News"]), FakeSource("pluto", ["CBC News"]))
    body = server.app.test_client().get("/all/playlist.m3u").get_data(as_text=True)
    assert body.count("#EXTINF") == 2


def test_a_group_with_every_stream_hidden_is_absent(server, make_hub):
    hub = make_hub(FakeSource("roku", ["CBC News", "Other"]), FakeSource("pluto", ["CBC News"]))
    hub.regroup(schedule_for(hub, {"roku-1": TITLES, "pluto-1": TITLES}))
    hide(hub.store, "roku-1")
    hide(hub.store, "pluto-1")
    server.hub = hub
    client = server.app.test_client()
    assert client.get("/all/playlist.m3u").get_data(as_text=True).count("#EXTINF") == 1
    assert client.get("/all/playlist.m3u?health=all").get_data(as_text=True).count("#EXTINF") == 2


def test_a_cycle_reorders_without_a_new_comparison(make_hub):
    hub = make_hub(FakeSource("roku", ["CBC News"]), FakeSource("pluto", ["CBC News"]))
    hub.regroup(schedule_for(hub, {"roku-1": TITLES, "pluto-1": TITLES}))
    hide(hub.store, "roku-1")
    hub.regroup()
    hub.regroup()
    assert [m["id"] for m in hub.members_for("all-cbcnews")] == ["pluto-1", "roku-1"]


def test_checks_off_hides_nothing(server, make_hub):
    hub = make_hub(FakeSource("roku", ["A", "B"]), check_streams=False)
    hide(hub.store, "roku-1")
    server.hub = hub
    client = server.app.test_client()
    assert client.get("/all/playlist.m3u").get_data(as_text=True).count("#EXTINF") == 2
    assert client.get("/roku/playlist.m3u").get_data(as_text=True).count("#EXTINF") == 2


def guide_xml(prefix, count=3):
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    parts = ['<?xml version="1.0" encoding="UTF-8"?><tv>']
    for index in range(1, count + 1):
        parts.append(f'<channel id="g{index}"><display-name>{prefix} {index}</display-name></channel>')
    for index in range(1, count + 1):
        for slot, title in enumerate(TITLES):
            start = (now + timedelta(minutes=30 * (slot + 1))).strftime("%Y%m%d%H%M%S +0000")
            parts.append(f'<programme start="{start}" channel="g{index}"><title>{prefix}{index} {title}</title></programme>')
    parts.append("</tv>")
    return "".join(parts).encode()


def test_guides_are_refreshed_merged_and_served(server, make_hub, monkeypatch):
    import guide
    roku = FakeSource("roku", ["Classic TV", "Night Movies"], guides=["https://guide.test/roku.xml"])
    pluto = FakeSource("pluto", ["Classic TV"], guides=["https://guide.test/pluto.xml"])
    hub = make_hub(roku, pluto)
    bodies = {"https://guide.test/roku.xml": guide_xml("R"), "https://guide.test/pluto.xml": guide_xml("P")}
    monkeypatch.setattr(guide, "http_get", lambda url, **kw: FakeResponse(200, bodies[url]))
    monkeypatch.setattr(guide.refresh_source_guide, "__defaults__", (guide.http_get,))
    hub.refresh_guides()
    server.hub = hub
    client = server.app.test_client()
    assert hub.guides == {"roku": True, "pluto": True}
    playlist = client.get("/all/playlist.m3u").get_data(as_text=True)
    assert playlist.count("#EXTINF") == 3
    assert 'tvg-id="roku:g1"' in playlist and 'tvg-id="pluto:g1"' in playlist
    roku_guide = client.get("/roku/epg.xml").get_data(as_text=True)
    assert roku_guide.count("<channel ") == 2
    merged = (hub.data_dir / "all" / "epg.xml").read_text(encoding="utf-8")
    assert merged.count("<channel ") == 3
    assert "R1 News" in merged and "P1 News" in merged and "R2 News" in merged
    assert '<channel id="roku:g1">' in merged and '<channel id="pluto:g1">' in merged
    assert 'channel="pluto:g1"' in merged
    assert client.get("/all/epg.xml").status_code == 200


def test_checks_off_ignores_hidden_flags_left_in_the_store(server, make_hub):
    from registry import pick_stream
    hub = make_hub(FakeSource("roku", ["CBC News"]), FakeSource("pluto", ["CBC News"]), check_streams=False)
    hide(hub.store, "roku-1")
    hub.regroup(schedule_for(hub, {"roku-1": TITLES, "pluto-1": TITLES}))
    members = hub.members_for("all-cbcnews")
    assert [m["id"] for m in members] == ["roku-1", "pluto-1"]
    asked = []

    def get(url, **kwargs):
        asked.append(url)
        return FakeResponse(200, b"#EXTM3U")

    assert pick_stream(members, hub.stream_url, hub.view, get=get) == "https://roku.test/roku-1.m3u8"
    assert asked == ["https://roku.test/roku-1.m3u8"]


def test_a_guide_that_appears_later_is_merged_in(make_hub):
    plex = FakeSource("plex", ["Plex One"])
    roku = FakeSource("roku", ["Roku One"])
    hub = make_hub(plex, roku)
    (hub.data_dir / "roku").mkdir(parents=True)
    (hub.data_dir / "roku" / "epg.xml").write_bytes(guide_xml("R", 1))
    assert hub.sync_guides() is True
    merged = hub.data_dir / "all" / "epg.xml"
    assert 'id="roku:g1"' in merged.read_text(encoding="utf-8")
    assert "plex:g1" not in merged.read_text(encoding="utf-8")
    assert hub.sync_guides() is False

    # The Plex guide is written by its own job, some time after the first merge
    (hub.data_dir / "plex").mkdir(parents=True)
    (hub.data_dir / "plex" / "epg.xml").write_bytes(guide_xml("P", 1))
    assert hub.sync_guides() is True
    assert 'id="plex:g1"' in merged.read_text(encoding="utf-8")


def test_a_rewritten_guide_is_merged_again_only_after_an_hour(make_hub):
    import os
    clock = [1000.0]
    hub = make_hub(FakeSource("plex", ["Plex One"]))
    hub.clock = lambda: clock[0]
    path = hub.data_dir / "plex" / "epg.xml"
    path.parent.mkdir(parents=True)
    path.write_bytes(guide_xml("P", 1))
    assert hub.sync_guides() is True
    os.utime(path, (5000, 5000))
    clock[0] += 600
    assert hub.sync_guides() is False
    clock[0] += 3600
    assert hub.sync_guides() is True
