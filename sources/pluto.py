"""Pluto TV channels through the anonymous boot session."""

import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlencode

from sources.base import Source, SourceError, http_get, make_channel

# The boot parameters and the stream URL layout are adapted from
# kpirnie/kptv-fast, providers/pluto_provider.py (MIT license).
BOOT_URL = "https://boot.pluto.tv/v4/start"
CHANNELS_URL = "https://service-channels.clusters.pluto.tv/v2/guide/channels"
GUIDE_URL = "https://i.mjh.nz/PlutoTV/{cc}.xml.gz"
APP_VERSION = "7.9.0-a9cca6b89aea4dc0998b92a51989d2adb9a9025d"
SESSION_SECONDS = 55 * 60

BROWSER_HEADERS = {
    "accept": "*/*",
    "accept-language": "en-US,en;q=0.9",
    "origin": "https://pluto.tv",
    "referer": "https://pluto.tv/",
    "user-agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/14.1.2 Safari/605.1.15"
    ),
}


class PlutoSource(Source):
    name = "pluto"
    check_concurrency = 1

    def __init__(self, region="local", clock=time.time):
        self.region = region
        self._clock = clock
        self._device_id = str(uuid.uuid1())
        self._token = None
        self._stitcher = ""
        self._params = ""
        self._country = ""
        self._started = 0.0
        self._paths = {}

    def _boot(self):
        """Start an anonymous session and keep its token and stitcher fields."""
        query = urlencode({
            "appName": "web",
            "appVersion": APP_VERSION,
            "deviceVersion": "16.2.0",
            "deviceModel": "web",
            "deviceMake": "Chrome",
            "deviceType": "web",
            "clientID": self._device_id,
            "clientModelNumber": "1.0.0",
            "channelID": "5a4d3a00ad95e4718ae8d8db",
            "serverSideAds": "true",
            "constraints": "",
            "drmCapabilities": "",
            "blockingMode": "",
            "clientTime": datetime.now(timezone.utc).isoformat(),
        })
        response = http_get(f"{BOOT_URL}?{query}", headers=BROWSER_HEADERS)
        try:
            data = response.json()
            token = data["sessionToken"]
            stitcher = data["servers"]["stitcher"]
        except (ValueError, KeyError, TypeError):
            raise SourceError("BadBootResponse") from None
        if not token or not stitcher:
            raise SourceError("BadBootResponse")
        session = data.get("session")
        # The boot response names the caller's country in session.countryCode.
        country = session.get("countryCode") if isinstance(session, dict) else None
        self._token = token
        self._stitcher = stitcher
        self._params = data.get("stitcherParams") or ""
        self._country = str(country or "").lower()
        self._started = self._clock()

    def _ensure_session(self):
        if self._token is None or self._clock() - self._started >= SESSION_SECONDS:
            self._boot()

    def load_channels(self):
        self._ensure_session()
        query = "channelIds=&offset=0&limit=1000&sort=number:asc"
        headers = dict(BROWSER_HEADERS, Authorization=f"Bearer {self._token}")
        response = http_get(f"{CHANNELS_URL}?{query}", headers=headers)
        try:
            items = response.json()["data"]
        except (ValueError, KeyError, TypeError):
            raise SourceError("BadChannelList") from None
        channels = []
        paths = {}
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            stitched = item.get("stitched")
            path = stitched.get("path") if isinstance(stitched, dict) else None
            native_id, name = item.get("id"), item.get("name")
            if not path or not native_id or not name:
                continue
            images = [i for i in item.get("images") or [] if isinstance(i, dict)]
            logo = next((i.get("url") for i in images if i.get("type") == "colorLogoPNG"),
                        images[0].get("url") if images else None)
            number = item.get("number")
            channels.append(make_channel(
                self.name, native_id, name, logo=logo,
                number=number if isinstance(number, int) and number else None,
                guide_id=str(native_id)))
            paths[str(native_id)] = path
        self._paths = paths
        return channels

    def stream_url(self, channel_id):
        native_id = channel_id.removeprefix(f"{self.name}-")
        path = self._paths.get(native_id)
        if not path:
            return None
        try:
            self._ensure_session()
        except SourceError:
            return None
        return (f"{self._stitcher}/v2{path}?{self._params}"
                f"&jwt={self._token}&masterJWTPassthrough=true")

    def guide_urls(self):
        country = self.region
        if country == "local":
            if not self._country:
                try:
                    self._boot()
                except SourceError:
                    pass
            country = self._country or "us"
        return [GUIDE_URL.format(cc=country.lower())]
