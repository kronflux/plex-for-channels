from tests.conftest import FakeSource, hide, passed


def test_status_reports_sources_and_channels(server, make_hub):
    hub = make_hub(FakeSource("roku", ["<b>x</b>", "B", "C"]))
    hide(hub.store, "roku-1")
    passed(hub.store, "roku-2", height=1080)
    hub.store.cycles["roku"] = {"at": "2026-12-11T00:00:00Z", "checked": 3, "failed": 1,
                                "discarded": False, "streak": 0}
    server.hub = hub
    client = server.app.test_client()
    data = client.get("/status.json?channels=1").get_json()
    roku = data["sources"]["roku"]
    assert (roku["channels"], roku["shown"], roku["hidden"], roku["unchecked"]) == (3, 2, 1, 1)
    assert roku["cycle_discarded"] is False and roku["cycle_at"] == "2026-12-11T00:00:00Z"
    assert roku["median_height"] == 1080
    states = {row["id"]: row["state"] for row in data["channels"]}
    assert states == {"roku-1": "hidden", "roku-2": "shown", "roku-3": "unchecked"}
    assert "channels" not in client.get("/status.json").get_json()
    page = client.get("/status").get_data(as_text=True)
    assert "&lt;b&gt;x&lt;/b&gt;" in page and "<b>x</b>" not in page


def test_status_holds_no_stream_url(server, make_hub):
    server.hub = make_hub(FakeSource("roku", ["A"], urls={"roku-1": "https://cdn.test/live.m3u8?jwt=SECRET123"}))
    client = server.app.test_client()
    text = client.get("/status.json?channels=1").get_data(as_text=True) + client.get("/status").get_data(as_text=True)
    assert "SECRET123" not in text and "cdn.test" not in text


def test_median_height_ignores_hidden_and_unknown(make_hub):
    hub = make_hub(FakeSource("roku", ["A", "B", "C", "D"]))
    passed(hub.store, "roku-1", height=720)
    passed(hub.store, "roku-2", height=1080)
    passed(hub.store, "roku-3", height=None)
    hide(hub.store, "roku-4")
    hub.store.streams["roku-4"]["height"] = 2160
    assert hub.status()["sources"]["roku"]["median_height"] == 900
