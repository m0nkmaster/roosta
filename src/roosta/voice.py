"""Live voice: mint a short-lived Azure OpenAI Realtime token for the page's WebRTC call.

The page (static/voice.js) holds the conversation and runs the board tools against the
dashboard's own API; the key never leaves this process. Configured by REALTIME_URL, e.g.
wss://<resource>.openai.azure.com/openai/v1/realtime?model=<deployment>, and REALTIME_KEY,
from the environment or the workspace .env.
"""

from __future__ import annotations

import os
from urllib.parse import parse_qs, urlsplit

import httpx

from roosta.ai_runtime import ssl_context
from roosta.claude_code import WORKSPACE_ENV_FILE, _dotenv_value

NOT_SET_UP = "Voice isn't set up: add REALTIME_URL and REALTIME_KEY to the workspace .env."


def _setting(key: str) -> str:
    return (os.environ.get(key) or _dotenv_value(WORKSPACE_ENV_FILE, key)).strip()


def config() -> dict | None:
    url, key = _setting("REALTIME_URL"), _setting("REALTIME_KEY")
    parts = urlsplit(url)
    model = (parse_qs(parts.query).get("model") or [""])[0]
    if not key or parts.scheme not in {"wss", "https"} or not parts.hostname or not model:
        return None
    return {"base": f"https://{parts.hostname}/openai/v1/realtime", "model": model, "key": key}


async def session() -> dict:
    """A one-minute client secret and the WebRTC endpoint the page posts its SDP offer to."""
    cfg = config()
    if not cfg:
        raise LookupError(NOT_SET_UP)
    async with httpx.AsyncClient(timeout=15, verify=ssl_context()) as client:
        response = await client.post(f"{cfg['base']}/client_secrets", headers={"api-key": cfg["key"]},
                                     json={"session": {"type": "realtime", "model": cfg["model"]}})
    response.raise_for_status()
    return {"token": response.json()["value"], "calls_url": f"{cfg['base']}/calls"}
