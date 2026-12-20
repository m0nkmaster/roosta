"""Roosta's FastAPI app: the API routes and pages, lifespan, and the shared runner, chat router and activity log."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

import httpx
import uvicorn
from fastapi.encoders import jsonable_encoder
from fastapi import FastAPI, Request, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from roosta import attachments, commands, document_editor, teams, telegram, telegram_commands, updates, voice
from roosta import connectors as connectors_mod
from roosta import cli, paths, profile, skills
from roosta import __version__
from roosta.chat import (ChatOrigin, ChatRouter, ChatShuttingDown, clip_body, ConversationHistoryStore, SessionMap, TopicStore,
                  is_general_chat_id, normalise_defer_until)
from roosta import ai_backend
from roosta import ai_connections, ai_runtime, ai_settings, office, pages, teletext
from roosta.activity_log import ActivityLog
from roosta.board_state import BoardState
from roosta.claude_code import (
    read_claude_transcript,
    session_exists as claude_session_exists,
)
from roosta.cursor_sessions import prune_cursor_session_stores, read_cursor_transcript, valid_session_id
from roosta.board import (
    AI_SETUP_ITEM_ID,
    SETUP_ITEM_ID,
    attach_raised_at,
    board_health,
    board_lanes,
    collect_board_items,
    normalise_board_doc,
    push_notification,
    recently_closed,
    restart_pending,
    setup_gaps,
    setup_item,
    snooze_deadline,
)
from roosta.chat_items import (
    archived_chats,
    load_chat_ideas,
    save_chat_state,
    DOCUMENT_CHAT_PREFIX,
    GENERAL_CHAT_ITEM,
    HIRE_CHAT_PREFIX,
    WORKER_CHAT_PREFIX,
    chat_list,
    document_chat_item,
    hire_chat_item,
    is_chat_id,
    standing_thread_ids,
    worker_chat_item,
)
from roosta.ai_settings import (available_runtime_options, model_efforts, provider_models,
                                validate_model)
from roosta.workspace_settings import captured, list_folders, workspace_managed_by, workspace_target
from roosta.scheduler import TaskRunner, outcome_summary, parse_task_output
from roosta.task_config import (
    read_task_list,
    load_tasks_map,
    skill_files,
    unscheduled_skills,
    workspace_skills,
)
from roosta.pulse import build_pulse, project_brief, review_project
from roosta.usage import UsageStore
from roosta.workspace import (MAX_DOCUMENT_PATH, SOURCE_SUFFIXES, build_catalogue, context_documents, markdown_path, markdown_title,
                              read_document, resolve_workspace_markdown, resolve_workspace_text, source_as_markdown, split_front_matter)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

DASHBOARD_ROOT = paths.APP_ROOT
CACHE_DIR = paths.CACHE_DIR
PRODUCT_USAGE_FILE = CACHE_DIR / "product-usage.jsonl"
ASSISTANT_DIR = paths.ASSISTANT_DIR
SESSIONS_FILE = ASSISTANT_DIR / "sessions.json"
TOPICS_FILE = ASSISTANT_DIR / "topics.json"
CHAT_HISTORY_FILE = ASSISTANT_DIR / "chat-history.json"
UPLOADS_DIR = ASSISTANT_DIR / "uploads"
product_usage = UsageStore(PRODUCT_USAGE_FILE)
ARCHIVED_CHATS_FILE = ASSISTANT_DIR / "archived-chats.json"
CHAT_IDEAS_FILE = ASSISTANT_DIR / "chat-ideas.json"

chat_router: ChatRouter | None = None  # set in lifespan once the AI backend is available
telegram_task: asyncio.Task | None = None
teams_task: asyncio.Task | None = None
shutting_down = False


# One activity log sees every AI spawn; the runner records into it.
activity = ActivityLog()
activity.hydrate()
connectors = connectors_mod.Connectors(path=paths.CONNECTORS_FILE)
# One store per file, so every reader applies the same path rules.
history_store = ConversationHistoryStore(CHAT_HISTORY_FILE, workspace=paths.WORKSPACE)
topic_store = TopicStore(TOPICS_FILE)
board = BoardState(ASSISTANT_DIR, history_store)
runner = TaskRunner(activity_log=activity, connector_registry=connectors)


# --- FastAPI app ---


async def ensure_chat_router() -> bool:
    """Retry starting chats, so installing or signing in to an engine needs no restart."""
    if chat_router is None:
        await _start_chat_router()
    return chat_router is not None


def chat_unavailable() -> JSONResponse:
    """Say which engine is missing and what to do, not just that chats are off."""
    return JSONResponse({"error": f"{ai_backend.unavailable_message()}. Open Settings → AI connections, then try again."},
                        status_code=503)


async def _start_chat_router() -> None:
    """Create the chat router once the selected AI backend is usable."""
    global chat_router
    if chat_router is not None or shutting_down:
        return
    try:
        # History and per-chat connections remain available even when the default is disconnected.
        chat_router = ChatRouter(
            SessionMap(SESSIONS_FILE),
            str(paths.WORKSPACE),  # chats run at the workspace root
            topic_store,
            history_store,
            board=board,
        )
        log.info("%s ready", ai_backend.label())
    except Exception as e:
        log.warning("%s unavailable: %s (chats disabled)", ai_backend.label(), e)


def begin_shutdown() -> list[asyncio.Task]:
    global shutting_down
    shutting_down = True
    jobs = chat_router.begin_shutdown() if chat_router is not None else []
    jobs += [task for task in (telegram_task, teams_task) if task is not None]
    for task in jobs:
        if not task.cancelling():
            task.cancel()
    return jobs


class RoostaServer(uvicorn.Server):
    def handle_exit(self, sig, frame):
        global shutting_down
        shutting_down = True
        if chat_router is not None:
            chat_router.shutdown_requested = True
        # Cancel tasks on the loop, outside the reentrant signal handler.
        asyncio.get_running_loop().call_soon_threadsafe(self._request_exit, sig, frame)

    def _request_exit(self, sig, frame):
        begin_shutdown()
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets=None):
        begin_shutdown()
        await super().shutdown(sockets=sockets)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with skills.ownership_lock(paths.WORKSPACE, "skill-runner", wait=True):
        async with running_app(app):
            yield


@asynccontextmanager
async def running_app(app: FastAPI):
    global chat_router, telegram_task, teams_task, shutting_down
    for move in await asyncio.to_thread(skills.migrate, paths.CORE_SKILLS_DIR, paths.WORKSPACE):
        log.info("Skill migration: %s", move)
    activity.compact()  # before runner.start(), so no spawn is appending
    prune_cursor_session_stores(referenced=activity.session_ids(), sessions_file=SESSIONS_FILE)
    try:
        await ai_connections.offer_system()
    except (ValueError, OSError):
        log.warning("Could not detect an existing Claude Code account; open AI settings to continue")
    runner.start()
    await _start_chat_router()
    app.state.release_checks = updates.ReleaseChecks()
    update_task = asyncio.create_task(app.state.release_checks.run())
    if not shutting_down:
        office = telegram_commands.Office(paths.WORKSPACE, runner, board, activity, live_lanes,
                                          chat_context, ARCHIVED_CHATS_FILE)
        telegram_task = telegram.start(paths.WORKSPACE, chat_router, history_store, office)
        teams_task = teams.start(paths.WORKSPACE, chat_router, history_store, office)
    try:
        yield
    finally:
        jobs = begin_shutdown()
        background = [task for task in ai_settings.job_tasks.values() if not task.done()]
        background.append(update_task)
        for task in background:
            task.cancel()
        jobs.extend(background)
        try:
            await runner.stop()
        finally:
            await asyncio.gather(*jobs, return_exceptions=True)
            await ai_backend.stop_all()
            chat_router = telegram_task = teams_task = None
            shutting_down = False


app = FastAPI(title="Skill Runner", lifespan=lifespan)


# DNS rebinding sends the attacker's domain as Host; the server only ever listens on loopback.
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class NoCacheHtmlMiddleware(BaseHTTPMiddleware):
    """Refuse requests addressed to a foreign host, and keep the desktop shell nav in sync."""

    async def dispatch(self, request, call_next):
        if request.url.hostname not in LOCAL_HOSTS:
            return JSONResponse({"error": "Open Roosta at 127.0.0.1 or localhost."}, status_code=403)
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith(("/runner", "/assistant", "/pulse", "/constellation", "/document", "/workspace", "/office", "/settings", "/changelog", "/pages")):
            # The top document holds the call. Frame navigation loads the regular dashboard pages.
            if (request.method == "GET" and request.headers.get("sec-fetch-dest") == "document"
                    and response.status_code == 200 and response.headers.get("content-type", "").startswith("text/html")
                    and voice.config()):
                canonical = response.headers.get("Content-Location")
                response = FileResponse(paths.STATIC_DIR / "voice.html",
                                        headers={"Content-Location": canonical} if canonical else None)
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        elif path.startswith("/static/") and path.endswith((".css", ".js")):
            # Shared styles change with the pages; revalidate against the ETag so
            # a page never renders new markup with a stale control family.
            response.headers["Cache-Control"] = "no-cache"
        return response


app.add_middleware(NoCacheHtmlMiddleware)


@app.get("/api/tasks")
async def api_tasks():
    return JSONResponse(runner.get_states())


def local_ai_settings(request: Request) -> None:
    """Credential/runtime changes are local-only and reject cross-origin browser requests."""
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "AI settings are available only on this computer")
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Cross-origin AI settings request denied")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-site AI settings request denied")


@app.get("/api/runner/identity", dependencies=[Depends(local_ai_settings)])
async def api_runner_identity():
    return {"service": "roosta", "pid": os.getpid(), "workspace": str(paths.WORKSPACE)}


def same_origin_upload(request: Request) -> None:
    """A raw-body POST is a CORS simple request, so refuse other sites writing files here."""
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Cross-origin upload denied")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Cross-site upload denied")


def ai_settings_result(data: dict, status_code: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status_code, headers={"Cache-Control": "no-store"})


AFFECTED_CHAT_LIMIT = 10


def connection_affected(connection_id: str) -> dict:
    default = ai_backend.default_connection()
    try:
        tasks = read_task_list()
    except Exception:
        log.warning("Cannot list workers affected by this account while tasks.yaml is unreadable")
        tasks = None
    workers = None if tasks is None else [
        t.id for t in tasks if t.connection == connection_id or (not t.connection and default == connection_id)
    ]
    chats = chat_router.sessions.items_on(connection_id) if chat_router else []
    pending = chat_router.pending_on(connection_id) if chat_router else []
    chat_count = len(chats)
    if chat_router:
        active = chat_router.last_active()
        chats = sorted(chats, key=lambda item: active.get(item, ""), reverse=True)[:AFFECTED_CHAT_LIMIT]
    titles = {item: (chat_router.known_item(item) or {}).get("title", item) for item in chats}
    return {"workers": workers, "chats": chats, "chat_count": chat_count, "chat_titles": titles,
            "pending_approvals": pending}


@app.get("/api/updates")
async def api_update_notice():
    result = app.state.release_checks.result
    return ai_settings_result({k: result[k] for k in ("latest", "notes") if k in result})


@app.get("/api/settings/updates", dependencies=[Depends(local_ai_settings)])
async def api_settings_updates():
    return ai_settings_result({"version": __version__, **app.state.release_checks.result})


@app.post("/api/settings/updates", dependencies=[Depends(local_ai_settings)])
async def api_check_updates():
    result = await app.state.release_checks.refresh()
    return ai_settings_result({"version": __version__, **result})


@app.get("/api/settings/workspace", dependencies=[Depends(local_ai_settings)])
async def api_settings_workspace():
    config = cli.read_config()
    port = config.get("port")
    service = await asyncio.to_thread(cli.service_status, paths.WORKSPACE)
    return ai_settings_result({
        "version": __version__, "workspace": str(paths.WORKSPACE),
        "remembered": config.get("workspace") if isinstance(config.get("workspace"), str) else "",
        "port": paths.PORT,
        "saved_port": port if isinstance(port, int) and not isinstance(port, bool) else None,
        "managed_by": workspace_managed_by(), "service": service,
        "skills": await asyncio.to_thread(skills.status, paths.CORE_SKILLS_DIR, paths.WORKSPACE)})


@app.get("/api/settings/folders", dependencies=[Depends(local_ai_settings)])
async def api_settings_folders(path: str = ""):
    if path.strip():
        target, error = workspace_target({"path": path})
        if error:
            return ai_settings_result({"error": error}, 400)
    else:
        target = Path.home()
    if not target.is_dir():
        return ai_settings_result({"error": "That folder does not exist."}, 400)
    try:
        return ai_settings_result(await asyncio.to_thread(list_folders, target))
    except OSError:
        return ai_settings_result({"error": "Roosta cannot read that folder."}, 400)


@app.post("/api/settings/workspace", dependencies=[Depends(local_ai_settings)])
async def api_settings_workspace_set(body: dict):
    action = body.get("action")
    if action not in ("select", "create", "adopt"):
        return ai_settings_result({"error": "Choose select, create or adopt."}, 400)
    target, error = workspace_target(body)
    if error:
        return ai_settings_result({"error": error}, 400)
    git = body.get("git", True) is not False
    message = ""
    if action == "select":
        if not (target / ".office").is_dir():
            return ai_settings_result(
                {"error": f"{target} is not a Roosta workspace. Create or adopt it instead."}, 400)
        cli.remember_workspace(target)
    else:
        if action == "adopt" and not target.is_dir():
            return ai_settings_result({"error": f"{target} does not exist, so there is nothing to adopt."}, 400)
        code, message = await asyncio.to_thread(
            captured, cli.init, target, adopt=action == "adopt", initialise_git=git)
        if code:
            return ai_settings_result({"error": message or "Could not set up the workspace."}, 400)
    return ai_settings_result({"workspace": str(target), "active": str(paths.WORKSPACE),
                               "restart_required": target != paths.WORKSPACE, "message": message})


@app.post("/api/settings/address", dependencies=[Depends(local_ai_settings)])
async def api_settings_address(body: dict):
    if workspace_managed_by() == "desktop":
        return ai_settings_result({"error": "The Roosta app always runs on 127.0.0.1:7667."}, 409)
    port = body.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        return ai_settings_result({"error": "Enter a port between 1024 and 65535."}, 400)
    cli.remember_port(port)
    return ai_settings_result({"saved_port": port, "restart_required": True})


@app.post("/api/settings/service", dependencies=[Depends(local_ai_settings)])
async def api_settings_service():
    if workspace_managed_by() == "desktop":
        return ai_settings_result({"error": "The Roosta app already runs Roosta for you. "
                                   "A background service would start a second runner."}, 409)
    if not (await asyncio.to_thread(cli.service_status, paths.WORKSPACE))["supported"]:
        return ai_settings_result({"error": "Background services are not available on this platform."}, 400)
    code, message = await asyncio.to_thread(captured, cli.service_install, paths.WORKSPACE, paths.PORT)
    if code:
        return ai_settings_result({"error": message or "Could not install the service."}, 400)
    return ai_settings_result({"service": await asyncio.to_thread(cli.service_status, paths.WORKSPACE),
                               "message": message})


@app.get("/api/settings/notifications", dependencies=[Depends(local_ai_settings)])
async def api_settings_notifications():
    return ai_settings_result({"enabled": cli.notifications_enabled(), "managed_by": workspace_managed_by()})


@app.post("/api/settings/notifications", dependencies=[Depends(local_ai_settings)])
async def api_settings_notifications_set(body: dict):
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return ai_settings_result({"error": "Choose on or off."}, 400)
    cli.remember_notifications(enabled)
    return ai_settings_result({"enabled": enabled, "managed_by": workspace_managed_by()})


@app.get("/api/ai/connections", dependencies=[Depends(local_ai_settings)])
async def api_ai_connections(item_id: str = ""):
    try:
        # A job finishing during discovery needs one more poll for its effects.
        jobs = {key: job.copy() for key, job in ai_settings.jobs.items()}
        await ai_connections.offer_system()
        engines = {name: await asyncio.to_thread(ai_runtime.describe, name) for name in (*ai_runtime.RUNTIMES, "cursor")}
        runtimes = {name: {"version": engine["version"], "installed": engine["installed"]}
                    for name, engine in engines.items()}
        onboarding = await asyncio.to_thread(setup_item, board)
        data = ai_connections.load()
        selected, selected_model = "", ""
        if item_id and chat_router:
            sessions = chat_router.sessions
            selected = sessions.selected(item_id)
            selected_model = sessions.model(item_id)
        data = {**data, "connections": [{**c, "signed_in": ai_backend.signed_in(c)} for c in data["connections"]]}
        missing = setup_gaps() if (onboarding and onboarding["id"] == SETUP_ITEM_ID
                                   and SETUP_ITEM_ID not in board.handled()) else []
        return ai_settings_result({**data, "providers": ai_connections.PROVIDERS, "runtimes": runtimes,
            "engines": engines, "terminal_available": sys.platform == "darwin",
            "workspace_setup_ready": bool(missing), "workspace_setup_missing": missing,
            "jobs": jobs, "selected": selected, "selected_model": selected_model,
            "affected": {c["id"]: connection_affected(c["id"]) for c in data["connections"]}})
    except ValueError as exc:
        return ai_settings_result({"error": str(exc)}, 400)


@app.get("/api/ai/models", dependencies=[Depends(local_ai_settings)])
async def api_ai_models(provider: str = "", connection: str = "", general: int = 0, refresh: int = 0):
    try:
        if connection:
            selected = ai_connections.get("" if connection == "default" else connection, connected=False)
            provider, connection = selected["provider"], selected["id"]
        if provider not in ai_connections.PROVIDERS:
            raise ValueError("Choose a provider or connection")
        return ai_settings_result(await provider_models(provider, bool(general), connection, bool(refresh)))
    except (ValueError, OSError) as exc:
        return ai_settings_result({"error": str(exc)}, 400)


@app.post("/api/ai/connections", dependencies=[Depends(local_ai_settings)])
async def api_ai_connection_create(body: dict):
    try:
        return ai_settings_result(ai_connections.create(body), 201)
    except ValueError as exc:
        return ai_settings_result({"error": str(exc)}, 400)
    except Exception:
        return ai_settings_result({"error": "The OS credential store could not save this key; unlock it and try again"}, 400)


@app.get("/api/ai/efforts", dependencies=[Depends(local_ai_settings)])
async def api_ai_efforts(connection: str, model: str):
    try:
        if not model:
            raise ValueError("Choose a model")
        selected = ai_connections.get(connection)
        await validate_model(selected["provider"], model, selected["id"])
        return ai_settings_result({"levels": await model_efforts(selected, model)})
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return ai_settings_result({"error": str(exc)}, 400)


@app.post("/api/ai/default", dependencies=[Depends(local_ai_settings)])
async def api_ai_default(body: dict):
    try:
        model = body.get("model")
        effort = body.get("effort", "")
        if not isinstance(effort, str) or (effort and model is None):
            raise ValueError("Choose a model and a supported effort")
        if model is not None:
            if not isinstance(model, str) or not model.strip():
                raise ValueError("Choose a model")
            model = model.strip()
            connection = ai_connections.get(body.get("connection", ""))
            await validate_model(connection["provider"], model, connection["id"])
            if effort and effort not in await model_efforts(connection, model):
                raise ValueError("This model does not support that effort")
        ai_connections.set_default(body.get("connection", ""), model, effort)
        await ensure_chat_router()
        return ai_settings_result({"ok": True})
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return ai_settings_result({"error": str(exc)}, 400)


@app.get("/api/ai/chat-choice", dependencies=[Depends(local_ai_settings)])
async def api_ai_chat_choice(item_id: str):
    if not await ensure_chat_router():
        return chat_unavailable()
    try:
        data = ai_connections.load()
        accounts = [{"id": c["id"], "label": c.get("label"), "provider": c["provider"],
                     "service": ai_connections.PROVIDERS[c["provider"]]["label"],
                     "connected": bool(c.get("connected"))} for c in data["connections"]]
        choice = chat_router.sessions.choice(item_id)
        return ai_settings_result({"choice": choice, "accounts": accounts,
                                   "recent_models": chat_router.sessions.recent_models(choice["connection"]),
                                   "default": data.get("default"), "default_choice": data.get("model_choice", {})})
    except ValueError as exc:
        return ai_settings_result({"error": str(exc)}, 400)


@app.post("/api/ai/chat-choice", dependencies=[Depends(local_ai_settings)])
async def api_ai_set_chat_choice(body: dict):
    if not await ensure_chat_router():
        return chat_unavailable()
    item, connection, model, effort = (body.get(k) for k in ("item_id", "connection", "model", "effort"))
    if (not all(isinstance(v, str) for v in (item, connection, model, effort)) or not item
            or len(item) > len(DOCUMENT_CHAT_PREFIX) + MAX_DOCUMENT_PATH or not connection or connection == "default"):
        return ai_settings_result({"error": "Choose a chat and account."}, 400)
    sessions = chat_router.sessions
    try:
        selected = ai_connections.get(connection)
        previous = sessions.choice(item)
        await validate_model(selected["provider"], model, connection,
                             previous["model"] if connection == previous["connection"] else "")
        if selected["provider"] == "anthropic" and model.startswith("@"):
            if effort or model[1:] not in await model_efforts(selected, ""):
                raise ValueError("Claude's default model does not support that effort.")
        elif effort and (not model or effort not in await model_efforts(selected, model)):
            raise ValueError("This model does not support that effort.")
        # No await between the final checks and save: turns and approvals use the same event loop.
        ai_connections.get(connection)
        if chat_router.choice_locked(item):
            return ai_settings_result({"error": "Finish this chat's replies and approvals before changing AI."}, 409)
        if body.get("previous") != sessions.choice(item):
            return ai_settings_result({"error": "The chat selection changed. Review it and try again."}, 409)
        sessions.configure(item, connection, model, effort)
        sessions.remember_model(connection, selected["provider"], model)
        return ai_settings_result({"choice": sessions.choice(item)})
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return ai_settings_result({"error": str(exc)}, 400)


@app.post("/api/ai/operations", dependencies=[Depends(local_ai_settings)])
async def api_ai_operation(body: dict):
    key, operation = body.get("id"), body.get("operation")
    try:
        if operation == "install":
            if key not in ai_runtime.RUNTIMES:
                raise ValueError("Unknown runtime")
            if any(ai_backend.ACTIVE_CONNECTIONS.values()):
                raise ValueError("Wait for current AI turns to finish before repairing a runtime")
        elif operation in {"test", "login"}:
            connection = ai_connections.get(key)
            key = connection["id"]
            if operation == "login" and connection["auth"] == "system":
                raise ValueError("This connection uses your own Claude Code sign-in; run `claude` in a terminal to sign in")
            if operation == "login" and (ai_backend.ACTIVE_CONNECTIONS[key] or connection_affected(key)["pending_approvals"]):
                raise ValueError("Finish current turns and pending approvals before signing this account in again")
            if operation == "login" and connection["provider"] == "openai" and any(
                job.get("operation") == "login" and job.get("status") == "running"
                and ai_connections.get(other)["provider"] == "openai" for other, job in ai_settings.jobs.items()
            ):
                raise ValueError("Finish the other OpenAI sign-in before starting this one")
        else:
            raise ValueError("Unknown operation")
        if key in ai_settings.job_tasks and not ai_settings.job_tasks[key].done():
            return ai_settings_result({"error": "This operation is already running"}, 409)
        if operation == "install":
            ai_runtime.INSTALLING.add(key)
        elif operation == "login":
            ai_connections.update(key, tested=False, identity_revision=uuid.uuid4().hex)
        ai_settings.jobs[key] = {"status": "running", "operation": operation, "run_id": uuid.uuid4().hex}
        ai_settings.job_tasks[key] = asyncio.create_task(ai_settings.run_operation(key, operation))
        return ai_settings_result({"status": "running"}, 202)
    except ValueError as exc:
        return ai_settings_result({"error": str(exc)}, 400)


@app.post("/api/ai/operations/{key}/cancel", dependencies=[Depends(local_ai_settings)])
async def api_ai_cancel_test(key: str, body: dict):
    job = ai_settings.jobs.get(key)
    if not job or job["operation"] != "test":
        return ai_settings_result({"error": "Only connection tests can be cancelled"}, 409)
    if job.get("run_id") != body.get("run_id"):
        return ai_settings_result({"error": "This test has been replaced"}, 409)
    if job["status"] == "running":
        task = ai_settings.job_tasks[key]
        if not job.get("cancelling"):
            job["cancelling"] = True
            if job.get("started"):
                task.cancel()
        # A disconnected caller must not interrupt cleanup.
        await asyncio.wait({task})
    return ai_settings_result({"ok": True})


@app.post("/api/ai/terminal", dependencies=[Depends(local_ai_settings)])
async def api_ai_terminal(body: dict):
    runtime = body.get("id")
    if runtime not in ("claude", "pi"):
        return ai_settings_result({"error": "Unknown AI software"}, 400)
    if sys.platform != "darwin":
        return ai_settings_result({"error": "Opening Terminal is available on macOS"}, 400)
    binary = await asyncio.to_thread(ai_runtime.find, runtime)
    if not binary:
        return ai_settings_result({"error": "Install this AI software first"}, 400)
    if runtime in ai_runtime.INSTALLING:
        return ai_settings_result({"error": "Wait for installation to finish"}, 409)
    # Pass shell-quoted paths as data to a fixed AppleScript; never inject account credentials.
    command = f"cd -- {shlex.quote(str(paths.WORKSPACE))} && exec {shlex.quote(binary)}"
    script = '\n'.join(['on run argv', 'tell application "Terminal"', 'activate',
                        'do script (item 1 of argv)', 'end tell', 'return "opened"', 'end run'])
    result = await ai_settings.command_output("/usr/bin/osascript", "-e", script, command)
    if result.strip() != "opened":
        return ai_settings_result({"error": "Could not open Terminal; check macOS automation permissions and try again"}, 400)
    return ai_settings_result({"ok": True})


@app.post("/api/ai/connections/{connection_id}/change", dependencies=[Depends(local_ai_settings)])
async def api_ai_change(connection_id: str, body: dict):
    affected = connection_affected(connection_id)
    if (ai_backend.ACTIVE_CONNECTIONS[connection_id] or affected["pending_approvals"] or
            ai_settings.jobs.get(connection_id, {}).get("status") == "running"):
        return ai_settings_result({"error": "Finish current turns, setup operations and pending approvals before changing this connection"}, 409)
    try:
        changed = ai_connections.change(connection_id, body)
        ai_settings.jobs.pop(connection_id, None)
        return ai_settings_result(changed)
    except ValueError as exc:
        return ai_settings_result({"error": str(exc)}, 400)
    except Exception:
        return ai_settings_result({"error": "Could not update the OS credential store; unlock it and retry"}, 400)


@app.post("/api/ai/connections/{connection_id}/disconnect", dependencies=[Depends(local_ai_settings)])
async def api_ai_disconnect(connection_id: str):
    if ai_backend.ACTIVE_CONNECTIONS[connection_id] or ai_settings.jobs.get(connection_id, {}).get("status") == "running":
        return ai_settings_result({"error": "Wait for this account's current turn or setup operation to finish"}, 409)
    try:
        connection = ai_connections.get(connection_id, connected=False)
        affected = connection_affected(connection_id)
        if connection["auth"] == "cli":
            binary = ai_runtime.find(ai_connections.engine(connection["provider"]))
            if not binary:
                raise ValueError("Repair the runtime before signing this account out")
        cleanup = connection["auth"] in ("api_key", "cli")
        ai_connections.update(connection_id, connected=False, tested=False, credential_cleanup_pending=cleanup)
        if connection["auth"] == "api_key":
            ai_connections.forget_credential(connection)
        ai_settings.jobs.pop(connection_id, None)
        if connection["auth"] == "cli":
            env = ai_backend.connection_env(connection)
            args = [binary, "auth", "logout"] + (["openai"] if connection["provider"] == "openai" else [])
            ai_settings.jobs[connection_id] = {"operation": "disconnect", "status": "running"}
            try:
                proc = await asyncio.create_subprocess_exec(*args, env=env, cwd=env["PI_CODING_AGENT_DIR"],
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
                try:
                    await asyncio.wait_for(proc.wait(), 20)
                    if proc.returncode:
                        raise ValueError("The account could not sign out; retry")
                finally:
                    await ai_backend.terminate(proc)
            finally:
                ai_settings.jobs.pop(connection_id, None)
        if cleanup:
            ai_connections.update(connection_id, credential_cleanup_pending=False)
        return ai_settings_result({"ok": True, "affected": affected})
    except ValueError as exc:
        return ai_settings_result({"error": str(exc)}, 400)
    except Exception:
        return ai_settings_result({"error": "The credential store could not remove this key; unlock it and retry"}, 400)


@app.get("/api/runtime-options")
async def api_runtime_options():
    return JSONResponse(await available_runtime_options())


@app.get("/api/tasks/{task_id}")
async def api_task(task_id: str):
    state = runner.get_state(task_id)
    if not state:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(state)


@app.get("/api/tasks/{task_id}/skill")
async def api_task_skill(task_id: str):
    """Preview a configured worker's skill using the runner's lookup order."""
    task = load_tasks_map().get(task_id)
    if task is None:
        return JSONResponse({"error": "Worker not found"}, status_code=404)
    return skill_preview(task.skill, task.dir)


def skill_preview(skill: str, working_dir) -> JSONResponse:
    try:
        files = skill_files(skill, working_dir)
        if not files:
            return JSONResponse({"error": "SKILL.md not found"}, status_code=404)
        candidate = files[0]
        _, content, _ = read_document(candidate.parent.parent, f"{skill}/SKILL.md")
        extension = skills.extension_file(skill, paths.WORKSPACE, paths.CORE_SKILLS_DIR)
        if extension:
            content += "\n\n## Workspace extension\n\n" + skills.read_small(extension).decode("utf-8")
    except (OSError, ValueError):
        return JSONResponse({"error": "SKILL.md could not be previewed; it must be UTF-8 Markdown within its skill root and under 2 MB"}, status_code=400)
    return JSONResponse({"skill": skill, "content": content}, headers={"Cache-Control": "no-store"})


@app.get("/api/commands/targets", dependencies=[Depends(local_ai_settings)])
async def api_command_targets():
    catalogue = await asyncio.to_thread(commands.targets, paths.WORKSPACE, paths.CORE_SKILLS_DIR)
    catalogue["workers"] = runner.get_states()
    return JSONResponse(catalogue, headers={"Cache-Control": "no-store"})


@app.get("/api/skills/unscheduled")
async def api_unscheduled_skills():
    """Workspace skills that no worker runs yet, so the Workers page can offer to schedule them."""
    tasks = load_tasks_map().values()
    skills = await asyncio.to_thread(unscheduled_skills, tasks)
    return JSONResponse({"skills": skills}, headers={"Cache-Control": "no-store"})


@app.get("/api/skills/{skill}/skill")
async def api_workspace_skill(skill: str):
    """Preview one of the workspace's own skills; global and unknown names are refused."""
    if skill not in await asyncio.to_thread(workspace_skills, paths.WORKSPACE):
        return JSONResponse({"error": "Skill not found in this workspace"}, status_code=404)
    return skill_preview(skill, paths.WORKSPACE)


@app.post("/api/tasks/{task_id}/settings")
async def api_task_settings(task_id: str, body: dict, request: Request):
    """Persist changes from the worker settings form."""
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid request"}, status_code=400)
    if "connection" in body or "unrestricted" in body:
        local_ai_settings(request)
    try:
        if isinstance(body.get("connection_model"), str) and body["connection_model"].strip():
            existing = runner.get_state(task_id)
            chosen = body["connection"] if isinstance(body.get("connection"), str) else (existing or {}).get("connection", "")
            if existing:
                connection = ai_connections.get("" if chosen == "default" else chosen, connected=False)
                current = existing.get("model", "") if chosen == existing.get("connection", "") else ""
                await validate_model(connection["provider"], body["connection_model"].strip(), connection["id"], current)
        state = runner.set_settings(task_id, body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    if state is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(state)


@app.delete("/api/tasks/{task_id}")
async def api_task_delete(task_id: str):
    """Fire a worker: remove it from tasks.yaml with its caches, state and 1:1 chat.
    Its skill and anything it wrote to the workspace stay."""
    try:
        removed = runner.remove(task_id)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    if not removed:
        return JSONResponse({"error": "not found"}, status_code=404)
    if chat_router is not None:
        chat_router.forget(f"{WORKER_CHAT_PREFIX}{task_id}")
        attachments.remove(UPLOADS_DIR, f"{WORKER_CHAT_PREFIX}{task_id}")
    return JSONResponse({"removed": True})


@app.post("/api/tasks/{task_id}/command/{proposal_id}", dependencies=[Depends(local_ai_settings)])
async def api_review_worker_command(task_id: str, proposal_id: str):
    try:
        result = await runner.review_command(task_id, proposal_id, admitted=lambda: not shutting_down)
    except ValueError as exc:
        return ai_settings_result({"error": str(exc)}, 409)
    except OSError:
        return ai_settings_result({"error": "Could not save the command review. Check Terminal and the worker status."}, 500)
    return ai_settings_result({"result": result})


@app.post("/api/tasks/{task_id}/run")
async def api_task_run(task_id: str):
    """Trigger an immediate run of a task, bypassing its interval gate."""
    if not runner.trigger(task_id):
        return JSONResponse({"error": "not found"}, status_code=404)
    state = runner.get_state(task_id) or {}
    return JSONResponse({"triggered": True, "status": "running" if state.get("status") == "running" else "queued"})


@app.post("/api/tasks/{task_id}/cancel")
async def api_task_cancel(task_id: str):
    """Drop a queued manual run before it starts."""
    if runner.get_state(task_id) is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    if not runner.cancel_queued(task_id):
        return JSONResponse({"error": "not queued"}, status_code=409)
    return JSONResponse({"cancelled": True})


@app.post("/api/tasks/{task_id}/runs/{run_id}/cancel", dependencies=[Depends(same_origin_upload)])
async def api_cancel_worker_run(task_id: str, run_id: str):
    try:
        error = await runner.cancel_run(task_id, run_id)
    except OSError as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)
    if error:
        return JSONResponse({"error": error}, status_code=409)
    return {"cancelled": True}


@app.post("/api/board/chat/{run_id}/cancel", dependencies=[Depends(same_origin_upload)])
async def api_cancel_chat_turn(run_id: str, body: dict):
    item_id = body.get("item_id")
    if not chat_router or not isinstance(item_id, str):
        return JSONResponse({"error": "Conversation unavailable."}, status_code=404)
    if error := await chat_router.cancel_turn(item_id, run_id):
        return JSONResponse({"error": error}, status_code=409)
    return {"cancelled": True}


@app.get("/api/activity")
async def api_activity(limit: int = 50):
    """Recent AI spawns (newest last). Snapshot for first paint / no-SSE clients."""
    return JSONResponse(activity.recent(limit))


@app.post("/api/usage")
async def api_usage(body: dict):
    """Record coarse local product interactions without content or item identifiers."""
    try:
        product_usage.record(body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"recorded": True})


@app.get("/api/activity/stream")
async def api_activity_stream():
    """Live SSE feed of every AI spawn: replays recent, then streams changes."""
    q = activity.subscribe()

    async def gen():
        try:
            for entry in activity.recent(50):
                yield f"data: {json.dumps(entry)}\n\n"
            while True:
                entry = await q.get()
                yield f"data: {json.dumps(entry)}\n\n"
        finally:
            activity.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/activity/{activity_id}")
async def api_activity_entry(activity_id: str):
    entry = activity.get(activity_id)
    if entry is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(entry)


@app.get("/api/activity/{activity_id}/transcript")
async def api_activity_transcript(activity_id: str):
    entry = activity.get(activity_id)
    if entry is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    session_id = entry.get("session_id", "")
    if not valid_session_id(session_id):
        return JSONResponse({"error": "no session"}, status_code=404)
    if entry.get("connection_id"):
        turns = ai_backend.transcript(entry["connection_id"], entry.get("backend", ""), session_id,
                                      entry.get("workspace", ""))
        resume = "Continue this conversation in Roosta using its original connection"
    elif entry.get("backend") == ai_backend.CLAUDE or claude_session_exists(session_id):  # runs from before connections
        turns = read_claude_transcript(session_id)
        resume = f"cd {shlex.quote(str(paths.WORKSPACE))} && claude --resume {session_id}"
    else:
        turns = read_cursor_transcript(session_id)
        resume = f"agent --resume {session_id}"
    return JSONResponse({
        "activity_id": activity_id,
        "session_id": session_id,
        "turns": turns,
        "outcome": entry.get("summary") or transcript_outcome(turns),
        "resume_command": resume,
    })


def transcript_outcome(turns: list[dict]) -> str:
    """Recover the last assistant <task-output> summary for activity rows without an outcome."""
    for turn in reversed(turns):
        if turn.get("role") == "assistant" and "<task-output>" in turn.get("text", ""):
            return outcome_summary(parse_task_output(turn["text"]), "")
    return ""


@app.get("/")
async def index(request: Request):
    """The Assistant is the landing page; a ?task= deep link still opens the Skill runner."""
    if request.url.query:
        return RedirectResponse(f"/runner?{request.url.query}", status_code=307)
    return RedirectResponse("/assistant", status_code=307)


# --- Custom pages (see pages.py) ---


@app.get("/api/pages")
async def api_pages():
    return JSONResponse(await asyncio.to_thread(pages.custom_pages))


@app.get("/api/workspace/files")
async def api_workspace_files(glob: str = "**/*.md"):
    """Read-only: Markdown files matching a glob, with frontmatter, for custom pages."""
    try:
        files = await asyncio.to_thread(pages.workspace_files, glob)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(jsonable_encoder(files), headers={"Cache-Control": "no-store"})


@app.get("/api/pages/{name}/data/{file}")
async def api_page_data(name: str, file: str):
    """JSON a scheduled skill wrote for a page, from .office/state/pages/<name>/<file>."""
    if not pages.PAGE_NAME.fullmatch(name) or not file.endswith(".json"):
        return JSONResponse({"error": "not found"}, status_code=404)
    target = pages.contained(pages.PAGE_DATA_DIR / name, file)
    if target is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(target, media_type="application/json", headers={"Cache-Control": "no-store"})


@app.get("/pages/{name}/{asset:path}")
async def custom_page(name: str, asset: str = ""):
    if not pages.PAGE_NAME.fullmatch(name):
        return JSONResponse({"error": "not found"}, status_code=404)
    target = pages.contained(paths.PAGES_DIR / name, asset or "index.html")
    if target is None or target.suffix.lower() not in pages.PAGE_TYPES:
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(target, media_type=pages.PAGE_TYPES[target.suffix.lower()],
                        headers={"Cache-Control": "no-cache"})


@app.get("/pages/{name}")
async def custom_page_root(name: str):
    return RedirectResponse(f"/pages/{name}/")


@app.get("/api/office/cast")
async def api_office_cast():
    return JSONResponse(office.office_cast())


@app.get("/api/profile")
async def api_profile():
    """Who Roosta works for, from PROFILE.md, so pages can say their name."""
    return JSONResponse(profile.load().public())


@app.get("/api/chat-ideas")
async def api_chat_ideas():
    """Workspace-specific ideas for a new chat; an empty list means use the page's own."""
    return JSONResponse(load_chat_ideas(CHAT_IDEAS_FILE), headers={"Cache-Control": "no-store"})


@app.get("/runner")
async def runner_page():
    return FileResponse(pages.page_file("index"))


def board_doc() -> dict:
    """The assistant task's last board, normalised."""
    state = runner.get_state("assistant") or {}
    return normalise_board_doc(state.get("last_output", {}).get("details", {}))


def live_lanes(states: list[dict]) -> tuple[list[dict], list[dict]]:
    """Every source's cards in the active and later lanes, minus closed and snoozed ones."""
    return board_lanes(board_doc()["items"], states, board)


@app.get("/api/board")
async def api_board(threads: str = "", thread: Annotated[list[str] | None, Query()] = None):
    """Cached assistant output for the rail + done-today, plus agent health.

    Handled items (AI-solved or user-closed) are filtered out of the rail
    immediately and surfaced as done_today, so a resolved item disappears
    without waiting for the next assistant pass.
    """
    state = runner.get_state("assistant")
    doc = board_doc()
    states = runner.get_states()
    handled = board.handled()
    doc["items"], doc["later"] = live_lanes(states)
    try:
        raised = board.record_raised([item["id"] for item in doc["items"] + doc["later"] if item.get("id")])
    except (OSError, ValueError):
        raised = board.raised()  # A damaged ancillary store must not prevent displaying the board.
    attach_raised_at(doc["items"], raised)
    attach_raised_at(doc["later"], raised)
    done = [{"text": v.get("result", ""), "at": v.get("at", "")}
            for v in sorted(handled.values(), key=lambda v: v.get("at", ""), reverse=True)]
    doc["done_today"] = done + doc.get("done_today", [])
    doc["closed"] = recently_closed(handled, chat_router)
    conversation_ids = [
        item["id"] for item in doc["items"] + doc["later"]
    ] + standing_thread_ids(threads, thread)
    histories = chat_router.conversation_histories() if chat_router else history_store.read_all()
    topics = topic_store.read()
    chat_histories = {
        item_id: history
        for item_id in conversation_ids
        if (history := histories.get(item_id))
    }
    return JSONResponse({
        "status": (state or {}).get("status", "idle"),
        "last_run": (state or {}).get("last_run", ""),
        "agent_up": await ai_runtime.cancellable_readiness(ai_backend.connection_available),
        "ai_backend": ai_backend.label(),
        "health": {**board_health(states), "restart_pending": restart_pending()},
        "chat_progress": chat_router.active_progress if chat_router else {},
        "active_chat_ids": chat_router.active_items() if chat_router else [],
        "sending_chat_ids": chat_router.sending_items() if chat_router else [],
        "chat_histories": chat_histories,
        "chat_contexts": {
            key: {"boundaries": record.get("boundaries", []), "refreshed_at": record.get("refreshed_at")}
            for key in conversation_ids if isinstance(record := topics.get(key), dict)
            and (record.get("boundaries") or record.get("refreshed_at"))
        },
        "chats": chat_list(histories, archived_chats(ARCHIVED_CHATS_FILE)),
        "pending_approvals": chat_router.pending_approvals() if chat_router else {},
        "document": doc,
    })


@app.get("/api/board/count")
async def api_board_count():
    """Rail item count for the nav badge, with the same lanes as api_board."""
    handled = board.handled()
    items, later = live_lanes(runner.get_states())
    today = datetime.now(timezone.utc).date().isoformat()
    # notes/later/done feed the Office whiteboard kanban
    notes = [{"title": i.get("title", ""), "owner": i.get("action_owner", "assistant"),
              "type": i.get("action_type", ""), "new": bool(i.get("new"))} for i in items]
    return JSONResponse({"items": len(items), "notes": notes, "later": len(later),
                         "done": sum(str(v.get("at", "")).startswith(today) for v in handled.values())})


@app.post("/api/board/refresh")
async def api_board_refresh():
    if not runner.trigger("assistant"):
        return JSONResponse({"error": "assistant task not configured"}, status_code=404)
    state = runner.get_state("assistant") or {}
    return JSONResponse({"triggered": True, "status": "running" if state.get("status") == "running" else "queued"})


@app.post("/api/notify")
async def api_notify(body: dict):
    """Let a skill push a notification straight onto the board.

    Minimal shape: {title, body?, id?, url?, due?}. It becomes a board item with
    new=true, so the desktop notifier fires it (deduped by id) and the board
    shows it on its next poll. Closing it on the board removes it.

    With a `due` (ISO-8601, timezone-aware, in the future), it is instead saved
    as a durable, file-backed reminder that survives a restart and only surfaces
    when due - so a one-line curl can schedule a reminder, not just ping now.
    """
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid request"}, status_code=400)
    title = str(body.get("title", "")).strip()[:120]
    if not title:
        return JSONResponse({"error": "need title"}, status_code=400)
    if body.get("due") is not None:
        due = normalise_defer_until(body.get("due"))
        if due is None:
            return JSONResponse({"error": "invalid due time"}, status_code=400)
        reminder_id = board.add_reminder(
            title, str(body.get("body", "")).strip(), due)
        return JSONResponse({"ok": True, "id": reminder_id, "due": due})
    item_id = str(body.get("id") or f"notify-{uuid.uuid4().hex[:8]}")
    url = str(body.get("url", "")).strip()
    links = [{"label": str(body.get("label", "Open"))[:40], "url": url}] \
        if url.startswith("http") else []
    item = {
        "id": item_id, "project_ref": None, "title": title,
        "why": clip_body(body.get("body", "")),
        "situation": str(body.get("situation", "")).strip(),
        "opening_move": str(body.get("opening_move", "Take a look")).strip()[:200],
        "action_owner": "user", "action_label": "Review",
        "action_type": str(body.get("action_type", "task"))[:20],
        "links": links, "new": True,
    }
    push_notification(item)
    return JSONResponse({"ok": True, "id": item_id})


def _current_board_item(item_id: str) -> dict | None:
    """Resolve one board item across all sources, closed and snoozed included, or None."""
    active, later = collect_board_items(board_doc()["items"], runner.get_states(), board)
    return next((i for i in active + later if i["id"] == item_id), None)


def chat_context(item_id: str) -> dict | None:
    """The item a turn needs for an existing conversation chosen outside the board page (Telegram)."""
    if item_id in {SETUP_ITEM_ID, AI_SETUP_ITEM_ID} or item_id.startswith(HIRE_CHAT_PREFIX):
        return None
    if is_general_chat_id(item_id):
        return {**GENERAL_CHAT_ITEM, "id": item_id}
    if item_id.startswith(DOCUMENT_CHAT_PREFIX):
        return document_chat_item(item_id)
    if item_id.startswith(WORKER_CHAT_PREFIX):
        return worker_chat_item(item_id, load_tasks_map(), runner.get_state(item_id[len(WORKER_CHAT_PREFIX):]),
                                activity.recent(ActivityLog.MAX))
    return _current_board_item(item_id) or (chat_router.known_item(item_id) if chat_router else None)


@app.post("/api/board/close")
async def api_board_close(body: dict):
    """Explicitly close an item (the user's call). Drops it from the rail now and
    the assistant task suppresses it next pass. A snapshot of the item is stored so
    it can be reviewed and revived from the Recently closed list."""
    if not isinstance(body, dict) or "item_id" not in body:
        return JSONResponse({"error": "need item_id"}, status_code=400)
    item_id = str(body["item_id"])
    snapshot = _current_board_item(item_id) or (chat_router.known_item(item_id) if chat_router else None)
    try:
        warning = board.mark_handled(item_id, str(body.get("result", "Closed by " + profile.load().user)), snapshot)
    except (OSError, ValueError):
        return JSONResponse({"error": "Could not save the closed card."}, status_code=500)
    return JSONResponse({"closed": True, **({"warning": warning} if warning else {})})


@app.post("/api/board/reopen")
async def api_board_reopen(body: dict):
    """Revive a recently closed item. Drops it from the handled store and, using
    its stored snapshot, pushes it back onto the rail under its original id so the
    conversation thread is preserved. If the assistant task still produces it, the
    un-handle alone suffices and the pushed copy is skipped as a duplicate."""
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid request"}, status_code=400)
    item_id = str(body.get("item_id", "")).strip()
    if not item_id or len(item_id) > 200:
        return JSONResponse({"error": "need valid item_id"}, status_code=400)
    if item_id not in board.handled():
        return JSONResponse({"error": "item not closed"}, status_code=404)
    snapshot = board.unhandle(item_id)
    if snapshot:
        item = normalise_board_doc({"items": [{**snapshot, "id": item_id}]})["items"][0]
        item["title"] = item["title"] or "Reopened item"
        item["opening_move"] = item["opening_move"] or "Take a look"
        item["new"] = True
        push_notification(item)
    return JSONResponse({"reopened": True, "restored": bool(snapshot)})


@app.post("/api/board/snooze")
async def api_board_snooze(body: dict):
    """Park a current item until an allowlisted future point."""
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid request"}, status_code=400)
    item_id = str(body.get("item_id", "")).strip()
    preset = str(body.get("preset", "")).strip()
    if not item_id or len(item_id) > 200:
        return JSONResponse({"error": "need valid item_id"}, status_code=400)
    try:
        until = snooze_deadline(preset)
    except ValueError:
        return JSONResponse({"error": "unknown snooze preset"}, status_code=400)
    active_items, _ = live_lanes(runner.get_states())
    if not any(item["id"] == item_id for item in active_items):
        return JSONResponse({"error": "item not found"}, status_code=404)
    board.snooze(item_id, until)
    return JSONResponse({"snoozed": True, "until": until})


@app.post("/api/board/unsnooze")
async def api_board_unsnooze(body: dict):
    """Bring a parked item back into the active queue now."""
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid request"}, status_code=400)
    item_id = str(body.get("item_id", "")).strip()
    if not item_id or len(item_id) > 200:
        return JSONResponse({"error": "need valid item_id"}, status_code=400)
    board.unsnooze(item_id)
    return JSONResponse({"unsnoozed": True})


def _chat_origin(request: Request | None) -> ChatOrigin:
    if request is None:
        return ChatOrigin.UNKNOWN
    try:
        local_ai_settings(request)
    except HTTPException:
        return ChatOrigin.REMOTE
    if (request.url.hostname not in LOCAL_HOSTS or len(request.headers.getlist("host")) != 1
            or request.headers.getlist("origin") != [f"{request.url.scheme}://{request.url.netloc}"]
            or request.headers.getlist("sec-fetch-site") != ["same-origin"]
            or "forwarded" in request.headers or "x-forwarded-for" in request.headers):
        return ChatOrigin.UNKNOWN
    return ChatOrigin.LOOPBACK_BROWSER


@app.post("/api/board/chat")
async def api_board_chat(body: dict, request: Request = None):
    if chat_router is None and not await ensure_chat_router():
        return chat_unavailable()
    if not isinstance(body, dict) or "item_id" not in body:
        return JSONResponse({"error": "need item_id"}, status_code=400)
    if "attempt_id" in body:
        attempt_id = body["attempt_id"]
        if not isinstance(attempt_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", attempt_id):
            return JSONResponse({"error": "Invalid attempt ID."}, status_code=400)
    else:
        attempt_id = uuid.uuid4().hex
    item_id = str(body["item_id"])
    if item_id == AI_SETUP_ITEM_ID or (
        (setup_item(board) or {}).get("id") == AI_SETUP_ITEM_ID
        and (item_id == SETUP_ITEM_ID or not chat_router.sessions.has_item(item_id)
             or (not chat_router.sessions.get(item_id) and not chat_router.known_item(item_id)))
    ):
        return JSONResponse({"error": "Choose a default AI account in Settings and finish its software and model setup.",
                             "settings_url": "/settings#account-setup"}, status_code=503)
    submitted_document = None
    if is_general_chat_id(item_id):
        item = {**GENERAL_CHAT_ITEM, "id": item_id}
    elif item_id.startswith(DOCUMENT_CHAT_PREFIX):
        # Likewise a document thread is opened from the viewer, not the rail.
        if len(item_id) > len(DOCUMENT_CHAT_PREFIX) + MAX_DOCUMENT_PATH:
            return JSONResponse({"error": "document not found"}, status_code=404)
        if "invocation" in body and body.get("draft_token") is not None:
            relative = markdown_path(item_id[len(DOCUMENT_CHAT_PREFIX):])
            if relative:
                submitted_document = DOCUMENT_CHAT_PREFIX + relative
        # Check the submitted link's receipt before following its current target.
        item = None if submitted_document else document_chat_item(item_id)
        if item is None and not submitted_document:
            return JSONResponse({"error": "document not found"}, status_code=404)
    elif item_id.startswith(WORKER_CHAT_PREFIX):
        # Resolve the current worker after checking the stable ID for a replay.
        item = {"id": item_id}
    elif item_id.startswith(HIRE_CHAT_PREFIX):
        # New worker on the Workers page: design a skill and put it on the schedule.
        item = hire_chat_item(item_id)
        if item is None:
            return JSONResponse({"error": "invalid chat id"}, status_code=404)
    else:
        # The assistant task drops items it considers resolved, capped out or aged
        # off, but the user may still be mid-conversation about one. Continue the
        # existing thread rather than 404ing a live chat off the board.
        item = _current_board_item(item_id) or chat_router.known_item(item_id)
        if item is None:
            return JSONResponse({"error": "item not found"}, status_code=404)

    if "invocation" in body:
        local_ai_settings(request)
        item_id = submitted_document or item["id"]
        # Skill selection is a one-turn route, including in an existing conversation.
        # Project refresh remains a fresh-chat action. Never queue an explicit invocation.
        fresh_only = isinstance(body["invocation"], dict) and "project" in body["invocation"]
        token = body.get("draft_token")
        receipt = None
        if token is not None:
            if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", token):
                return JSONResponse({"error": "Invalid draft token."}, status_code=400)
            submitted = [body.get(key) for key in ("message", "invocation", "context_paths", "uploads")]
            digest = hashlib.sha256(json.dumps(submitted, sort_keys=True).encode()).hexdigest()
            receipt = f"{token}:{digest}"

        def invocation_guard():
            conflict = chat_router.invocation_conflict(item_id, submitted_document, token, receipt,
                                                       body["invocation"]["project"] if fresh_only else None)
            if conflict:
                status, payload, headers = conflict
                return Response(status_code=204) if payload is None else JSONResponse(payload, status_code=status,
                                                                                      headers=headers)

        if response := invocation_guard():
            return response
        if submitted_document:
            item = document_chat_item(submitted_document)
            if item is None:
                return JSONResponse({"error": "document not found"}, status_code=404)
            if item_id != item["id"]:
                item_id = item["id"]
                if response := invocation_guard():
                    return response
    if body.get("canonical_document") is True and item["id"] != body["item_id"]:
        return JSONResponse({"error": "The document path changed. Reopen the document to start its chat."}, status_code=409)
    if item_id.startswith(WORKER_CHAT_PREFIX):
        # A 1:1 with a worker, opened from its Office dossier or its Workers row.
        item = worker_chat_item(item_id, load_tasks_map(),
                                runner.get_state(item_id[len(WORKER_CHAT_PREFIX):]),
                                activity.recent(ActivityLog.MAX))
        if item is None:
            return JSONResponse({"error": "worker not found"}, status_code=404)
    if "context_paths" in body and "invocation" not in body:
        try:
            documents = await asyncio.to_thread(context_documents, paths.WORKSPACE, body["context_paths"])
        except (OSError, UnicodeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        item = {**item, "context_documents": documents}
    if "uploads" in body:
        try:
            files = await asyncio.to_thread(attachments.describe, UPLOADS_DIR, str(body["item_id"]), body["uploads"])
        except FileNotFoundError:
            return JSONResponse({"error": "Attachment not found. Add it again."}, status_code=400)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if files:
            workspace = paths.WORKSPACE.resolve()
            item = {**item, "uploaded_files": [
                {**{key: file[key] for key in ("id", "name", "size", "image")},
                 "path": Path(file["path"]).relative_to(workspace).as_posix()
                         if Path(file["path"]).is_relative_to(workspace) else file["path"]}
                for file in files]}
    turn_options = {"origin": _chat_origin(request)}
    if "invocation" in body:
        submission_id = request.headers.get("Roosta-Submission-Id")
        if submission_id is not None:
            if not re.fullmatch(r"[a-f0-9]{32}", submission_id):
                return JSONResponse({"error": "Invalid submission ID."}, status_code=400)
            turn_options["submission_id"] = submission_id
        message = body.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 16000:
            return JSONResponse({"error": "Provide a task or context (up to 16000 characters)."}, status_code=400)
        try:
            selected = await asyncio.to_thread(commands.invocation, body["invocation"], paths.WORKSPACE,
                                              paths.CORE_SKILLS_DIR, body.get("context_paths", []))
        except (ValueError, OSError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        # Re-check after catalogue IO: simultaneous activations must not queue a second invocation.
        if response := invocation_guard():
            return response
        if receipt:
            selected["invocation_receipt"] = receipt
            if submitted_document:
                selected["invocation_document"] = submitted_document
            if fresh_only:
                selected["invocation_project"] = body["invocation"]["project"]
        if item.get("voice"):
            selected["voice"] = item["voice"] + "\n\n" + selected["voice"]
        item = {**item, **selected}
    item = {**item, "attempt_id": attempt_id}
    if item["id"].startswith(DOCUMENT_CHAT_PREFIX) and body["item_id"] != item["id"]:
        item["submitted_item_id"] = body["item_id"]
    try:
        handle = chat_router.start_turn(item["id"], item, str(body.get("message", "")), **turn_options)
    except ChatShuttingDown as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    if handle.queued:
        return JSONResponse({"queued": True, "position": handle.position}, status_code=202)

    events = handle.events
    if events is None:
        return JSONResponse({"error": "chat could not start"}, status_code=500)

    initial_progress = None
    if "invocation" in body:
        # The producer announces progress before it resolves the account or records the task.
        while True:
            event = await events.get()
            if event["kind"] == "invocation_accepted":
                break
            if event["kind"] == "progress":
                initial_progress = event
            else:
                reason = event.get("payload", {}).get("reason") or "Invocation could not start."
                failure = event.get("invocation_failure", {})
                headers = {"Roosta-Invocation-Receipt": token} if failure and token else None
                return JSONResponse({"error": reason, **failure}, status_code=503, headers=headers)

    async def gen():
        if initial_progress:
            # The composer needs the accepted turn's run ID for Cancel reply.
            yield f"data: {json.dumps(initial_progress)}\n\n"
        while True:
            ev = await events.get()
            yield f"data: {json.dumps(ev)}\n\n"
            if ev.get("kind") == "_close":
                break

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/api/board/chat/upload", dependencies=[Depends(same_origin_upload)])
async def api_board_chat_upload(request: Request, item_id: str = "", name: str = ""):
    """Store one raw-body file for a conversation; the chat send references it by id."""
    if not item_id or len(item_id) > attachments.MAX_ITEM_ID:
        return JSONResponse({"error": "need valid item_id"}, status_code=400)
    too_big = JSONResponse({"error": "File exceeds the 20 MB upload limit."}, status_code=413)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > attachments.MAX_UPLOAD_BYTES:
        return too_big
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > attachments.MAX_UPLOAD_BYTES:
            return too_big
    try:
        saved = await asyncio.to_thread(attachments.save, UPLOADS_DIR, item_id, name, bytes(data))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(saved)


@app.get("/api/board/chat/upload/{upload_id}")
async def api_board_chat_upload_get(upload_id: str, item_id: str = ""):
    """Serve an upload back: sniffed images inline, everything else as a download."""
    try:
        name, data = await asyncio.to_thread(attachments.download, UPLOADS_DIR, item_id, upload_id)
    except ValueError:
        return JSONResponse({"error": "invalid attachment"}, status_code=400)
    except FileNotFoundError:
        return JSONResponse({"error": "attachment not found"}, status_code=404)
    kind = attachments.image_type(data[:16])
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"}
    if not kind:
        headers["Content-Disposition"] = f'attachment; filename="{attachments.safe_name(name)}"'
    return Response(data, media_type=kind or "application/octet-stream", headers=headers)


@app.post("/api/chats/context")
async def api_chat_context(body: dict):
    item_id, mode = body.get("item_id"), body.get("mode")
    revision, handoff = body.get("revision"), body.get("handoff", "")
    if (not isinstance(item_id, str) or not 0 < len(item_id) <= attachments.MAX_ITEM_ID
            or item_id.startswith(HIRE_CHAT_PREFIX) or item_id == AI_SETUP_ITEM_ID
            or mode not in ("preview", "fresh", "summary")
            or not isinstance(handoff, str) or len(handoff) > 8000
            or (mode == "summary" and not handoff.strip())
            or (mode != "preview" and not isinstance(revision, str))):
        return JSONResponse({"error": "Invalid conversation or handoff."}, status_code=400)
    if chat_router is None and not await ensure_chat_router():
        return chat_unavailable()
    try:
        result = chat_router.reset_context(item_id, mode, revision, handoff)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (ValueError, OSError):
        return JSONResponse({"error": "Could not read or save the conversation."}, status_code=500)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/api/chats/archive")
async def api_chats_archive(body: dict):
    """Hide a chat from the Chats tab. History is kept; new activity brings it back."""
    item_id = str((body or {}).get("item_id", "")).strip() if isinstance(body, dict) else ""
    if not is_chat_id(item_id):
        return JSONResponse({"error": "need a chat id"}, status_code=400)
    if not history_store.read(item_id):
        return JSONResponse({"archived": False})
    title = body.get("title")
    save_chat_state(ARCHIVED_CHATS_FILE, archived_chats(ARCHIVED_CHATS_FILE, strict=True), item_id, {
        "closed_at": datetime.now(timezone.utc).isoformat(),
        "title": title.strip()[:200] if isinstance(title, str) else "",
    })
    return JSONResponse({"archived": True})


@app.get("/api/chats/archived")
async def api_chats_archived():
    histories = history_store.read_all()
    return JSONResponse(chat_list(histories, archived_chats(ARCHIVED_CHATS_FILE, strict=True), limit=50, closed=True),
                        headers={"Cache-Control": "no-store"})


@app.post("/api/chats/restore")
async def api_chats_restore(body: dict):
    item_id = str(body.get("item_id") or "").strip()
    if not is_chat_id(item_id):
        return JSONResponse({"error": "need a chat id"}, status_code=400)
    archived = archived_chats(ARCHIVED_CHATS_FILE, strict=True)
    if item_id not in archived or not history_store.read(item_id):
        return JSONResponse({"error": "Chat is unavailable."}, status_code=404)
    save_chat_state(ARCHIVED_CHATS_FILE, archived, item_id, {"restored_at": datetime.now(timezone.utc).isoformat()})
    return JSONResponse({"restored": True})


@app.post("/api/board/chat/{run_id}/approve", dependencies=[Depends(local_ai_settings)])
async def api_board_approve(run_id: str, body: dict):
    if chat_router is None and not await ensure_chat_router():
        return chat_unavailable()
    approved = body.get("approved")
    if not isinstance(approved, bool):
        return JSONResponse({"error": "approved must be a boolean"}, status_code=400)
    edit = body.get("edit")
    result = await chat_router.approve(run_id, approved, edit)
    return JSONResponse(result, status_code=200 if result.get("ok") else 409)


@app.api_route("/api/workspace/document-source", methods=["GET", "PUT"], dependencies=[Depends(local_ai_settings)])
async def api_document_source(request: Request, path: str = Query(max_length=500)):
    revision = content = None
    if request.method == "PUT":
        match = re.fullmatch(r'"([a-f0-9]{64})"', request.headers.get("if-match", ""))
        if not match:
            raise HTTPException(400, "Reopen the document to obtain a valid revision.")
        revision = match[1]
        if request.headers.get("content-type", "").split(";")[0] != "text/plain":
            raise HTTPException(415, "Send UTF-8 plain text.")
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > document_editor.MAX_DOCUMENT_BYTES:
                raise HTTPException(413, "The editor supports documents up to 2 MB.")
            content.extend(chunk)
    try:
        result = await asyncio.to_thread(document_editor.edit_document, paths.WORKSPACE, path, revision, content)
    except document_editor.EditError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status, headers={"Cache-Control": "no-store"})
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.get("/api/workspace/document")
async def api_workspace_document(path: str = "", visible: bool = False):
    """Return one validated workspace document (Markdown, or plain text as source)."""
    try:
        if visible:
            canonical, text, _ = read_document(paths.WORKSPACE, path)
            body, properties = split_front_matter(text)
            return JSONResponse({"path": canonical.as_posix(), "title": markdown_title(text, canonical.stem),
                                 "content": body, "properties": properties}, headers={"Cache-Control": "no-store"})
        document = resolve_workspace_text(path)
    except ValueError:
        return JSONResponse({"error": "invalid document path"}, status_code=400)
    except FileNotFoundError:
        return JSONResponse({"error": "document not found"}, status_code=404)
    if document.stat().st_size > 2 * 1024 * 1024:
        return JSONResponse({"error": "document is too large"}, status_code=413)
    try:
        content = document.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return JSONResponse({"error": "document is not UTF-8"}, status_code=415)
    relative = document.relative_to(paths.WORKSPACE.resolve()).as_posix()
    if document.suffix.lower() in SOURCE_SUFFIXES:
        return JSONResponse({
            "path": relative, "title": document.name,
            "content": source_as_markdown(content, document.suffix), "properties": [],
        })
    title = markdown_title(content, document.stem)
    body, properties = split_front_matter(content)
    return JSONResponse({
        "path": relative, "title": title, "content": body, "properties": properties,
    })


def changelog_version(text: str) -> str:
    """The version is the first `## x.y.z` heading in CHANGELOG.md."""
    match = re.search(r"^## (\d+\.\d+\.\d+)\b", text, re.M)
    return match.group(1) if match else "0.0.0"


@app.get("/api/changelog")
async def api_changelog():
    try:
        text = (DASHBOARD_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError:
        text = ""
    return {"version": changelog_version(text), "content": text}


_news_cache: dict = {"at": 0.0, "data": None}
_bamboozle_lock = asyncio.Lock()


@app.get("/api/news")
async def api_news():
    """Public BBC headlines for the Office lounge TV (Ceefax style), cached for 15 minutes."""
    if _news_cache["data"] is None or time.time() - _news_cache["at"] > teletext.NEWS_TTL:
        data = await asyncio.to_thread(teletext.fetch_news)
        if any(data["sections"].values()) or _news_cache["data"] is None:
            _news_cache.update(at=time.time(), data=data)
    return _news_cache["data"]


@app.get("/api/bamboozle")
async def api_bamboozle():
    """Today's Bamboozle! quiz for the Office lounge TV."""
    async with _bamboozle_lock:  # one fetch per day even if several tabs ask at once
        quiz = await asyncio.to_thread(teletext.daily_quiz, datetime.now().date().isoformat())
    if not quiz:
        return JSONResponse({"error": "not in transmission"}, status_code=503)
    return quiz


@app.get("/changelog")
async def changelog_page():
    return FileResponse(pages.page_file("changelog"))


@app.get("/settings")
async def settings_page():
    return FileResponse(pages.page_file("settings"))


@app.get("/document")
async def document_page():
    return FileResponse(pages.page_file("document"))


@app.get("/workspace")
async def workspace_page():
    return FileResponse(pages.page_file("workspace"))


@app.get("/api/workspace")
async def api_workspace():
    return JSONResponse(await asyncio.to_thread(build_catalogue, paths.WORKSPACE),
                        headers={"Cache-Control": "no-store"})


def file_browser_command(folder: Path) -> list[str] | None:
    if sys.platform == "darwin":
        return ["open", str(folder)]
    if sys.platform == "win32":
        return ["explorer", str(folder)]
    return ["xdg-open", str(folder)] if shutil.which("xdg-open") else None


def launch_detached(command: list[str]) -> None:
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


@app.post("/api/workspace/reveal", dependencies=[Depends(local_ai_settings)])
async def api_workspace_reveal():
    """Open the active workspace in this computer's file browser."""
    command = file_browser_command(paths.WORKSPACE)
    if not command:
        return JSONResponse({"error": "No file browser is available on this computer."}, 400)
    # SECURITY-REVIEW: fixed binary and the runner's own workspace path; no request input.
    try:
        launch_detached(command)
    except OSError:
        return JSONResponse({"error": "Roosta could not open the workspace folder."}, 500)
    return {"opened": str(paths.WORKSPACE)}


@app.head("/assistant", include_in_schema=False)
@app.get("/assistant")
async def assistant_page(request: Request):
    headers = {}
    item = next(iter(request.query_params.getlist("item")), "")
    if item.startswith(DOCUMENT_CHAT_PREFIX):
        path = item[len(DOCUMENT_CHAT_PREFIX):]
        if len(path) > MAX_DOCUMENT_PATH:
            raise HTTPException(404, "document not found")
        try:
            target = resolve_workspace_markdown(path)
            canonical = DOCUMENT_CHAT_PREFIX + target.relative_to(paths.WORKSPACE.resolve()).as_posix()
            if canonical != item and not history_store.read(item, strict=True):
                query = request.url.include_query_params(item=canonical).query
                headers = {"Content-Location": f"/assistant?{query}", "Cache-Control": "no-store"}
        except (ValueError, OSError, RuntimeError):
            pass  # Keep the submitted ID available for draft recovery.
    return FileResponse(pages.page_file("assistant"), headers=headers)


@app.get("/api/pulse")
async def api_pulse():
    """Live workspace telemetry, AI activity and board mood for the Pulse page."""
    states = runner.get_states()
    health = board_health(states)
    handled = board.handled()
    active_items, later_items = live_lanes(states)
    chat_items = []
    if chat_router:
        for item_id in chat_router.active_items():
            known = chat_router.known_item(item_id)
            chat_items.append(known or {"id": item_id, "title": "Conversation"})
    return JSONResponse(await asyncio.to_thread(
        build_pulse, paths.WORKSPACE,
        activity.recent(200),
        handled,
        len(active_items),
        len(later_items),
        health,
        task_states=states,
        running_activity=activity.running(),
        chat_items=chat_items,
        active_project_items=[
            {"id": item["id"], "title": item.get("title", ""), "project_ref": item.get("project_ref"),
             "documents": item.get("documents", [])}
            for item in active_items if item.get("project_ref") or item.get("documents")
        ],
    ))


@app.get("/api/voice")
async def api_voice():
    return {"available": voice.config() is not None}


@app.post("/api/voice/context", dependencies=[Depends(local_ai_settings)])
async def api_voice_context(body: dict):
    """Read-only continuation for the local voice controller. Never receive speech here."""
    item_id = body.get("item_id")
    if set(body) != {"item_id"} or not isinstance(item_id, str) or not is_general_chat_id(item_id):
        return ai_settings_result({"error": "Choose one existing general chat."}, 400)
    if shutting_down or chat_router is None:
        return ai_settings_result({"error": "Chat is unavailable."}, 503)
    try:
        return ai_settings_result(chat_router.voice_context(item_id))
    except LookupError:
        return ai_settings_result({"error": "No current chat messages."}, 404)
    except RuntimeError:
        return ai_settings_result({"error": "Finish the current chat work first."}, 409)
    except (OSError, ValueError):
        return ai_settings_result({"error": "Could not read chat context."}, 503)


@app.post("/api/voice/session", dependencies=[Depends(local_ai_settings)])
async def api_voice_session():
    """Short-lived Realtime credentials for the header's live voice call."""
    try:
        return JSONResponse(await voice.session(), headers={"Cache-Control": "no-store"})
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        logging.getLogger(__name__).warning("voice session failed: %s", exc)
        return JSONResponse({"error": "Couldn't start a voice session with Azure."}, status_code=502)


@app.get("/api/projects/{slug}")
async def api_project_brief(slug: str):
    """Briefing for a selected workspace page."""
    try:
        return JSONResponse(await asyncio.to_thread(project_brief, paths.WORKSPACE, slug),
                            headers={"Cache-Control": "no-store"})
    except ValueError:
        return JSONResponse({"error": "invalid page"}, status_code=400)
    except FileNotFoundError:
        return JSONResponse({"error": "page not found"}, status_code=404)


@app.post("/api/projects/{slug}/review")
async def api_project_review(slug: str, body: dict):
    """Weekly-review decision: change status, or record the user's confirmation.

    A local workspace write the user makes by clicking; it touches only the selected page
    frontmatter keys `status`, `last_updated`, `verified` and `stale_after`.
    """
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid request"}, status_code=400)
    try:
        brief = await asyncio.to_thread(
            review_project, paths.WORKSPACE, slug,
            str(body.get("action", "")), str(body.get("status", "")),
            reviewer=profile.load().reviewer,
        )
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except document_editor.EditError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.status)
    except FileNotFoundError:
        return JSONResponse({"error": "page not found"}, status_code=404)
    return JSONResponse(brief)


@app.get("/office")
async def office_page():
    return FileResponse(pages.page_file("office"))


@app.get("/pulse")
async def pulse_page():
    return FileResponse(pages.page_file("pulse"))


@app.get("/constellation")
async def constellation_page():
    # Same page in full-screen mode; pulse.html switches layout on the path.
    return FileResponse(pages.page_file("pulse"))


# Mount static after routes so / doesn't get overridden
static_dir = DASHBOARD_ROOT / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


if __name__ == "__main__":
    from roosta.cli import main

    raise SystemExit(main(["start"]))
