"""Group identical channels from different sources into one entry.

Two channels are the same channel only when their normalised names are equal
and their programme schedules match. A name alone never groups them.
"""

import re
import unicodedata
from itertools import combinations

SOURCE_ORDER = ["plex", "roku", "samsung", "pluto"]

MIN_NAME_LENGTH = 3
MIN_PROGRAMMES = 3
MATCH_RATIO = 0.8
START_TOLERANCE_SECONDS = 120
MISSES_TO_SPLIT = 2

_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_SUFFIX_WORDS = {"hd", "fhd", "uhd", "4k", "sd", "east", "west"}


def normalise(name):
    """Reduce a channel or programme name to lower-case letters and digits."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _BRACKETS.sub(" ", text.lower())
    text = text.replace("&", " and ").replace("+", " plus ")
    words = text.split()
    if words and words[-1] in _SUFFIX_WORDS:
        words.pop()
    return re.sub(r"[^a-z0-9]", "", "".join(words))


def _start(programme):
    """Start of a programme in epoch seconds, from a number or a datetime."""
    value = programme.get("start") if isinstance(programme, dict) else programme[0]
    return value.timestamp() if hasattr(value, "timestamp") else value


def _title(programme):
    if isinstance(programme, dict):
        return programme.get("title")
    return programme[1]


def schedules_match(a, b):
    """Compare two lists of programmes (start in epoch seconds, title).

    Returns True or False, or None when either list has fewer than three
    programmes and no comparison can be made.
    """
    if len(a) < MIN_PROGRAMMES or len(b) < MIN_PROGRAMMES:
        return None
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    others = [(_start(p), normalise(_title(p))) for p in longer]
    matched = 0
    for programme in shorter:
        start, title = _start(programme), normalise(_title(programme))
        if any(t == title and abs(s - start) <= START_TOLERANCE_SECONDS
               for s, t in others):
            matched += 1
    return matched >= MATCH_RATIO * len(shorter)


def _source_rank(source):
    if source in SOURCE_ORDER:
        return (SOURCE_ORDER.index(source), "")
    return (len(SOURCE_ORDER), source)


def _is_m3u(channel):
    return channel["source"].startswith("m3u")


class Grouper:
    """Keeps the state of every compared pair between guide refreshes."""

    def __init__(self):
        self.pairs = {}

    def _compare(self, first, second, schedules):
        if (_is_m3u(first) and _is_m3u(second) and first.get("guide_id")
                and first.get("guide_id") == second.get("guide_id")):
            return True
        a = (schedules.get(first["id"]) or {}).get("programmes") or []
        b = (schedules.get(second["id"]) or {}).get("programmes") or []
        return schedules_match(a, b)

    def _record(self, key, result):
        state = self.pairs.setdefault(key, {"grouped": False, "misses": 0})
        if result is None:
            return
        if result:
            state["grouped"] = True
            state["misses"] = 0
        elif state["grouped"]:
            state["misses"] += 1
            if state["misses"] >= MISSES_TO_SPLIT:
                state["grouped"] = False
                state["misses"] = 0

    def _is_grouped(self, first, second):
        state = self.pairs.get(frozenset((first["id"], second["id"])))
        return bool(state and state["grouped"])

    def update(self, channels, schedules, store):
        """Compare candidate pairs and return the entries of the combined list.

        schedules maps a channel id to {"programmes": [...]}. Pass None to
        rebuild the entries from the pair states already held, without
        running a new comparison.
        """
        by_name = {}
        for channel in channels:
            key = normalise(channel["name"])
            if len(key) >= MIN_NAME_LENGTH:
                by_name.setdefault(key, []).append(channel)

        live = {channel["id"] for channel in channels}
        self.pairs = {k: v for k, v in self.pairs.items() if k <= live}
        for members in by_name.values() if schedules is not None else ():
            for first, second in combinations(members, 2):
                self._record(frozenset((first["id"], second["id"])),
                             self._compare(first, second, schedules))

        groups = []
        for channel in channels:
            key = normalise(channel["name"])
            for group in groups:
                if (group["key"] == key and len(key) >= MIN_NAME_LENGTH
                        and self._is_grouped(group["members"][0], channel)):
                    group["members"].append(channel)
                    break
            else:
                groups.append({"key": key, "members": [channel]})

        name_counts = {}
        for group in groups:
            if group["key"]:
                name_counts[group["key"]] = name_counts.get(group["key"], 0) + 1

        entries = []
        used_ids = set()
        for group in groups:
            members = self._order(group["members"], store)
            first = members[0]
            if len(members) > 1:
                entry_id = base_id = "all-" + group["key"]
                n = 1
                while entry_id in used_ids:
                    n += 1
                    entry_id = f"{base_id}-{n}"
                name = first["name"]
            else:
                entry_id = first["id"]
                name = first["name"]
                if group["key"] and name_counts[group["key"]] > 1:
                    name = f"{name} ({first['source'].capitalize()})"
            used_ids.add(entry_id)
            guide = next((m for m in members
                          if m["source"] == "plex" and m.get("guide_id")), None)
            if guide is None:
                guide = next((m for m in members if m.get("guide_id")), None)
            plex = next((m for m in members
                         if m["source"] == "plex" and m.get("tmsid")), None)
            entries.append({
                "id": entry_id,
                "name": name,
                "members": members,
                "guide_id": guide["guide_id"] if guide else None,
                "guide_source": guide["source"] if guide else None,
                "tmsid": plex["tmsid"] if plex else None,
                "logo": first.get("logo"),
                "group": first.get("group"),
                "number": first.get("number"),
            })
        return entries

    def _order(self, members, store):
        def key(channel):
            record = store.get(channel["id"]) or {}
            return (
                bool(store.is_hidden(channel["id"])),
                record.get("fails") or 0,
                -(record.get("height") or 0),
                -(record.get("bandwidth") or 0),
                _source_rank(channel["source"]),
            )
        return sorted(members, key=key)
