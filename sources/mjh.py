"""Helpers shared by the sources that read the i.mjh.nz channel feeds."""

import gzip
import json

from .base import SourceError, http_get

REDIRECTOR = "https://jmp2.uk/"


def read_feed(url):
    """Fetch a JSON feed, gunzipping it when needed, and return the parsed dict."""
    content = http_get(url).content
    try:
        if content[:2] == b"\x1f\x8b":
            content = gzip.decompress(content)
        data = json.loads(content)
    except (OSError, EOFError, ValueError):
        raise SourceError("ParseError") from None
    if not isinstance(data, dict):
        raise SourceError("ParseError")
    return data


def stream_for(slug_template, native_id):
    """Build the redirector URL for a channel from its slug template."""
    return REDIRECTOR + slug_template.replace("{id}", native_id)


def native_id_of(source_name, channel_id):
    """Accept either the prefixed channel id or the bare native id."""
    prefix = source_name + "-"
    return channel_id[len(prefix):] if channel_id.startswith(prefix) else channel_id
