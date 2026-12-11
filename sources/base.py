"""The interface every channel source implements."""

import requests

DEFAULT_TIMEOUT = (10, 30)


class SourceError(Exception):
    """A source failure described by its kind and HTTP status only.

    The request URL and the original message are left out on purpose, because
    both can carry tokens and this text is shown on the status page.
    """

    def __init__(self, kind, status=None):
        self.kind = kind
        self.status = status
        super().__init__(kind if status is None else f"{kind} {status}")


class Source:
    """One provider of channels.

    name is the route segment and the prefix of every channel id.
    check_concurrency is how many of its streams may be probed at once.
    check_delay spaces the probes out.
    """

    name = ""
    check_concurrency = 4
    # Seconds to wait after each stream check, for sources that limit request rates.
    check_delay = 0

    def load_channels(self):
        """Return the current list of channels, or raise SourceError."""
        raise NotImplementedError

    def stream_url(self, channel_id):
        """Return a URL that plays the channel right now, or None."""
        raise NotImplementedError

    def guide_urls(self):
        """Return the XMLTV files that describe this source's channels."""
        return []


def make_channel(source, native_id, name, *, logo=None, group=None, number=None,
                 guide_id=None, tmsid=None, headers=None, url=None):
    return {
        "id": f"{source}-{native_id}",
        "source": source,
        "name": name,
        "logo": logo,
        "group": group,
        "number": number,
        "guide_id": guide_id,
        "tmsid": tmsid,
        "headers": dict(headers or {}),
        "url": url,
    }


def http_get(url, *, headers=None, timeout=DEFAULT_TIMEOUT):
    """GET a metadata URL, raising SourceError on any failure."""
    try:
        response = requests.get(url, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise SourceError(type(exc).__name__) from None
    if response.status_code >= 400:
        raise SourceError("HTTPError", response.status_code)
    return response
