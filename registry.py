"""Loads the channel sources and ties them to health results, grouping and guides."""

import html
import statistics
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

import guide
from grouping import SOURCE_ORDER, Grouper
from health import BROWSER_AGENT
from sources.base import SourceError

RESERVED_NAMES = {"all", "play", "status"}
DEFAULT_SOURCES = "plex,roku,samsung,pluto,m3u"
LOAD_TIMEOUT = 45
PLAY_TIMEOUT = (3, 3)
PLAY_MAX_TESTED = 3
PLAY_MAX_SECONDS = 8
PLAY_READ = 2048
GUIDE_RESYNC_SECONDS = 60 * 60


def _utc_now():
    return datetime.now(timezone.utc)


def _iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def env_flag(value, default=True):
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() not in ("false", "0", "no", "off")


def env_int(value, default, minimum):
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return default


def build_sources(env, plex_client, log=print):
    """Create the sources named in SOURCES, in the order given."""
    from sources.m3u import M3USource, parse_m3u_urls
    from sources.plex_adapter import PlexSource
    from sources.pluto import PlutoSource
    from sources.roku import RokuSource
    from sources.samsung import SamsungSource

    wanted = []
    for name in (env.get("SOURCES") or DEFAULT_SOURCES).split(","):
        name = name.strip().lower()
        if name and name not in wanted:
            wanted.append(name)

    built = []
    for name in wanted:
        if name == "plex":
            if plex_client is not None:
                built.append(PlexSource(plex_client))
        elif name == "roku":
            built.append(RokuSource())
        elif name == "samsung":
            regions = [r.strip().lower()
                       for r in (env.get("SAMSUNG_REGION") or "us").split(",") if r.strip()]
            built.append(SamsungSource(regions or ["us"]))
        elif name == "pluto":
            built.append(PlutoSource((env.get("PLUTO_REGION") or "local").strip().lower()))
        elif name == "m3u":
            for m3u_name, url in parse_m3u_urls(env.get("M3U_URLS") or "").items():
                built.append(M3USource(m3u_name, url))
        else:
            log(f"[WARNING - SOURCES] Unknown source skipped: {name}")
    return built


def _source_rank(name):
    return (SOURCE_ORDER.index(name) if name in SOURCE_ORDER else len(SOURCE_ORDER), name)


class Registry:
    """The enabled sources and the channel list last loaded from each."""

    def __init__(self, sources, log=print, now=_utc_now):
        self.log = log
        self.now = now
        self.sources = {}
        for source in sorted(sources, key=lambda s: _source_rank(s.name)):
            if source.name in RESERVED_NAMES or source.name in self.sources:
                log(f"[WARNING - SOURCES] Source name not allowed, skipped: {source.name}")
                continue
            self.sources[source.name] = source
        self._channels = {name: [] for name in self.sources}
        self._index = {}
        self.state = {name: {"loaded_at": None, "error": None, "count": 0}
                      for name in self.sources}
        self._lock = threading.Lock()

    def _load_one(self, source):
        channels, error = None, None
        try:
            channels = source.load_channels()
        except SourceError as exc:
            error = str(exc)
        except Exception as exc:
            # Only the class name is kept: the message can hold a URL or a token.
            error = type(exc).__name__
        with self._lock:
            state = self.state[source.name]
            if channels:
                self._channels[source.name] = list(channels)
                state.update(loaded_at=_iso(self.now()), error=None, count=len(channels))
                self._index = {channel["id"]: (self.sources[name], channel)
                               for name, items in self._channels.items() for channel in items}
            else:
                # An empty or failed load keeps the list from the previous load.
                state["error"] = error or "NoChannels"
                self.log(f"[ERROR - {source.name.upper()}] Channel load failed: {state['error']}")

    def load_all(self, timeout=LOAD_TIMEOUT):
        """Load every source at once; a slow or failing source does not hold up the rest."""
        threads = [(source, threading.Thread(target=self._load_one, args=(source,), daemon=True))
                   for source in self.sources.values()]
        for _, thread in threads:
            thread.start()
        deadline = time.monotonic() + timeout
        for source, thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                with self._lock:
                    self.state[source.name]["error"] = "Timeout"
                self.log(f"[ERROR - {source.name.upper()}] Channel load timed out")

    def channels(self, name):
        with self._lock:
            return list(self._channels.get(name, []))

    def all_channels(self):
        with self._lock:
            return [channel for name in self.sources for channel in self._channels[name]]

    def find(self, channel_id):
        with self._lock:
            return self._index.get(channel_id)


def _clean(value):
    """Make a value safe inside a quoted M3U attribute."""
    return str(value).replace('"', "'").replace("\r", " ").replace("\n", " ").strip()


def render_m3u(items, base_url, numbers=True):
    """Build a playlist whose entries all point at /play/<id>."""
    lines = ["#EXTM3U", ""]
    for item in items:
        attrs = [("channel-id", item["id"]), ("tvg-id", item.get("guide_id"))]
        if numbers:
            attrs.append(("tvg-chno", item.get("number")))
        attrs += [("tvg-logo", item.get("logo")),
                  ("tvc-guide-stationid", item.get("tmsid")),
                  ("group-title", item.get("group"))]
        text = "".join(f' {key}="{_clean(value)}"' for key, value in attrs
                       if value not in (None, ""))
        name = _clean(item.get("name") or item["id"])
        lines += [f"#EXTINF:-1{text},{name}", f"{base_url}/play/{item['id']}", ""]
    return "\n".join(lines) + "\n"


def _slug_of(url_line):
    path = url_line.strip().split("?", 1)[0].rstrip("/")
    tail = path.rsplit("/", 1)[-1]
    return tail[:-len(".m3u8")] if tail.endswith(".m3u8") else tail


def filter_plex_playlist(text, hidden_slugs):
    """Remove the entries of hidden Plex streams from the generated playlist text.

    An entry is its #EXTINF line, the URL line after it and the blank line
    after that. With nothing hidden the text is returned as it was given.
    """
    if not hidden_slugs:
        return text
    lines = text.splitlines(keepends=True)
    kept = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if (line.startswith("#EXTINF") and index + 1 < len(lines)
                and _slug_of(lines[index + 1]) in hidden_slugs):
            index += 2
            if index < len(lines) and not lines[index].strip():
                index += 1
            continue
        kept.append(line)
        index += 1
    return "".join(kept)


def pick_stream(members, url_for, store, get=requests.get, clock=time.monotonic):
    """Choose the URL to play for a channel and its backups.

    A single stream is returned untested. With several, the streams that are
    not hidden are tried in order and the first that answers is returned; if
    none answers in time the first stream is returned anyway.
    """
    if not members:
        return None
    if len(members) == 1:
        return url_for(members[0])
    started = clock()
    first_url = None
    tested = 0
    for member in members:
        if store.is_hidden(member["id"]):
            continue
        if tested >= PLAY_MAX_TESTED:
            break
        remaining = PLAY_MAX_SECONDS - (clock() - started)
        if remaining <= 0:
            break
        # Connecting and reading each get half of the time left, at most 3 seconds
        limit = min(PLAY_TIMEOUT[0], remaining / 2)
        url = url_for(member)
        if not url:
            continue
        if first_url is None:
            first_url = url
        tested += 1
        headers = {"User-Agent": BROWSER_AGENT}
        headers.update(member.get("headers") or {})
        try:
            response = get(url, headers=headers, timeout=(limit, limit), stream=True)
        except (requests.RequestException, OSError, ValueError):
            continue
        try:
            if 200 <= response.status_code < 300:
                next(iter(response.iter_content(chunk_size=PLAY_READ)), b"")
                return url
        except (requests.RequestException, OSError, ValueError):
            continue
        finally:
            response.close()
    return first_url or url_for(members[0])


class HealthView:
    """Health results as the playlists use them: nothing counts as failed when checks are off."""

    def __init__(self, hub):
        self._hub = hub

    def is_hidden(self, channel_id):
        return self._hub.is_hidden(channel_id)

    def get(self, channel_id):
        record = self._hub.store.get(channel_id)
        if record and not self._hub.check_streams:
            record["fails"] = 0
            record["hidden"] = False
        return record


class Hub:
    """Everything the routes need: sources, health results, groups and guides."""

    check_interval_seconds = 2 * 60 * 60

    def __init__(self, registry, store, data_dir, check_streams=True, checker=None,
                 log=print, now=_utc_now):
        self.registry = registry
        self.store = store
        self.data_dir = Path(data_dir)
        self.check_streams = check_streams
        self.checker = checker
        self.log = log
        self.now = now
        self.view = HealthView(self)
        self.grouper = Grouper()
        self.entries = []
        self._entries_by_id = {}
        self.guides = {}
        self.clock = time.monotonic
        self._guide_stamps = {}
        self._guides_synced_at = None
        self._hinted = set()
        self._lock = threading.RLock()

    # --- health -----------------------------------------------------------

    def is_hidden(self, channel_id):
        return self.check_streams and self.store.is_hidden(channel_id)

    def hidden_slugs(self, source_name):
        """Native ids of the hidden streams of one source."""
        if not self.check_streams:
            return set()
        prefix = source_name + "-"
        return {channel["id"][len(prefix):] for channel in self.registry.channels(source_name)
                if self.store.is_hidden(channel["id"])}

    def run_cycle(self):
        """Check every stream once, then reorder the groups by the new results."""
        if not self.check_streams or self.checker is None:
            return None
        pairs = [(source, self.registry.channels(name))
                 for name, source in self.registry.sources.items()]
        summaries = self.checker.run_cycle([pair for pair in pairs if pair[1]])
        if summaries is None:
            return None
        for name in summaries:
            self._hint_region(name)
        self.regroup()
        return summaries

    def _hint_region(self, name):
        """Say once when most of a source is refused, which usually means the wrong region."""
        if name in self._hinted:
            return
        channels = self.registry.channels(name)
        refused = sum(1 for channel in channels
                      if (self.store.get(channel["id"]) or {}).get("last") == "refused")
        if channels and refused * 2 > len(channels):
            self._hinted.add(name)
            self.log(f"[WARNING - {name.upper()}] Most streams were refused. "
                     f"The region setting for this source is the likely cause.")

    # --- listing ----------------------------------------------------------

    def source_channels(self, name, include_hidden=False):
        channels = self.registry.channels(name)
        if include_hidden:
            return channels
        return [channel for channel in channels if not self.is_hidden(channel["id"])]

    def regroup(self, schedules=None):
        """Rebuild the combined list; compare schedules only when they are given."""
        with self._lock:
            entries = self.grouper.update(self.registry.all_channels(), schedules, self.view)
            self.entries = entries
            self._entries_by_id = {entry["id"]: entry for entry in entries}
        return entries

    def all_entries(self, include_hidden=False):
        with self._lock:
            entries = list(self.entries)
        if include_hidden:
            return entries
        return [entry for entry in entries
                if any(not self.is_hidden(member["id"]) for member in entry["members"])]

    def combined_items(self, include_hidden=False):
        """The combined list as playlist items.

        Guide ids carry their source's name, because two sources can use the
        same id for different channels.
        """
        items = []
        for entry in self.all_entries(include_hidden):
            item = dict(entry)
            if entry.get("guide_id"):
                item["guide_id"] = f"{entry['guide_source']}:{entry['guide_id']}"
            items.append(item)
        return items

    def members_for(self, play_id):
        """The streams behind a /play id, best first: a group's members or one channel."""
        with self._lock:
            entry = self._entries_by_id.get(play_id)
        if entry is not None and len(entry["members"]) > 1:
            return list(entry["members"])
        found = self.registry.find(play_id)
        return [found[1]] if found else []

    def stream_url(self, channel):
        source = self.registry.sources.get(channel["source"])
        url = None
        if source is not None:
            try:
                url = source.stream_url(channel["id"])
            except Exception:
                url = None
        return url or channel.get("url")

    # --- guides -----------------------------------------------------------

    def guide_path(self, name):
        return self.data_dir / name / "epg.xml"

    def read_schedules(self):
        """Programmes of the next hours for every channel that has guide data."""
        schedules = {}
        for name in self.registry.sources:
            path = self.guide_path(name)
            if not path.exists():
                continue
            try:
                by_guide_id = guide.read_schedule(path, self.now())
            except Exception as exc:
                self.log(f"[ERROR - {name.upper()}] Guide could not be read: {type(exc).__name__}")
                continue
            for channel in self.registry.channels(name):
                programmes = by_guide_id.get(channel.get("guide_id"))
                if programmes:
                    schedules[channel["id"]] = {"programmes": programmes}
        return schedules

    def refresh_guides(self):
        """Download each source's guide, then regroup and rebuild the combined guide."""
        for name, source in self.registry.sources.items():
            channels = self.registry.channels(name)
            try:
                has_guide = bool(channels and source.guide_urls())
            except Exception:
                has_guide = False
            if not has_guide:
                continue
            ok = guide.refresh_source_guide(source, channels, self.data_dir)
            self.guides[name] = ok
            if not ok:
                self.log(f"[ERROR - {name.upper()}] Guide refresh failed; the previous guide is kept")
        self._apply_guides()

    def _guide_stamps_now(self):
        stamps = {}
        for name in self.registry.sources:
            try:
                stamps[name] = self.guide_path(name).stat().st_mtime
            except OSError:
                pass
        return stamps

    def _apply_guides(self):
        """Compare schedules, regroup and rebuild the combined guide from the files on disk."""
        self._guide_stamps = self._guide_stamps_now()
        self._guides_synced_at = self.clock()
        self.regroup(self.read_schedules())
        self.rebuild_all_guide()

    def sync_guides(self):
        """Pick up guide files written by other jobs, such as the Plex guide.

        A guide that was missing is merged in as soon as it appears. A guide
        that was only rewritten is merged again at most once an hour, because
        the Plex guide is rewritten every few minutes.
        """
        stamps = self._guide_stamps_now()
        if stamps == self._guide_stamps:
            return False
        appeared = any(name not in self._guide_stamps for name in stamps)
        recent = (self._guides_synced_at is not None
                  and self.clock() - self._guides_synced_at < GUIDE_RESYNC_SECONDS)
        if recent and not appeared:
            return False
        self._apply_guides()
        return True

    def rebuild_all_guide(self):
        """Write data/all/epg.xml with the guide of every entry of the combined list."""
        with self._lock:
            entries = list(self.entries)
        parts = []
        for name in self.registry.sources:
            ids = {entry["guide_id"] for entry in entries
                   if entry.get("guide_source") == name and entry.get("guide_id")}
            if ids:
                parts.append((self.guide_path(name), ids, f"{name}:"))
        try:
            return guide.merge_guides(parts, self.guide_path("all"))
        except Exception as exc:
            self.log(f"[ERROR - ALL] Combined guide could not be written: {type(exc).__name__}")
            return 0

    # --- status -----------------------------------------------------------

    def status(self, with_channels=False):
        sources = {}
        rows = []
        for name in self.registry.sources:
            channels = self.registry.channels(name)
            hidden = unchecked = 0
            heights = []
            for channel in channels:
                record = self.store.get(channel["id"]) or {}
                is_hidden = self.is_hidden(channel["id"])
                checked = bool(record.get("checked_at"))
                hidden += is_hidden
                unchecked += not checked
                if not is_hidden and record.get("height"):
                    heights.append(record["height"])
                if with_channels:
                    rows.append({
                        "source": name, "id": channel["id"], "name": channel["name"],
                        "state": "hidden" if is_hidden else "shown" if checked else "unchecked",
                        "fails": record.get("fails", 0), "last": record.get("last"),
                        "height": record.get("height"), "bandwidth": record.get("bandwidth"),
                        "checked_at": record.get("checked_at"),
                    })
            state = self.registry.state[name]
            cycle = self.store.cycles.get(name) or {}
            sources[name] = {
                "enabled": True, "channels": len(channels), "shown": len(channels) - hidden,
                "hidden": hidden, "unchecked": unchecked,
                "loaded_at": state["loaded_at"], "error": state["error"],
                "cycle_at": cycle.get("at"), "cycle_discarded": bool(cycle.get("discarded")),
                "median_height": statistics.median(heights) if heights else None,
                "guide": self.guides.get(name),
            }
        data = {"check_streams": self.check_streams, "entries": len(self.entries),
                "sources": sources}
        if with_channels:
            data["channels"] = rows
        return data

    def status_html(self):
        columns = ["channels", "shown", "hidden", "unchecked", "median_height", "loaded_at",
                   "error", "cycle_at", "cycle_discarded", "guide"]
        head = "".join(f"<th>{html.escape(column)}</th>" for column in ["source"] + columns)
        body = ""
        for name, row in self.status()["sources"].items():
            cells = "".join(f"<td>{html.escape('' if row[c] is None else str(row[c]))}</td>"
                            for c in columns)
            body += f"<tr><td>{html.escape(name)}</td>{cells}</tr>"
        table = (f"<table class='table is-striped'><thead><tr>{head}</tr></thead>"
                 f"<tbody>{body}</tbody></table>")
        hidden = [row for row in self.status(with_channels=True)["channels"]
                  if row["state"] == "hidden"]
        if not hidden:
            return table
        items = "".join(
            f"<tr><td>{html.escape(row['source'])}</td><td>{html.escape(str(row['name']))}</td>"
            f"<td>{html.escape(str(row['last']))}</td><td>{row['fails']}</td></tr>"
            for row in hidden)
        return (f"{table}<h2 class='title is-5'>Hidden channels</h2>"
                f"<table class='table is-striped'><thead><tr><th>source</th><th>name</th>"
                f"<th>last result</th><th>failed checks</th></tr></thead><tbody>{items}</tbody></table>")
