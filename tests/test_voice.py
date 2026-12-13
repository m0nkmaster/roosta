import asyncio
import json
import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient

from roosta import app, voice

URL = "wss://example-resource.openai.azure.com/openai/v1/realtime?model=my-deployment"


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("REALTIME_URL", URL)
    monkeypatch.setenv("REALTIME_KEY", "secret-key")


def test_config_needs_url_with_model_and_key(monkeypatch, tmp_path):
    monkeypatch.setattr(voice, "WORKSPACE_ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("REALTIME_URL", raising=False)
    monkeypatch.delenv("REALTIME_KEY", raising=False)
    assert voice.config() is None
    (tmp_path / ".env").write_text(f'REALTIME_URL={URL}\nREALTIME_KEY="k"\n')
    assert voice.config() == {"base": "https://example-resource.openai.azure.com/openai/v1/realtime",
                              "model": "my-deployment", "key": "k"}
    monkeypatch.setenv("REALTIME_URL", "wss://example-resource.openai.azure.com/openai/v1/realtime")
    assert voice.config() is None
    monkeypatch.setenv("REALTIME_URL", "http://example-resource/openai/v1/realtime?model=m")
    assert voice.config() is None


def test_session_mints_a_client_secret_without_returning_the_key(monkeypatch, configured):
    seen = {}

    def respond(request):
        seen.update(url=str(request.url), key=request.headers["api-key"], body=json.loads(request.content))
        return httpx.Response(200, json={"value": "ek_short", "expires_at": 1})

    real = httpx.AsyncClient
    monkeypatch.setattr(voice.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(respond)))
    result = asyncio.run(voice.session())
    assert result == {"token": "ek_short",
                      "calls_url": "https://example-resource.openai.azure.com/openai/v1/realtime/calls"}
    assert seen == {"url": "https://example-resource.openai.azure.com/openai/v1/realtime/client_secrets",
                    "key": "secret-key", "body": {"session": {"type": "realtime", "model": "my-deployment"}}}


def test_session_route_is_local_and_reports_missing_setup(monkeypatch, tmp_path):
    monkeypatch.setattr(voice, "WORKSPACE_ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("REALTIME_URL", raising=False)
    remote = TestClient(app.app, base_url="http://localhost", client=("192.0.2.10", 1234))
    assert remote.post("/api/voice/session").status_code == 403
    local = TestClient(app.app, base_url="http://localhost", client=("127.0.0.1", 1234))
    assert local.post("/api/voice/session", headers={"Origin": "https://attacker.invalid"}).status_code == 403
    assert local.get("/api/voice").json() == {"available": False}
    response = local.post("/api/voice/session")
    assert response.status_code == 503 and "REALTIME_URL" in response.json()["error"]


def test_call_follows_dashboard_navigation(tmp_path, configured):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from queue import Queue
    from threading import Thread
    from urllib.parse import urlsplit

    from test_columns import STATIC, chrome_path

    chrome = chrome_path()
    if not chrome:
        pytest.skip("Chrome or Chromium is required for the voice navigation check")
    client = TestClient(app.app, base_url="http://localhost")
    probe = Path(__file__).with_name("voice-navigation.js").read_text()
    shell = client.get("/assistant", headers={"Sec-Fetch-Dest": "document"}).text
    assert 'name="roosta-dashboard"' in shell
    assert 'name="roosta-dashboard"' not in client.get("/assistant", headers={"Sec-Fetch-Dest": "iframe"}).text

    results = Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/result"
            results.put(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def do_GET(self):
            path = urlsplit(self.path).path
            if self.headers.get("Sec-Fetch-Dest") == "document":
                content, mime = shell.replace("</body>", f"<script>{probe}</script></body>"), "text/html"
            elif path in ("/assistant", "/workspace", "/runner"):
                content, mime = '<header class="workspace-header"></header><script src="/static/nav-count.js"></script>', "text/html"
            elif path in ("/static/nav-count.js", "/static/voice.js", "/static/commands.js"):
                content, mime = (STATIC / path.split("/")[-1]).read_text(), "text/javascript"
            else:
                content, mime = "{}", "application/json"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.end_headers()
            self.wfile.write(content.encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = subprocess.Popen([chrome, "--headless", "--disable-gpu", "--no-sandbox", "--no-first-run", "--mute-audio",
                                    "--disable-background-networking", "--use-fake-device-for-media-stream",
                                    "--use-fake-ui-for-media-stream", f"--user-data-dir={tmp_path / 'browser'}",
                                    f"http://127.0.0.1:{server.server_port}/assistant"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert results.get(timeout=30) == {"error": None}
        finally:
            browser.terminate()
            browser.wait(timeout=10)
            server.shutdown()
            thread.join()
