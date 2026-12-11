import threading
from datetime import datetime, timedelta, timezone

from health import Checker, HealthStore, ProbeResult
from sources.base import make_channel

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
OK = ProbeResult("ok", 1080, 5000000)


class FakeSource:
    name = "fake"
    check_concurrency = 4

    def stream_url(self, channel_id):
        return f"http://example.test/{channel_id}?jwt=SECRET123&X-Plex-Token=SECRET123"


def channels(count=30):
    return [make_channel("fake", f"c{n}", f"Channel {n}") for n in range(count)]


def make_check(bad):
    """A check that fails with the given result for channels listed in bad (id to result)."""
    def check(url_fn, headers):
        url = url_fn()
        for channel_id, name in bad.items():
            if f"/{channel_id}?" in url:
                return False, ProbeResult(name, None, None)
        return True, OK
    return check


def make_checker(tmp_path, bad, logs=None, clock=None):
    store = HealthStore(tmp_path / "health.json")
    store.load()
    current = clock or [T0]
    checker = Checker(store, check=make_check(bad), now=lambda: current[0],
                      log=(logs.append if logs is not None else print))
    return store, checker, current


def test_hidden_after_second_failed_cycle_and_back_after_a_pass(tmp_path):
    bad = {"fake-c3": "gone"}
    store, checker, _ = make_checker(tmp_path, bad)
    chans = channels()
    checker.run_source(FakeSource(), chans)
    assert not store.is_hidden("fake-c3")
    checker.run_source(FakeSource(), chans)
    assert store.is_hidden("fake-c3")
    assert not any(store.is_hidden(c["id"]) for c in chans if c["id"] != "fake-c3")
    bad.clear()
    checker.run_source(FakeSource(), chans)
    assert not store.is_hidden("fake-c3")
    assert store.get("fake-c3")["fails"] == 0


def test_outage_guard_discards_two_cycles_then_accepts(tmp_path):
    bad = {f"fake-c{n}": "unreachable" for n in range(20)}
    store, checker, clock = make_checker(tmp_path, bad)
    chans = channels()
    for cycle in (1, 2):
        clock[0] = T0 + timedelta(hours=cycle)
        summary = checker.run_source(FakeSource(), chans)
        assert summary["discarded"] is True
        assert summary["checked"] == 30 and summary["failed"] == 20
        assert not any(store.is_hidden(c["id"]) for c in chans)
        assert store.get("fake-c0") is None
        assert store.get("fake-c25")["checked_at"] == clock[0].strftime("%Y-%m-%dT%H:%M:%SZ")
    assert "unreachable" not in (tmp_path / "health.json").read_text()
    clock[0] = T0 + timedelta(hours=3)
    assert checker.run_source(FakeSource(), chans)["discarded"] is False
    assert not store.is_hidden("fake-c0")
    clock[0] = T0 + timedelta(hours=4)
    assert checker.run_source(FakeSource(), chans)["discarded"] is False
    assert all(store.is_hidden(f"fake-c{n}") for n in range(20))
    assert not store.is_hidden("fake-c25")


def test_hidden_state_survives_reload(tmp_path):
    store, checker, _ = make_checker(tmp_path, {"fake-c1": "gone"})
    checker.run_source(FakeSource(), channels(5))
    checker.run_source(FakeSource(), channels(5))
    again = HealthStore(tmp_path / "health.json")
    again.load()
    assert again.is_hidden("fake-c1")
    assert not again.is_hidden("fake-c2")


def test_truncated_file_gives_empty_state_and_one_log_line(tmp_path):
    path = tmp_path / "health.json"
    path.write_text('{"version": 1, "streams": {"a": ')
    logs = []
    store = HealthStore(path, log=logs.append)
    store.load()
    assert store.streams == {} and store.cycles == {}
    assert len(logs) == 1


def test_no_token_in_output_or_file(tmp_path, capsys):
    store, checker, _ = make_checker(tmp_path, {"fake-c2": "refused"})
    checker.run_source(FakeSource(), channels(5))
    printed = capsys.readouterr().out
    assert "fake-c2 refused" in printed
    assert "SECRET123" not in printed
    assert "SECRET123" not in (tmp_path / "health.json").read_text()


def test_second_run_cycle_while_one_runs_is_skipped(tmp_path):
    started, release = threading.Event(), threading.Event()

    def slow_check(url_fn, headers):
        started.set()
        release.wait(5)
        return True, OK

    store = HealthStore(tmp_path / "health.json")
    logs = []
    checker = Checker(store, check=slow_check, now=lambda: T0, log=logs.append)
    first = threading.Thread(
        target=checker.run_cycle, args=([(FakeSource(), channels(2))],))
    first.start()
    assert started.wait(5)
    assert checker.run_cycle([(FakeSource(), channels(2))]) is None
    release.set()
    first.join(5)
    assert store.get("fake-c0") is not None


def test_prune_removes_an_entry_unseen_for_eight_days(tmp_path):
    store = HealthStore(tmp_path / "health.json")
    store.apply("fake-old", True, OK, T0)
    store.apply("fake-new", True, OK, T0)
    store.touch_seen(["fake-new"], T0 + timedelta(days=7, hours=12))
    store.prune(T0 + timedelta(days=8))
    assert store.get("fake-old") is None
    assert store.get("fake-new") is not None


class PacedSource:
    name = "plex"
    check_concurrency = 1
    check_delay = 3

    def stream_url(self, channel_id):
        return f"https://plex.test/{channel_id}"


def test_throttled_checks_change_nothing_and_end_the_source_early(tmp_path):
    from health import Checker, HealthStore, ProbeResult
    channels = [{"id": f"plex-{n}", "headers": {}, "url": None} for n in range(6)]
    answers = {"plex-0": [(True, ProbeResult("ok", 1080, 5000000))],
               "plex-1": [(None, ProbeResult("throttled", None, None)), (True, ProbeResult("ok", 720, 2000000))],
               "plex-2": [(None, ProbeResult("throttled", None, None)), (None, ProbeResult("throttled", None, None))]}
    asked = []

    def check(url_fn, headers):
        channel_id = url_fn().rsplit("/", 1)[-1]
        asked.append(channel_id)
        return answers[channel_id].pop(0)

    naps = []
    lines = []
    store = HealthStore(tmp_path / "health.json", log=lines.append)
    checker = Checker(store, check=check, log=lines.append, pause=naps.append)
    summary = checker.run_source(PacedSource(), channels)

    assert asked == ["plex-0", "plex-1", "plex-1", "plex-2", "plex-2"]
    assert summary["checked"] == 2 and summary["failed"] == 0
    assert store.get("plex-1")["height"] == 720
    assert store.get("plex-2") is None and store.get("plex-5") is None
    # One pause after each check, and one 60 second wait before each retry
    assert naps == [3, 60, 3, 60]
    assert any("fewer requests" in line and "4 streams" in line for line in lines)

    # The next cycle starts with a clean count
    answers.update({f"plex-{n}": [(True, ProbeResult("ok", None, None))] for n in range(6)})
    assert checker.run_source(PacedSource(), channels)["checked"] == 6


def test_plex_checks_are_paced():
    from sources.plex_adapter import PlexSource
    assert PlexSource.check_concurrency == 1 and PlexSource.check_delay == 3


def test_sources_are_checked_side_by_side(tmp_path):
    import threading
    from health import Checker, HealthStore, ProbeResult
    both_started = threading.Barrier(2, timeout=5)

    class Named:
        check_concurrency = 1

        def __init__(self, name):
            self.name = name

        def stream_url(self, channel_id):
            return f"https://{self.name}.test/{channel_id}"

    def check(url_fn, headers):
        # Passes only if the other source is being checked at the same moment
        both_started.wait()
        return True, ProbeResult("ok", None, None)

    store = HealthStore(tmp_path / "health.json", log=lambda *a: None)
    checker = Checker(store, check=check, log=lambda *a: None)
    pairs = [(Named(n), [{"id": f"{n}-1", "headers": {}, "url": None}]) for n in ("plex", "roku")]
    summaries = checker.run_cycle(pairs)
    assert summaries == {"plex": summaries["plex"], "roku": summaries["roku"]}
    assert store.get("plex-1")["last"] == "ok" and store.get("roku-1")["last"] == "ok"


def test_a_health_file_with_odd_entries_is_read_without_error(tmp_path):
    import json
    from health import HealthStore
    path = tmp_path / "health.json"
    path.write_text(json.dumps({"version": 1, "cycles": {"roku": "x"},
                                "streams": {"roku-1": "broken", "roku-2": {"fails": 2, "hidden": True}}}))
    store = HealthStore(path, log=lambda *a: None)
    store.load()
    assert store.is_hidden("roku-1") is False and store.get("roku-1") is None
    assert store.is_hidden("roku-2") is True
    assert store.cycles == {}
