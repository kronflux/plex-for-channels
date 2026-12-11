"""Roku channels from the i.mjh.nz feed."""

from .base import Source, SourceError, make_channel
from .mjh import native_id_of, read_feed, stream_for

FEED_URL = "https://i.mjh.nz/Roku/.channels.json"
GUIDE_URL = "https://i.mjh.nz/Roku/all.xml.gz"
DEFAULT_SLUG = "rok-{id}.m3u8"


class RokuSource(Source):
    name = "roku"

    def __init__(self):
        self._urls = {}

    def load_channels(self):
        feed = read_feed(FEED_URL)
        entries = feed.get("channels")
        if not isinstance(entries, dict):
            raise SourceError("ParseError")
        headers = feed.get("headers") or {}
        feed_slug = feed.get("slug") or DEFAULT_SLUG
        channels = []
        urls = {}
        for native_id, info in entries.items():
            if not isinstance(info, dict) or info.get("license_url"):
                continue
            url = stream_for(info.get("slug") or feed_slug, native_id)
            urls[native_id] = url
            channels.append(make_channel(
                self.name, native_id, info.get("name") or native_id,
                logo=info.get("logo"), group=info.get("group"),
                number=info.get("chno"), guide_id=native_id,
                headers=headers, url=url,
            ))
        self._urls = urls
        return channels

    def stream_url(self, channel_id):
        return self._urls.get(native_id_of(self.name, channel_id))

    def guide_urls(self):
        return [GUIDE_URL]
