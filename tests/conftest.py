import json

import pytest


class FakeResponse:
    """Stands in for requests.Response in tests."""

    def __init__(self, status=200, body=b"", headers=None, url=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.status_code = status
        self.content = body
        self.headers = headers or {}
        self.url = url
        self.closed = False

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)

    def iter_content(self, chunk_size=8192):
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start:start + chunk_size]

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code} error", response=self)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


@pytest.fixture
def data_dir(tmp_path):
    path = tmp_path / "data"
    path.mkdir()
    return path
