"""Generic M3U playlist sources."""

import hashlib
import logging
import re

from sources.base import Source, SourceError, make_channel, http_get

log = logging.getLogger(__name__)

_NAME = re.compile(r"[a-z0-9]+")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)
_ATTR = re.compile(r'([A-Za-z0-9_-]+)="([^"]*)"')
_OPT_HEADERS = {"http-user-agent": "User-Agent", "http-referrer": "Referer"}


def parse_m3u_urls(value):
    """Parse "name=url|name=url" into {name: url}, skipping bad pairs."""
    result = {}
    for index, pair in enumerate((value or "").split("|"), start=1):
        if not pair.strip():
            continue
        name, sep, url = pair.strip().partition("=")
        if not sep or not _NAME.fullmatch(name) or not url:
            log.warning("M3U_URLS pair %d skipped: needs name=url with a name of [a-z0-9]+", index)
            continue
        result[name] = url
    return result


def _parse_extinf(line):
    head, _, name = line.rpartition(",")
    attrs = {key.lower(): val for key, val in _ATTR.findall(head or line)}
    return attrs, name.strip()


def parse_m3u(text):
    """Return one dict per entry that has an #EXTINF line and a stream URL."""
    entries = []
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("#EXTINF"):
            attrs, name = _parse_extinf(line)
            current = {
                "name": name,
                "url": None,
                "logo": attrs.get("tvg-logo") or None,
                "group": attrs.get("group-title") or None,
                "number": attrs.get("tvg-chno") or None,
                "guide_id": attrs.get("tvg-id") or None,
                "headers": {},
            }
        elif line.upper().startswith("#EXTVLCOPT:"):
            if current is not None:
                key, _, val = line[len("#EXTVLCOPT:"):].partition("=")
                header = _OPT_HEADERS.get(key.strip().lower())
                if header and val:
                    current["headers"][header] = val.strip()
        elif line.startswith("#"):
            continue
        elif current is not None and _SCHEME.match(line):
            current["url"] = line
            entries.append(current)
            current = None
    return entries


def _channel_number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class M3USource(Source):
    """A channel list read from one configured M3U URL."""

    def __init__(self, name, url):
        self.name = f"m3u-{name}"
        self._url = url
        self._streams = {}

    def load_channels(self):
        response = http_get(self._url)
        try:
            entries = parse_m3u(response.text)
        except Exception:
            raise SourceError("ParseError") from None
        channels = []
        streams = {}
        for entry in entries:
            digest = hashlib.sha1(entry["url"].encode("utf-8")).hexdigest()[:12]
            channel = make_channel(
                self.name, digest, entry["name"], logo=entry["logo"],
                group=entry["group"], number=_channel_number(entry["number"]),
                guide_id=entry["guide_id"], headers=entry["headers"], url=entry["url"])
            if channel["id"] in streams:
                continue
            streams[channel["id"]] = entry["url"]
            channels.append(channel)
        self._streams = streams
        return channels

    def stream_url(self, channel_id):
        return self._streams.get(channel_id)

    def guide_urls(self):
        return []
