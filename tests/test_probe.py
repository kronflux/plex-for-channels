import pytest
import requests

from health import ProbeResult, check_stream, probe
from tests.conftest import FakeResponse

MASTER = (
    "#EXTM3U\n"
    "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\nlow/index.m3u8\n"
    "#EXT-X-STREAM-INF:BANDWIDTH=5060000,AVERAGE-BANDWIDTH=4000000,RESOLUTION=1920x1080\n"
    "high/index.m3u8\n"
)
MEDIA = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg1.ts\n#EXTINF:6,\nseg2.ts\n"
HLS = {"Content-Type": "application/vnd.apple.mpegurl"}
BASE = "http://example.test/live/master.m3u8"


def router(routes):
    """Return a get() answering from a url to response or exception table."""
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        answer = routes[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    get.calls = calls
    return get


def test_master_playlist_picks_highest_bandwidth_variant():
    get = router({
        BASE: FakeResponse(200, MASTER, HLS, url=BASE),
        "http://example.test/live/high/index.m3u8": FakeResponse(200, MEDIA, HLS),
        "http://example.test/live/high/seg2.ts": FakeResponse(200, b"x" * 5000),
    })
    result = probe(BASE, get=get)
    assert result == ProbeResult("ok", 1080, 5060000)
    segment_url = get.calls[-1][0]
    assert segment_url.endswith("high/seg2.ts")
    assert all(call[1]["timeout"] == 10 for call in get.calls)


def test_refused():
    get = router({BASE: FakeResponse(403)})
    assert probe(BASE, get=get).result == "refused"


def test_gone():
    get = router({BASE: FakeResponse(404)})
    assert probe(BASE, get=get).result == "gone"


def test_playlist_without_segments_is_empty():
    get = router({BASE: FakeResponse(200, "#EXTM3U\n#EXT-X-ENDLIST\n", HLS)})
    assert probe(BASE, get=get).result == "empty"


def test_html_page_is_not_a_stream():
    get = router({BASE: FakeResponse(200, "<html></html>", {"Content-Type": "text/html"})})
    assert probe(BASE, get=get).result == "not-a-stream"


def test_timeout_is_unreachable():
    get = router({BASE: requests.Timeout("slow")})
    assert probe(BASE, get=get) == ProbeResult("unreachable", None, None)


def test_reads_at_most_256_kb():
    class Endless(FakeResponse):
        def iter_content(self, chunk_size=8192):
            sent = 0
            while True:
                if sent > 256 * 1024 + chunk_size:
                    raise AssertionError("read past the limit")
                sent += chunk_size
                yield b"a" * chunk_size

    get = router({BASE: Endless(200, b"", {"Content-Type": "text/plain"})})
    assert probe(BASE, get=get).result == "not-a-stream"


def test_video_content_type_is_ok():
    get = router({BASE: FakeResponse(200, b"", {"Content-Type": "video/mp2t"})})
    assert probe(BASE, get=get) == ProbeResult("ok", None, None)


def test_empty_then_ok_passes_the_check():
    answers = [FakeResponse(200, "#EXTM3U\n", HLS),
               FakeResponse(200, MEDIA, HLS), FakeResponse(200, b"data")]
    urls = []

    def get(url, **kwargs):
        urls.append(url)
        return answers.pop(0)

    slept = []
    passed, result = check_stream(lambda: BASE, {}, sleep=slept.append, get=get)
    assert passed and result.result == "ok"
    assert slept == [5]


def test_two_failures_fail_the_check_and_sleep_once():
    slept = []
    get = router({BASE: FakeResponse(404)})
    fresh = iter([BASE, BASE])
    passed, result = check_stream(lambda: next(fresh), {}, sleep=slept.append, get=get)
    assert not passed and result.result == "gone"
    assert slept == [5]
    assert len(get.calls) == 2


def test_segment_served_with_a_video_content_type_is_ok():
    get = router({
        BASE: FakeResponse(200, MASTER, HLS, url=BASE),
        "http://example.test/live/high/index.m3u8": FakeResponse(200, MEDIA, HLS),
        "http://example.test/live/high/seg2.ts": FakeResponse(200, b"G" * 5000, {"Content-Type": "video/mp2t"}),
    })
    assert probe(BASE, get=get) == ProbeResult("ok", 1080, 5060000)


def test_segment_with_a_video_content_type_but_no_bytes_is_empty():
    get = router({
        BASE: FakeResponse(200, MEDIA, HLS, url=BASE),
        "http://example.test/live/seg2.ts": FakeResponse(200, b"", {"Content-Type": "video/mp2t"}),
    })
    assert probe(BASE, get=get).result == "empty"


def test_too_many_requests_is_throttled_not_a_failure():
    get = router({BASE: FakeResponse(429, b"", {"Retry-After": "60"})})
    assert probe(BASE, get=get).result == "throttled"
    naps = []
    passed, result = check_stream(lambda: BASE, {}, sleep=naps.append, get=get)
    assert passed is None and result.result == "throttled"
    assert naps == [] and len(get.calls) == 2


def test_playlist_served_with_an_audio_content_type_is_still_followed():
    audio = {"Content-Type": "audio/x-mpegurl"}
    get = router({
        BASE: FakeResponse(200, MASTER, audio, url=BASE),
        "http://example.test/live/high/index.m3u8": FakeResponse(200, MEDIA, audio),
        "http://example.test/live/high/seg2.ts": FakeResponse(404),
    })
    assert probe(BASE, get=get).result == "gone"
    empty = router({BASE: FakeResponse(200, "#EXTM3U\n#EXT-X-VERSION:3\n", audio)})
    assert probe(BASE, get=empty).result == "empty"
