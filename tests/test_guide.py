import gzip
import io
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest

import guide
from sources.base import Source, SourceError, make_channel
from tests.conftest import FakeResponse


def xmltv(channels, programmes):
    parts = ["<tv>"]
    for cid in channels:
        parts.append(f'<channel id="{cid}"><display-name>{cid}</display-name></channel>')
    for cid, start, title in programmes:
        parts.append(f'<programme start="{start}" stop="{start}" channel="{cid}"><title>{title}</title></programme>')
    parts.append("</tv>")
    return "".join(parts)


def parse(path):
    root = ET.parse(path).getroot()
    chans = [c.get("id") for c in root.findall("channel")]
    progs = [p.get("channel") for p in root.findall("programme")]
    return root, chans, progs


class DemoSource(Source):
    name = "demo"

    def guide_urls(self):
        return ["https://example.invalid/demo.xml.gz"]


class IterStream(io.RawIOBase):
    """A stream that produces its bytes from an iterator."""

    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.buf = b""

    def readable(self):
        return True

    def readinto(self, b):
        while not self.buf:
            try:
                self.buf = next(self.chunks)
            except StopIteration:
                return 0
        n = min(len(b), len(self.buf))
        b[:n] = self.buf[:n]
        self.buf = self.buf[n:]
        return n


def test_refresh_writes_filtered_guide_then_keeps_it_on_failure(data_dir):
    body = gzip.compress(xmltv(["a", "b"], [("a", "20261211120000 +0000", "One"),
                                            ("b", "20261211120000 +0000", "Two")]).encode())
    channels = [make_channel("demo", "1", "A", guide_id="a")]
    ok = guide.refresh_source_guide(DemoSource(), channels, data_dir, get=lambda url: FakeResponse(body=body))
    path = data_dir / "demo" / "epg.xml"
    assert ok is True
    _, chans, progs = parse(path)
    assert chans == ["a"] and progs == ["a"]
    before = path.read_bytes()

    def failing(url):
        raise SourceError("ConnectionError")

    assert guide.refresh_source_guide(DemoSource(), channels, data_dir, get=failing) is False
    assert path.read_bytes() == before
    bad = FakeResponse(body=b"<tv><channel id='a'>")
    assert guide.refresh_source_guide(DemoSource(), channels, data_dir, get=lambda url: bad) is False
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["epg.xml"]


def test_1000_generated_programmes_are_filtered_from_an_iterator_backed_stream(tmp_path):
    def chunks():
        yield b"<tv><channel id='keep'/><channel id='drop'/>"
        for i in range(1000):
            cid = "keep" if i % 2 == 0 else "drop"
            yield f'<programme start="20261211120000 +0000" channel="{cid}"><title>T{i}</title></programme>'.encode()
        yield b"</tv>"

    out = tmp_path / "out.xml"
    count = guide.filter_xmltv([IterStream(chunks())], {"keep"}, out)
    root, chans, progs = parse(out)
    assert count == 1
    assert chans == ["keep"]
    assert progs == ["keep"] * 500
    tags = [e.tag for e in root]
    assert tags.index("programme") > max(i for i, t in enumerate(tags) if t == "channel")


def test_start_times_with_plus_0100_become_utc(tmp_path):
    path = tmp_path / "g.xml"
    path.write_text(xmltv(["a"], [("a", "20261211130000 +0100", "News!")]), encoding="utf-8")
    now = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    result = guide.read_schedule(path, now, norm=lambda t: t.lower().strip("!"))
    assert result == {"a": [(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc), "news")]}


def test_read_schedule_ignores_programmes_outside_the_window(tmp_path):
    path = tmp_path / "g.xml"
    path.write_text(xmltv(["a"], [("a", "20261211100000 +0000", "Past"),
                                  ("a", "20261211120000 +0000", "Soon"),
                                  ("a", "20261211200000 +0000", "Late")]), encoding="utf-8")
    now = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    result = guide.read_schedule(path, now, norm=str.lower)
    assert [t for _, t in result["a"]] == ["soon"]


def test_merge_keeps_only_the_listed_ids_from_each_part(tmp_path):
    one = tmp_path / "one.xml"
    two = tmp_path / "two.xml"
    one.write_text(xmltv(["a", "b"], [("a", "20261211120000 +0000", "A"), ("b", "20261211120000 +0000", "B")]))
    two.write_text(xmltv(["c", "d"], [("c", "20261211120000 +0000", "C"), ("d", "20261211120000 +0000", "D")]))
    out = tmp_path / "all.xml"
    count = guide.merge_guides([(one, {"a"}), (two, {"d"})], out)
    _, chans, progs = parse(out)
    assert count == 2
    assert chans == ["a", "d"]
    assert progs == ["a", "d"]


def test_no_temp_file_is_left_after_a_failure(tmp_path):
    out = tmp_path / "out.xml"
    with pytest.raises(ET.ParseError):
        guide.filter_xmltv([io.BytesIO(b"<tv><channel id='a'/><programme")], {"a"}, out)
    assert list(tmp_path.iterdir()) == []


def test_merge_prefix_keeps_equal_ids_from_two_sources_apart(tmp_path):
    from guide import merge_guides
    for name in ("a", "b"):
        (tmp_path / f"{name}.xml").write_text(
            f'<tv><channel id="g1"><display-name>{name}</display-name></channel>'
            f'<programme start="20270101000000 +0000" channel="g1"><title>{name} show</title></programme></tv>',
            encoding="utf-8")
    out = tmp_path / "all.xml"
    count = merge_guides([(tmp_path / "a.xml", {"g1"}, "a:"), (tmp_path / "b.xml", {"g1"}, "b:")], out)
    text = out.read_text(encoding="utf-8")
    assert count == 2
    assert 'channel="a:g1"' in text and 'channel="b:g1"' in text
    assert "a show" in text and "b show" in text
