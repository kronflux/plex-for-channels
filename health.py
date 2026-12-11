"""Stream probing, health results and the background check cycle."""

import json
import os
import re
import threading
import time
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests

ProbeResult = namedtuple("ProbeResult", "result height bandwidth")

PROBE_TIMEOUT = 10
MAX_READ = 256 * 1024
SEGMENT_READ = 3000
PROBE_RETRY_SECONDS = 5
BROWSER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
REFUSED = (401, 402, 403, 451)
GONE = (404, 410)
THROTTLED = 429
# How long a source is left alone after it asks for fewer requests, and how
# many such answers end its part of a cycle.
THROTTLE_PAUSE_SECONDS = 60
THROTTLE_LIMIT = 2

STORE_VERSION = 1
PRUNE_AFTER = timedelta(days=7)
GUARD_MIN_CHECKED = 20
GUARD_MAX_DISCARDS = 2

_BANDWIDTH = re.compile(r"(?:^|,)BANDWIDTH=(\d+)")
_RESOLUTION = re.compile(r"(?:^|,)RESOLUTION=(\d+)x(\d+)")


def _failure(name):
    return ProbeResult(name, None, None)


def _header(headers, name):
    for key, value in (headers or {}).items():
        if key.lower() == name:
            return value
    return ""


def _fetch(url, headers, get, limit):
    """GET one URL and read at most limit bytes.

    Returns (verdict, data, final_url, content_type). verdict is None when the
    answer was a 2xx and data holds the bytes read, else a probe result name.
    """
    request_headers = {"User-Agent": BROWSER_AGENT}
    request_headers.update(headers or {})
    try:
        response = get(url, headers=request_headers, timeout=PROBE_TIMEOUT, stream=True)
    except (requests.RequestException, OSError, ValueError):
        return "unreachable", b"", url, ""
    try:
        status = response.status_code
        if status in REFUSED:
            return "refused", b"", url, ""
        if status in GONE:
            return "gone", b"", url, ""
        if status == THROTTLED:
            return "throttled", b"", url, ""
        if not 200 <= status < 300:
            return "unreachable", b"", url, ""
        final_url = getattr(response, "url", None) or url
        content_type = str(_header(response.headers, "content-type")).lower()
        chunks, size = [], 0
        try:
            for chunk in response.iter_content(chunk_size=min(8192, limit)):
                chunks.append(chunk)
                size += len(chunk)
                if size >= limit:
                    break
        except (requests.RequestException, OSError, ValueError):
            return "unreachable", b"", url, ""
        return None, b"".join(chunks)[:limit], final_url, content_type
    finally:
        try:
            response.close()
        except Exception:
            pass


def _variants(lines):
    """Return (bandwidth, height, uri) for every variant of a master playlist."""
    found = []
    for index, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        attrs = line.split(":", 1)[1]
        bandwidth = _BANDWIDTH.search(attrs)
        resolution = _RESOLUTION.search(attrs)
        uri = next((n.strip() for n in lines[index + 1:]
                    if n.strip() and not n.startswith("#")), None)
        if uri:
            found.append((int(bandwidth.group(1)) if bandwidth else 0,
                          int(resolution.group(2)) if resolution else None,
                          uri))
    return found


def _is_playlist(data):
    return data.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"#EXTM3U")


def probe(url, headers=None, get=requests.get):
    """Test one stream URL and return its ProbeResult. Never raises."""
    verdict, data, final_url, content_type = _fetch(url, headers, get, MAX_READ)
    if verdict:
        return _failure(verdict)
    if not _is_playlist(data):
        # Playlists are also served with audio/ content types, so the body is
        # looked at first; only other media counts as a direct stream.
        if content_type.startswith(("video/", "audio/")):
            return ProbeResult("ok", None, None)
        return _failure("not-a-stream")

    lines = data.decode("utf-8", "replace").splitlines()
    height = bandwidth = None
    if any(line.startswith("#EXT-X-STREAM-INF:") for line in lines):
        variants = _variants(lines)
        if not variants:
            return _failure("empty")
        bandwidth, height, uri = max(variants, key=lambda v: v[0])
        bandwidth = bandwidth or None
        verdict, data, final_url, _ = _fetch(urljoin(final_url, uri), headers, get, MAX_READ)
        if verdict:
            return _failure(verdict)
        if not _is_playlist(data):
            return _failure("not-a-stream")
        lines = data.decode("utf-8", "replace").splitlines()
        if any(line.startswith("#EXT-X-STREAM-INF:") for line in lines):
            return _failure("not-a-stream")

    segments = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    if not segments:
        return _failure("empty")
    verdict, data, _, _ = _fetch(urljoin(final_url, segments[-1]), headers, get, SEGMENT_READ)
    if verdict:
        return _failure(verdict)
    if not data:
        return _failure("empty")
    return ProbeResult("ok", height, bandwidth)


def check_stream(url_fn, headers, sleep=time.sleep, get=requests.get):
    """Probe a stream up to twice, 5 seconds apart. Returns (passed, last result).

    passed is None when the server asked for fewer requests: that says nothing
    about the stream, so it is neither a pass nor a failure.
    """
    result = _failure("unreachable")
    for attempt in range(2):
        if attempt:
            sleep(PROBE_RETRY_SECONDS)
        url = url_fn()
        result = probe(url, headers, get=get) if url else _failure("unreachable")
        if result.result == "ok":
            return True, result
        if result.result == "throttled":
            return None, result
    return False, result


def _iso(moment):
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text):
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


class HealthStore:
    """Check results per channel id and per source cycle, kept in one JSON file."""

    def __init__(self, path, fails_to_hide=2, log=print):
        self.path = str(path)
        self.fails_to_hide = fails_to_hide
        self.log = log
        self.streams = {}
        self.cycles = {}
        self._lock = threading.Lock()

    def load(self):
        self.streams, self.cycles = {}, {}
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            self.log(f"health file ignored: {type(exc).__name__}")
            return
        if (not isinstance(data, dict) or data.get("version") != STORE_VERSION
                or not isinstance(data.get("streams"), dict)
                or not isinstance(data.get("cycles", {}), dict)):
            self.log("health file ignored: unexpected content")
            return
        # Entries that are not objects are dropped, so a damaged file cannot break a route.
        self.streams = {key: value for key, value in data["streams"].items()
                        if isinstance(value, dict)}
        self.cycles = {key: value for key, value in data.get("cycles", {}).items()
                       if isinstance(value, dict)}

    def save(self):
        with self._lock:
            payload = {"version": STORE_VERSION, "streams": self.streams,
                       "cycles": self.cycles}
            folder = os.path.dirname(self.path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            temp = self.path + ".tmp"
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(temp, self.path)

    def get(self, channel_id):
        entry = self.streams.get(channel_id)
        return dict(entry) if entry else None

    def is_hidden(self, channel_id):
        entry = self.streams.get(channel_id)
        return bool(entry and entry.get("hidden"))

    def apply(self, channel_id, passed, result, now):
        stamp = _iso(now)
        entry = self.streams.setdefault(channel_id, {
            "fails": 0, "hidden": False, "last": None, "checked_at": None,
            "height": None, "bandwidth": None, "seen_at": stamp})
        entry["last"] = result.result
        entry["checked_at"] = stamp
        entry["seen_at"] = stamp
        if passed:
            entry["fails"] = 0
            entry["hidden"] = False
            entry["height"] = result.height
            entry["bandwidth"] = result.bandwidth
        else:
            entry["fails"] = entry.get("fails", 0) + 1
            if entry["fails"] >= self.fails_to_hide:
                entry["hidden"] = True

    def touch_seen(self, ids, now):
        stamp = _iso(now)
        for channel_id in ids:
            if channel_id in self.streams:
                self.streams[channel_id]["seen_at"] = stamp

    def prune(self, now):
        """Drop entries whose channel has not been listed for 7 days."""
        limit = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        for channel_id in list(self.streams):
            entry = self.streams[channel_id]
            seen = _parse(entry.get("seen_at") or entry.get("checked_at"))
            if seen is None or limit - seen > PRUNE_AFTER:
                del self.streams[channel_id]


def _utc_now():
    return datetime.now(timezone.utc)


class Checker:
    """Runs check cycles over sources and records the results in a store."""

    def __init__(self, store, fails_to_hide=2, check=check_stream, now=_utc_now,
                 log=print, interval_minutes=120, clock=time.monotonic, pause=time.sleep):
        self.store = store
        self.store.fails_to_hide = fails_to_hide
        self.check = check
        self.now = now
        self.log = log
        self.interval = interval_minutes * 60
        self.clock = clock
        self.pause = pause
        self._running = threading.Lock()
        self._throttles = {}

    def _check_channel(self, source, channel, deadline):
        if self.clock() >= deadline or self._throttles.get(source.name, 0) >= THROTTLE_LIMIT:
            return None
        outcome = self._check_once(source, channel)
        if outcome[0] is None:
            # Asked to slow down: wait, try this channel once more, and give up
            # on the source for this cycle when it keeps asking.
            self._throttles[source.name] = self._throttles.get(source.name, 0) + 1
            self.pause(THROTTLE_PAUSE_SECONDS)
            outcome = self._check_once(source, channel)
            if outcome[0] is None:
                self._throttles[source.name] += 1
                return None
        delay = getattr(source, "check_delay", 0)
        if delay:
            self.pause(delay)
        return outcome

    def _check_once(self, source, channel):
        def url_fn():
            try:
                url = source.stream_url(channel["id"])
            except Exception:
                url = None
            return url or channel.get("url")

        try:
            return self.check(url_fn, channel.get("headers") or {})
        except Exception:
            return False, _failure("unreachable")

    def run_source(self, source, channels):
        """Check every channel of one source and apply the outage guard."""
        deadline = self.clock() + self.interval
        self._throttles[source.name] = 0
        workers = max(1, getattr(source, "check_concurrency", 4))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(
                lambda ch: self._check_channel(source, ch, deadline), channels))
        done = [(ch, out) for ch, out in zip(channels, outcomes) if out is not None]
        checked = len(done)
        failed = sum(1 for _, (passed, _) in done if not passed)

        previous = self.store.cycles.get(source.name, {})
        streak = previous.get("streak", 0)
        bad = checked >= GUARD_MIN_CHECKED and failed * 2 > checked
        discarded = bad and streak < GUARD_MAX_DISCARDS
        moment = self.now()

        self.store.touch_seen([ch["id"] for ch in channels], moment)
        for channel, (passed, result) in done:
            if passed or not discarded:
                self.store.apply(channel["id"], passed, result, moment)
            if not passed:
                self.log(f"health: {channel['id']} {result.result}")
        summary = {"at": _iso(moment), "checked": checked, "failed": failed,
                   "discarded": discarded}
        self.store.cycles[source.name] = dict(summary, streak=streak + 1 if bad else 0)
        if discarded:
            self.log(f"health: {source.name} cycle discarded, {failed} of {checked} failed")
        if self._throttles.get(source.name, 0) >= THROTTLE_LIMIT:
            self.log(f"health: {source.name} asked for fewer requests; "
                     f"{len(channels) - checked} streams left for the next cycle")
        self.store.save()
        return summary

    def run_cycle(self, sources_with_channels):
        """Run one cycle over (source, channels) pairs; None when one is already running."""
        if not self._running.acquire(blocking=False):
            self.log("health: cycle skipped, previous cycle still running")
            return None
        try:
            summaries = {}

            def run(pair):
                source, channels = pair
                try:
                    summaries[source.name] = self.run_source(source, channels)
                except Exception as exc:
                    self.log(f"health: {source.name} cycle failed: {type(exc).__name__}")

            # Sources are checked side by side, so a slowly paced one does not hold up the rest.
            pairs = list(sources_with_channels)
            if pairs:
                with ThreadPoolExecutor(max_workers=len(pairs)) as pool:
                    list(pool.map(run, pairs))
            self.store.prune(self.now())
            self.store.save()
            return summaries
        finally:
            self._running.release()
