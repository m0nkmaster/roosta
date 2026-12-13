import asyncio
import json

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
