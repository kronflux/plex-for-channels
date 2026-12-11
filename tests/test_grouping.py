import pytest

from grouping import Grouper, normalise, schedules_match
from sources.base import make_channel

T0 = 1_800_000_000
TITLES = ["News", "Weather", "Sport", "Film", "Late Show"]


class Store:
    def __init__(self, hidden=(), records=None):
        self.hidden = set(hidden)
        self.records = records or {}

    def is_hidden(self, channel_id):
        return channel_id in self.hidden

    def get(self, channel_id):
        return self.records.get(channel_id)


def programmes(titles=TITLES, shift=0):
    return [{"start": T0 + i * 1800 + shift, "title": t}
            for i, t in enumerate(titles)]


def sched(*ids, **kw):
    return {i: {"programmes": programmes(**kw)} for i in ids}


def test_normalise_strips_accents_brackets_and_trailing_hd():
    assert normalise("Café Télé (HD)") == "cafetele"
    assert normalise("CBC News HD") == "cbcnews"
    assert normalise("CBC [East] News") == "cbcnews"
    assert normalise("Law & Order +") == "lawandorderplus"
    assert normalise("HD Movies") == "hdmovies"
    assert normalise("Sky News West") == "skynews"


def test_ac9_group_order_and_short_names():
    channels = [
        make_channel("samsung", "1", "CBC News"),
        make_channel("pluto", "2", "CBC News"),
        make_channel("roku", "3", "CBC News (HD)", logo="roku.png"),
        make_channel("roku", "4", "BBC"),
        make_channel("pluto", "5", "BBC"),
        make_channel("roku", "6", "A&E"),
        make_channel("pluto", "7", "E!"),
    ]
    schedules = sched("samsung-1", "pluto-2", "roku-3", "roku-4", "pluto-5",
                      "roku-6", "pluto-7")
    store = Store(hidden={"samsung-1"},
                  records={"roku-3": {"fails": 0, "height": 1080},
                           "pluto-2": {"fails": 0}})
    entries = Grouper().update(channels, schedules, store)
    by_id = {e["id"]: e for e in entries}
    group = by_id["all-cbcnews"]
    assert [m["id"] for m in group["members"]] == ["roku-3", "pluto-2", "samsung-1"]
    assert group["name"] == "CBC News (HD)"
    assert group["logo"] == "roku.png"
    # "BBC" is only 3 characters long, so it groups; the shorter ones never do.
    assert len(by_id["all-bbc"]["members"]) == 2
    assert "roku-6" in by_id and "pluto-7" in by_id
    assert len(by_id["roku-6"]["members"]) == 1


def test_ac9a_same_name_different_programmes_stays_separate():
    channels = [
        make_channel("roku", "1", "Classic TV", guide_id="r1"),
        make_channel("pluto", "2", "Classic TV", guide_id="p2"),
        make_channel("roku", "3", "Night Movies", guide_id="r3"),
        make_channel("pluto", "4", "Night Movies", guide_id="p4"),
    ]
    other = ["Other", "Things", "Here", "Now", "Late Show"]
    schedules = {
        "roku-1": {"programmes": programmes()},
        "pluto-2": {"programmes": programmes(other)},
        "roku-3": {"programmes": programmes()},
    }
    entries = Grouper().update(channels, schedules, Store())
    assert [e["id"] for e in entries] == ["roku-1", "pluto-2", "roku-3", "pluto-4"]
    assert [e["name"] for e in entries] == [
        "Classic TV (Roku)", "Classic TV (Pluto)",
        "Night Movies (Roku)", "Night Movies (Pluto)"]
    assert [e["guide_id"] for e in entries] == ["r1", "p2", "r3", "p4"]
    assert all(len(e["members"]) == 1 for e in entries)


def test_before_any_schedule_exists_every_channel_is_its_own_entry():
    channels = [
        make_channel("roku", "1", "CBC News"),
        make_channel("pluto", "2", "CBC News"),
        make_channel("samsung", "3", "Solo"),
    ]
    entries = Grouper().update(channels, {}, Store())
    assert [e["id"] for e in entries] == ["roku-1", "pluto-2", "samsung-3"]
    assert [e["name"] for e in entries] == [
        "CBC News (Roku)", "CBC News (Pluto)", "Solo"]


def test_ac9b_thresholds():
    base = programmes()

    def change(count):
        out = [dict(p) for p in base]
        for p in out[:count]:
            p["title"] = "Different " + p["title"]
        return out

    assert schedules_match(base, change(1)) is True
    assert schedules_match(base, change(2)) is False
    assert schedules_match(base[:2], base[:2]) is None
    assert schedules_match(base, base[:2]) is None
    # A start 2 minutes apart still matches, 3 minutes apart does not.
    assert schedules_match(base, programmes(shift=120)) is True
    assert schedules_match(base, programmes(shift=180)) is False


def test_ac9b_sticky_then_split():
    channels = [make_channel("roku", "1", "Same Name"),
                make_channel("pluto", "2", "Same Name")]
    good = sched("roku-1", "pluto-2")
    bad = {"roku-1": {"programmes": programmes()},
           "pluto-2": {"programmes": programmes(["x", "y", "z", "w", "v"])}}
    thin = {"roku-1": {"programmes": programmes()[:2]},
            "pluto-2": {"programmes": programmes()[:2]}}
    grouper = Grouper()
    assert len(grouper.update(channels, good, Store())) == 1
    assert len(grouper.update(channels, bad, Store())) == 1
    # A comparison that cannot be made changes nothing.
    assert len(grouper.update(channels, thin, Store())) == 1
    assert len(grouper.update(channels, bad, Store())) == 2
    # A match in between resets the count of misses.
    grouper = Grouper()
    grouper.update(channels, good, Store())
    grouper.update(channels, bad, Store())
    grouper.update(channels, good, Store())
    assert len(grouper.update(channels, bad, Store())) == 1
    # Once split, one match groups the pair again.
    grouper.update(channels, bad, Store())
    assert len(grouper.update(channels, good, Store())) == 1


def test_ac9b_m3u_tvg_id():
    same = [make_channel("m3u-a", "1", "One", guide_id="CBC.ca"),
            make_channel("m3u-b", "2", "One", guide_id="CBC.ca")]
    assert len(Grouper().update(same, {}, Store())) == 1
    empty = [make_channel("m3u-a", "1", "One", guide_id=""),
             make_channel("m3u-b", "2", "One", guide_id="")]
    assert len(Grouper().update(empty, {}, Store())) == 2


def test_guide_comes_from_plex_member():
    channels = [make_channel("roku", "1", "CBC News", guide_id="r1"),
                make_channel("plex", "2", "CBC News", guide_id="px", tmsid="123")]
    entries = Grouper().update(channels, sched("roku-1", "plex-2"), Store())
    assert len(entries) == 1
    assert entries[0]["guide_id"] == "px"
    assert entries[0]["guide_source"] == "plex"
    assert entries[0]["tmsid"] == "123"


def test_starts_given_as_datetimes_are_compared():
    from datetime import datetime, timedelta, timezone
    base = datetime(2027, 1, 1, tzinfo=timezone.utc)
    a = [(base + timedelta(minutes=30 * i), t) for i, t in enumerate(TITLES)]
    b = [(start + timedelta(seconds=60), t) for start, t in a]
    assert schedules_match(a, b) is True
