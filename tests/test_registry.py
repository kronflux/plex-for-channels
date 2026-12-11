from registry import Registry, build_sources
from sources.base import SourceError
from tests.conftest import FakeSource


def quiet(*args):
    pass


def test_one_failing_source_does_not_stop_the_others():
    roku = FakeSource("roku", error=SourceError("ConnectionError"))
    samsung = FakeSource("samsung", ["A", "B"])
    registry = Registry([roku, samsung], log=quiet)
    registry.load_all(timeout=5)
    assert registry.state["roku"]["error"] == "ConnectionError"
    assert registry.state["roku"]["count"] == 0
    assert [c["name"] for c in registry.channels("samsung")] == ["A", "B"]
    assert registry.state["samsung"]["error"] is None


def test_an_empty_refresh_keeps_the_previous_list():
    source = FakeSource("roku", ["A", "B"])
    registry = Registry([source], log=quiet)
    registry.load_all(timeout=5)
    source.items = []
    registry.load_all(timeout=5)
    assert len(registry.channels("roku")) == 2
    assert registry.state["roku"]["error"] == "NoChannels"
    assert registry.find("roku-1")[1]["name"] == "A"


def test_a_failed_refresh_keeps_the_previous_list():
    source = FakeSource("roku", ["A"])
    registry = Registry([source], log=quiet)
    registry.load_all(timeout=5)
    source.error = RuntimeError("https://feed.test/?token=SECRET123")
    registry.load_all(timeout=5)
    assert len(registry.channels("roku")) == 1
    assert registry.state["roku"]["error"] == "RuntimeError"


def test_unknown_source_name_is_logged_and_skipped():
    lines = []
    sources = build_sources({"SOURCES": "roku,nosuch"}, None, log=lines.append)
    assert [s.name for s in sources] == ["roku"]
    assert any("nosuch" in line for line in lines)


def test_m3u_in_sources_enables_every_configured_list():
    env = {"SOURCES": "m3u", "M3U_URLS": "one=https://a.test/x.m3u|two=https://b.test/y.m3u"}
    assert [s.name for s in build_sources(env, None, log=quiet)] == ["m3u-one", "m3u-two"]


def test_defaults_enable_the_built_in_sources_and_samsung_us():
    sources = build_sources({}, object(), log=quiet)
    assert [s.name for s in sources] == ["plex", "roku", "samsung", "pluto"]
    assert sources[2].regions == ["us"]


def test_reserved_names_are_rejected():
    registry = Registry([FakeSource("all", ["A"]), FakeSource("roku", ["B"])], log=quiet)
    assert list(registry.sources) == ["roku"]
