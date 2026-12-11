"""XMLTV guide files: filtering, reading schedules and merging."""

import gzip
import io
import os
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sources.base import http_get


def _write_filtered(inputs, out_path):
    """Write the kept channels, then their programmes, of every input.

    inputs is a list of (stream, keep_ids, prefix); the prefix is put in front
    of every kept channel id. Channels go straight to the
    temporary file; programmes are spooled aside so the channels can come
    first without holding the whole guide in memory. The temporary file
    replaces out_path only when everything was written.
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=out_path.name + ".", suffix=".tmp")
    count = 0
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out, \
                tempfile.TemporaryFile("w+", encoding="utf-8") as spool:
            out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv>\n')
            owner = {}
            for index, (stream, keep_ids, prefix) in enumerate(inputs):
                root = None
                for event, elem in ET.iterparse(stream, events=("start", "end")):
                    if event == "start":
                        if root is None:
                            root = elem
                        continue
                    if elem.tag == "channel":
                        cid = elem.get("id")
                        if cid in keep_ids and prefix + cid not in owner:
                            owner[prefix + cid] = index
                            elem.set("id", prefix + cid)
                            elem.tail = None
                            out.write(ET.tostring(elem, encoding="unicode") + "\n")
                            count += 1
                    elif elem.tag == "programme":
                        cid = elem.get("channel")
                        if cid in keep_ids and owner.get(prefix + cid, index) == index:
                            elem.set("channel", prefix + cid)
                            elem.tail = None
                            spool.write(ET.tostring(elem, encoding="unicode") + "\n")
                    else:
                        continue
                    elem.clear()
                    if root is not None:
                        root.clear()
            spool.seek(0)
            while chunk := spool.read(1 << 16):
                out.write(chunk)
            out.write("</tv>\n")
        os.replace(tmp_name, out_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return count


def filter_xmltv(streams, keep_ids, out_path):
    """Keep only the listed channels and their programmes; return the channel count."""
    keep_ids = set(keep_ids)
    return _write_filtered([(stream, keep_ids, "") for stream in streams], out_path)


def refresh_source_guide(source, channels, data_dir, get=http_get):
    """Download the source's guides and write data_dir/<name>/epg.xml.

    Returns False and leaves any earlier file untouched when anything fails.
    """
    keep_ids = {c["guide_id"] for c in channels if c.get("guide_id")}
    urls = source.guide_urls()
    if not urls:
        return False
    streams = []
    try:
        for url in urls:
            content = get(url).content
            if content[:2] == b"\x1f\x8b":
                streams.append(gzip.GzipFile(fileobj=io.BytesIO(content)))
            else:
                streams.append(io.BytesIO(content))
        filter_xmltv(streams, keep_ids, Path(data_dir) / source.name / "epg.xml")
    except Exception:
        return False
    return True


def _parse_start(value):
    stamp = value.strip()
    zone = timezone.utc
    if " " in stamp:
        stamp, offset = stamp.split(None, 1)
        parsed = datetime.strptime(offset.strip(), "%z")
        zone = parsed.tzinfo
    fmt = "%Y%m%d%H%M%S" if len(stamp) >= 14 else "%Y%m%d%H%M"
    return datetime.strptime(stamp[:14] if len(stamp) >= 14 else stamp, fmt).replace(tzinfo=zone).astimezone(timezone.utc)


def read_schedule(path, now, hours=6, norm=None):
    """Return {channel id: [(UTC start, normalised title), ...]} for the next hours."""
    if norm is None:
        from grouping import normalise as norm
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    end = now + timedelta(hours=hours)
    schedule = {}
    for _, elem in ET.iterparse(str(path), events=("end",)):
        if elem.tag != "programme":
            continue
        try:
            start = _parse_start(elem.get("start", ""))
        except ValueError:
            elem.clear()
            continue
        if now <= start < end:
            title = elem.findtext("title") or ""
            schedule.setdefault(elem.get("channel"), []).append((start, norm(title)))
        elem.clear()
    for items in schedule.values():
        items.sort()
    return schedule


def merge_guides(parts, out_path):
    """Merge guide files, keeping from each only its listed ids; return the channel count.

    Each part is (path, ids) or (path, ids, prefix). A prefix keeps ids from
    different sources apart when two sources use the same id.
    """
    handles = []
    try:
        inputs = []
        for part in parts:
            path, ids = part[0], part[1]
            prefix = part[2] if len(part) > 2 else ""
            if not Path(path).exists():
                continue
            handle = open(path, "rb")
            handles.append(handle)
            inputs.append((handle, set(ids), prefix))
        return _write_filtered(inputs, out_path)
    finally:
        for handle in handles:
            handle.close()
