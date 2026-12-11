"""Samsung TV Plus channels from the i.mjh.nz feed."""

from .base import Source, SourceError, make_channel
from .mjh import native_id_of, read_feed, stream_for

FEED_URL = "https://i.mjh.nz/SamsungTVPlus/.channels.json.gz"
GUIDE_URL = "https://i.mjh.nz/SamsungTVPlus/{region}.xml.gz"
DEFAULT_SLUG = "stvp-{id}"


class SamsungSource(Source):
    name = "samsung"

    def __init__(self, regions):
        self.regions = list(regions)
        self._urls = {}

    def load_channels(self):
        feed = read_feed(FEED_URL)
        available = feed.get("regions")
        if not isinstance(available, dict):
            raise SourceError("ParseError")
        # The feed says how its ids map to redirector paths.
        feed_slug = feed.get("slug") or DEFAULT_SLUG
        channels = []
        urls = {}
        # Regions are read in the order given; an id seen earlier wins.
        for region in self.regions:
            entries = (available.get(region) or {}).get("channels") or {}
            for native_id, info in entries.items():
                if native_id in urls or not isinstance(info, dict):
                    continue
                if info.get("license_url"):
                    continue
                url = stream_for(info.get("slug") or feed_slug, native_id)
                urls[native_id] = url
                channels.append(make_channel(
                    self.name, native_id, info.get("name") or native_id,
                    logo=info.get("logo"), group=info.get("group"),
                    number=info.get("chno"), guide_id=native_id, url=url,
                ))
        self._urls = urls
        return channels

    def stream_url(self, channel_id):
        return self._urls.get(native_id_of(self.name, channel_id))

    def guide_urls(self):
        return [GUIDE_URL.format(region=region) for region in self.regions]
