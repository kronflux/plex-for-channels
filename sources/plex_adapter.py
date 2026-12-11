"""Exposes the existing Plex client through the Source interface."""

from sources.base import Source, SourceError, make_channel

STREAM_HOST = "https://epg.provider.plex.tv"


class PlexSource(Source):
    name = "plex"
    # Plex allows 60 stream playlist requests a minute and a player watching a
    # channel draws on the same allowance, so checks run one at a time, 20 a minute.
    check_concurrency = 1
    check_delay = 3

    def __init__(self, client):
        self.client = client
        # channel id -> (region code, station dict) from the last load
        self._stations = {}

    def load_channels(self):
        by_geo, error = self.client.channels({})
        if error or by_geo is None:
            # The client's message can hold request details, so only the kind is kept.
            raise SourceError("PlexError")

        stations = {}
        channels = []
        for geo_code, geo_stations in by_geo.items():
            for station in geo_stations.values():
                slug = station.get("slug")
                if not slug:
                    continue
                channel_id = f"{self.name}-{slug}"
                if channel_id in stations:
                    continue
                stations[channel_id] = (geo_code, station)
                groups = station.get("group") or []
                channels.append(make_channel(
                    self.name,
                    slug,
                    station.get("name") or station.get("call_sign") or slug,
                    logo=station.get("logo"),
                    group=groups[0] if groups else None,
                    number=station.get("number"),
                    guide_id=station.get("id"),
                    tmsid=station.get("tmsid"),
                ))
        self._stations = stations
        return channels

    def stream_url(self, channel_id):
        entry = self._stations.get(channel_id)
        if entry is None:
            return None
        geo_code, station = entry
        key = station.get("key")
        if not key:
            return None
        token = self._token(geo_code)
        if not token:
            return None
        return f"{STREAM_HOST}{key}?X-Plex-Token={token}"

    def guide_urls(self):
        return []

    def _token(self, geo_code):
        entry = (self.client.token_keychain or {}).get(geo_code) or {}
        token = entry.get("access_token")
        if token:
            return token
        # No token is held for this region yet, so ask the client for one.
        keychain, error = self.client.token({"regions": geo_code})
        if error:
            return None
        keychain = keychain or self.client.token_keychain or {}
        return (keychain.get(geo_code) or {}).get("access_token")
