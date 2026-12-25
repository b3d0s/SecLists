import httpx
import pytest

from social_mcp import http, store
from social_mcp.platforms.base import account


class FakeApi:
    """Answers requests from a list of (method, url part, reply) and records them."""

    def __init__(self):
        self.routes, self.calls = [], []

    def on(self, method, part, reply=None, status=200, headers=None):
        self.routes.append((method, part, reply if reply is not None else {}, status, headers))

    def __call__(self, request):
        request.read()
        self.calls.append(request)
        for method, part, reply, status, headers in self.routes:
            if request.method == method and part in str(request.url):
                if callable(reply):
                    reply = reply(request)
                return httpx.Response(status, json=reply, headers=headers)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    def sent(self, method, part):
        return [c for c in self.calls if c.method == method and part in str(c.url)]


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("SOCIAL_MCP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("time.sleep", lambda s, _sleep=__import__("time").sleep: _sleep(min(s, 0.01)))
    fake = FakeApi()
    monkeypatch.setattr(http, "client", httpx.Client(transport=httpx.MockTransport(fake)))
    return fake


@pytest.fixture
def connect(api):
    def add(platform, id="1", username="me", token=None, **extra):
        store.save_account(account(platform, id, username, token or {"access_token": "T"}, **extra))
        return f"{platform}:{username}"
    return add


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"v" * 1000)
    return str(path)


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "pic.jpg"
    path.write_bytes(b"i" * 100)
    return str(path)
