"""AI dispatch: isolated named connections, their runs and process cleanup."""
from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import signal
import sys
import tempfile
import time
import uuid
import json
import os
from pathlib import Path

from roosta import claude_code, worker_processes
from roosta import cursor_agent, cursor_sessions

from roosta import paths, permissions as policies, ai_connections as connections, ai_runtime, pi_agent

CURSOR = "cursor"
CLAUDE = "claude"


def label() -> str:
    """The default AI connection's name, for logs and status."""
    try:
        return connections.get(connected=False)["label"]
    except ValueError:
        return "AI connection"


def unavailable_message() -> str:
    """Why chats can't run, specific enough to act on."""
    try:
        connections.get()
    except ValueError as exc:
        return str(exc)
    return "Install or repair the software for your AI connection in Settings"


async def new_session(connection_id: str, workspace: str) -> str:
    """A fresh chat session id: Cursor names its own chats; the other runtimes accept ours."""
    try:
        connection = connections.get(connection_id)
    except ValueError:
        return str(uuid.uuid4())  # the turn itself reports the missing connection
    if connections.engine(connection["provider"]) != CURSOR:
        return str(uuid.uuid4())
    env = {**connection_env(connection), "CURSOR_API_KEY": connections.credential(connection)}
    return await cursor_agent.create_chat(ai_runtime.find("cursor"), env, workspace)


async def stop_all() -> None:
    await asyncio.gather(*(terminate(proc) for proc in list(LIVE_PROCESSES)))


ACTIVE_CONNECTIONS = Counter()
LIVE_PROCESSES = set()
REPAIR_WAIT = 600  # seconds a turn waits for a runtime repair in Settings to finish
REPAIR_POLL = 1.0


@dataclass
class ConnectionRun:
    connection: dict
    backend: str
    args: list[str]
    env: dict = field(repr=False)
    workspace: str = ""
    session_id: str = ""
    secret: str = field(default="", repr=False)
    model: str = ""
    probe: bool = False
    cursor_config: tempfile.TemporaryDirectory | None = field(default=None, repr=False)
    on_dispatch: Callable[[], None] | None = None
    _prompt_dispatched: bool = False

    @property
    def prompt_dispatched(self) -> bool:
        return self._prompt_dispatched

    @prompt_dispatched.setter
    def prompt_dispatched(self, dispatched: bool) -> None:
        self._prompt_dispatched = dispatched
        if dispatched and self.on_dispatch:
            self.on_dispatch()

    def text(self, output: str) -> str:
        return {CLAUDE: claude_code.claude_result_text, CURSOR: cursor_agent.cursor_result_text}.get(
            self.backend, pi_agent.result_text)(output)

    def parse(self, line: str) -> dict | None:
        return {CLAUDE: claude_code.parse_claude_chat_line, CURSOR: cursor_agent.parse_chat_line}.get(
            self.backend, pi_agent.parse_line)(line)

    def redact(self, text: str) -> str:
        return text.replace(self.secret, "[credential]") if self.secret else text


CLAUDE_MODELS_TTL = 3600
CLAUDE_MODELS_TIMEOUT = 20


def parse_claude_models(output: str) -> dict:
    for event in pi_agent.events(output):
        if event.get("type") == "control_response":
            response = (event.get("response") or {}).get("response") or {}
            models = [m for m in response.get("models") or [] if isinstance(m, dict) and isinstance(m.get("value"), str)]
            return {"default": next((m for m in models if m["value"] == "default"), None),
                    "models": [m for m in models if m["value"] != "default"]}
    raise ValueError("Claude Code couldn't list models; check it's signed in")


def claude_fallback() -> dict:
    """Aliases offered, and validated against, only when the handshake fails; never cached."""
    return {"default": None, "fallback": True, "error": "Claude Code couldn't list models; check it's signed in",
            "models": [{"value": alias, "displayName": alias.capitalize(), "description": ""}
                       for alias in claude_code.CLAUDE_FALLBACK_ALIASES]}


async def claude_models(key: str, *, refresh: bool = False) -> dict:
    """Claude Code's own model list for a connection id (or "" for the user's own sign-in), cached for an hour."""
    cached = ai_runtime.CLAUDE_MODELS.get(key)
    if cached and not refresh and time.monotonic() - cached[0] < CLAUDE_MODELS_TTL:
        return cached[1]
    if not key:  # a provider's list before any Anthropic account exists
        binary, env = ai_runtime.find("claude"), claude_code.claude_env(os.environ)
    else:
        binary = ai_runtime.find("claude")
        env = connection_env(connections.get(key, connected=False))
        # The nonessential-traffic switch also suppresses the account's full model list.
        env.pop("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", None)
    if not binary:
        return claude_fallback()
    args = [binary, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--setting-sources", ""]
    request = {"type": "control_request", "request_id": "roosta-models", "request": {"subtype": "initialize"}}
    proc, chunks = None, []
    with tempfile.TemporaryDirectory(prefix="roosta-models-") as temporary:
        try:
            proc = await asyncio.create_subprocess_exec(*args, cwd=temporary, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True, limit=16 * 1024 * 1024)
            proc.stdin.write((json.dumps(request) + "\n").encode())
            await proc.stdin.drain()
            async def read():
                while raw := await proc.stdout.readline():
                    chunks.append(raw.decode(errors="replace"))
                    if '"control_response"' in chunks[-1]:
                        return
            await asyncio.wait_for(read(), CLAUDE_MODELS_TIMEOUT)
            result = parse_claude_models("".join(chunks))
        except (OSError, asyncio.TimeoutError, ValueError):
            return claude_fallback()
        finally:
            if proc is not None:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
                await terminate(proc)
    ai_runtime.CLAUDE_MODELS[key] = (time.monotonic(), result)
    return result


def claude_model_choice(entry: dict) -> dict:
    return {"id": entry["value"], "label": entry.get("displayName") or entry["value"],
            "description": entry.get("description", ""), "efforts": entry.get("supportedEffortLevels") or []}


def default_label(entry: dict | None) -> str:
    return str((entry or {}).get("description", "")).split(" · ")[0]


def claude_member(listing: dict, model: str) -> dict | None:
    """The list entry a model id (optionally `@effort`) names, by value or resolvedModel."""
    name, _, effort = model.partition("@")
    for entry in listing["models"]:
        if name in (entry["value"], entry.get("resolvedModel")):
            if effort and effort not in (entry.get("supportedEffortLevels") or []):
                raise ValueError(f"{entry.get('displayName', name)} does not support {effort} effort")
            return entry
    return None


def default_connection() -> str:
    return connections.load().get("default", "")


def connection_available(connection_id: str = "") -> bool:
    try:
        connection = connections.get(connection_id)
        return bool(ai_runtime.find(connections.engine(connection["provider"])))
    except ValueError:
        return False


def connection_env(connection: dict) -> dict:
    env = dict(os.environ)
    # Model credentials/routing from the parent must never select another account.
    for key in list(env):
        if key.startswith(("ANTHROPIC_", "OPENAI_", "OPENROUTER_", "CLAUDE_", "PI_")) or key in {
            "CLAUDECODE", "AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
            "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT", "GEMINI_API_KEY", "CURSOR_API_KEY",
        }:
            env.pop(key, None)
    env["PATH"] = ai_runtime.agent_path(env.get("PATH"))
    directory = connections.directory(connection["id"])
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    env.update({"PI_CODING_AGENT_DIR": str(directory / "pi"),
                "MCP_CONNECTION_NONBLOCKING": "false", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
                "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "PI_SKIP_VERSION_CHECK": "1", "PI_TELEMETRY": "0"})
    if connection["auth"] == "system":
        # Reuse the user's own Claude Code sign-in: its config and login live in ~/.claude.
        env.pop("CLAUDE_CONFIG_DIR", None)
    else:
        env["CLAUDE_CONFIG_DIR"] = str(directory / "claude")
        env["CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST"] = "1"
    for runtime in ("claude", "pi", "cursor"):
        target = directory / runtime
        if target.is_symlink() or not target.resolve().is_relative_to(directory.resolve()):
            raise ValueError("AI runtime state cannot use a symlink outside its connection")
        target.mkdir(exist_ok=True, mode=0o700)
    if connection["provider"] == "openai" and connection["auth"] == "cli":
        auth = directory / "pi/auth.json"
        if not auth.exists():
            # Publish complete JSON without replacing a sign-in created by another run.
            with tempfile.NamedTemporaryFile(dir=auth.parent) as output:
                output.write(b"{}")
                output.flush()
                try:
                    os.link(output.name, auth)
                except FileExistsError:
                    pass
        if auth.is_symlink() or not auth.is_file():
            raise ValueError("Invalid AI authentication storage")
    return env


def signed_in(connection: dict) -> bool | None:
    """Whether an account sign-in left credentials behind; None when this connection can't tell."""
    if connection.get("auth") != "cli" or connection.get("provider") != "openai":
        return None
    try:
        directory = connections.directory(connection["id"])
        auth = directory / "pi/auth.json"
        if auth.is_symlink() or not auth.resolve().is_relative_to(directory.resolve()):
            return False
        entry = json.loads(auth.read_text()).get("openai")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(entry, dict) and any(isinstance(entry.get(k), str) and entry[k] for k in ("refresh", "access"))


def claude_projects(connection: dict) -> Path:
    """Where Claude Code keeps this connection's sessions: a system sign-in uses the user's own ~/.claude."""
    if connection["auth"] == "system":
        return claude_code.CLAUDE_PROJECTS
    return connections.directory(connection["id"]) / "claude" / "projects"


def transcript(connection_id: str, backend: str, session_id: str, workspace: str = "") -> list[dict]:
    """A connection run's user/assistant turns, read from where that run stored its session."""
    try:
        connection = connections.get(connection_id, connected=False)
        if backend == CLAUDE:
            return claude_code.read_claude_transcript(session_id, claude_projects(connection))
        if backend == CURSOR:  # Cursor files sessions under the run's working directory
            return cursor_sessions.read_cursor_transcript(session_id, workspace or paths.WORKSPACE)
        return pi_agent.read_transcript(connections.directory(connection["id"]) / "pi", session_id)
    except ValueError:
        return []


def mcp_config(workspace: str) -> dict:
    """Keep existing explicitly configured tools without copying runtime/account state."""
    servers = {}
    for path in (Path.home() / ".cursor/mcp.json", Path.home() / ".claude.json",
                 Path.home() / ".pi/agent/mcp.json", Path(workspace) / ".mcp.json", Path(workspace) / ".pi/mcp.json"):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
            servers.update(data["mcpServers"])
        if path.name == ".claude.json" and isinstance(data, dict):
            projects = data.get("projects", {})
            local = projects.get(str(Path(workspace).resolve()), {}) if isinstance(projects, dict) else {}
            if isinstance(local, dict) and isinstance(local.get("mcpServers"), dict):
                servers.update(local["mcpServers"])
    return {"mcpServers": servers}


def prepare(connection_id: str, workspace: str, *, model: str = "", effort: str | None = None,
            session_id: str = "", profile: str = "safe", probe: bool = False, subject: str = "chat") -> ConnectionRun:
    connection = connections.get(connection_id)
    model = model or connections.default_model(connection["provider"])
    if not model and connection["provider"] not in ("anthropic", "cursor"):  # these pick their own default
        raise ValueError("Choose a model in Settings" if subject == "chat"
                         else "Choose a model for this worker in its settings")
    if effort is None:
        effort = connections.selected_effort(connection["provider"], model)
    if effort and connection["provider"] == "anthropic":
        model = model.partition("@")[0] + "@" + effort
    backend = connections.runtime(connection["provider"], model) if model else connections.engine(connection["provider"])
    binary = ai_runtime.find(backend)
    if not binary:
        raise ValueError("AI runtime is missing or incompatible; use Install / repair in Settings")
    env = connection_env(connection)
    env.update({
        "PATH": str(paths.APP_ROOT / "worker-bin") + os.pathsep + env["PATH"],
        "ROOSTA_WORKER_EXECUTABLE": sys.executable,
        "ROOSTA_WORKER_PACKAGE_PARENT": "" if getattr(sys, "frozen", False) else str(paths.APP_ROOT.parent),
        "ROOSTA_WORKSPACE": str(paths.WORKSPACE),
        "ROOSTA_PORT": str(paths.PORT),
    })
    secret = connections.credential(connection)
    if secret:
        env[{"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
             "cursor": "CURSOR_API_KEY"}[connection["provider"]]] = secret
    directory = connections.directory(connection["id"])
    sid = session_id or ("" if backend == CURSOR else str(uuid.uuid4()))  # Cursor mints its own chat ids
    mcp = {"mcpServers": {}} if probe else mcp_config(workspace)
    workspace_key = hashlib.sha256(str(Path(workspace).resolve()).encode()).hexdigest()[:16]
    policy = policies.for_run(profile, workspace)
    cursor_config = None
    if backend == CLAUDE:
        mcp_path = directory / f"mcp-{workspace_key}.json"
        paths.write_json(mcp_path, mcp)
        settings = claude_code.claude_settings(policy, directory / f"permissions-{profile}-{workspace_key}.json")
        args = claude_code.claude_args(binary=binary, model=model or None, settings=settings,
                                      session_id=sid, partial=True, projects=claude_projects(connection))
        args.extend(["--setting-sources", "", "--strict-mcp-config", "--mcp-config", str(mcp_path)])
        if probe:
            args.extend(["--tools", "Read", "--allowedTools", "Read"])
    elif backend == CURSOR:
        rules = {"allow": policy["allow"], "deny": policy["deny"]}
        cursor_config = cursor_agent.run_config(directory / "cursor", rules, mcp)
        env["CURSOR_CONFIG_DIR"] = cursor_config.name
        args = cursor_agent.cursor_args(workspace=workspace, session_id=sid, model=model, binary=binary)
    else:
        pi_dir = directory / "pi" / workspace_key
        session_root = pi_dir
        if connection["provider"] == "ollama":
            pi_dir = pi_dir / hashlib.sha256(model.encode()).hexdigest()
        if session_root.is_symlink() or pi_dir.is_symlink() or not pi_dir.resolve().is_relative_to(directory.resolve()):
            raise ValueError("Invalid AI workspace state directory")
        pi_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if connection["auth"] == "cli":
            # Pi locks the resolved auth file, sharing refreshes across this account's workspaces.
            auth, shared_auth = pi_dir / "auth.json", directory / "pi/auth.json"
            try:
                auth.symlink_to(shared_auth)
            except FileExistsError:
                if not auth.is_symlink():
                    raise ValueError("AI workspace authentication must use its connection's sign-in")
                if auth.resolve() != shared_auth:
                    raise ValueError("AI authentication storage belongs to another connection")
        env["PI_CODING_AGENT_DIR"] = str(pi_dir)
        paths.write_json(pi_dir / "mcp.json", mcp)
        paths.write_json(pi_dir / "settings.json", {"retry": {"enabled": False}})
        if connection["provider"] == "ollama":
            paths.write_json(pi_dir / "models.json", {"providers": {"ollama": {
                "baseUrl": "http://127.0.0.1:11434/v1", "api": "openai-completions", "apiKey": "ollama",
                "models": [{"id": model, "name": model, "reasoning": False,
                            "input": ["text"], "contextWindow": 32768, "maxTokens": 8192,
                            "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}],
            }}})
        env["ROOSTA_PI_POLICY"] = json.dumps(policy)
        args = pi_agent.pi_args(binary, connection, model, session_root, sid, workspace, probe=probe)
        if effort:
            args.extend(["--thinking", effort])
        if probe:
            args.extend(["--no-mcp", "--no-context-files", "--tools", "read"])
    return ConnectionRun(connection, backend, args, env, workspace, sid, secret, model, probe, cursor_config)


async def _drain_pipes(proc):
    # A detached or unrelated process can outlive the leader with a copy of its pipes.
    try:
        await asyncio.wait_for(proc.communicate(), timeout=1)
    except asyncio.TimeoutError:
        proc._transport.close()
        if proc.returncode is None:
            await proc.wait()


async def kill_group(proc) -> None:
    probe = getattr(proc, "_roosta_probe", False)
    if owner := getattr(proc, "_roosta_owner", None):
        await owner.stop()
    elif proc.returncode is None or probe:
        # Probes clean their group even when a descendant outlives the leader.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    await _drain_pipes(proc)


async def spawn_group(*args, probe=False, cursor_run=None, **kwargs):
    # Keep ownership if cancellation arrives between fork and transport creation.
    owner = worker_processes.current.get()
    if owner:
        await asyncio.to_thread(owner.before_spawn)
        kwargs["env"] = {**kwargs.get("env", os.environ), "ROOSTA_WORKER_RUN": owner.marker}

    async def spawn():
        proc = await asyncio.create_subprocess_exec(*args, start_new_session=True, **kwargs)
        if cursor_run:
            # Cursor receives the prompt in argv, even if cancellation wins the shielded wait.
            cursor_run.prompt_dispatched = True
        if probe:
            proc._roosta_probe = True
        if owner:
            owner.spawned(proc)
            proc._roosta_owner = owner
        return proc

    spawning = asyncio.create_task(spawn())
    try:
        return await asyncio.shield(spawning)
    except asyncio.CancelledError:
        await kill_group(await spawning)
        raise


async def kill(proc) -> None:
    """Kill a still-running child process group at once and reap its leader."""
    if proc and proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (AttributeError, ProcessLookupError):
            proc.kill()
        await proc.wait()


async def _stop_stderr(task):
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def terminate(proc, *, stderr_task=None, stop_owned=False) -> None:
    if proc is None:
        return
    if owner := getattr(proc, "_roosta_owner", None):
        if proc.returncode is None:
            try:
                owner.signal_session(proc, signal.SIGTERM)
                await asyncio.wait_for(proc.wait(), 3)
            except (OSError, asyncio.TimeoutError):
                stop_owned = True
        if stop_owned:
            await _stop_stderr(stderr_task)
            await kill_group(proc)
            return
    elif proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            await asyncio.wait_for(proc.wait(), 3)
        except (ProcessLookupError, asyncio.TimeoutError):
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                if stderr_task is None:
                    await proc.wait()
    if stderr_task is not None:
        await _stop_stderr(stderr_task)
        await _drain_pipes(proc)


# Observed runtime diagnostics for a lost network; the runner retries these runs soon.
OFFLINE_FAILURES = (
    "reach the api server",
    "computer went to sleep",
    "failed to reach the cursor api",
    "econnreset",
    "getaddrinfo enotfound",
)
OFFLINE_MESSAGE = "Couldn't reach the AI provider; check this computer's internet connection"


def is_offline_failure(text: str) -> bool:
    """Whether a run failed for want of a network: a raw diagnostic or the message `stream` raises for one."""
    lowered = text.lower()
    return OFFLINE_MESSAGE.lower() in lowered or any(marker in lowered for marker in OFFLINE_FAILURES)


def repair_message(output: str) -> str:
    lowered = output.lower()
    if is_offline_failure(lowered):
        return OFFLINE_MESSAGE
    if any(word in lowered for word in ("401", "unauthorized", "authentication", "api key", "oauth", "login")):
        return "Sign-in failed or expired; reconnect this account in Settings"
    if any(word in lowered for word in ("credit", "quota", "billing", "insufficient")):
        return "This account needs API credit or a higher allowance; check its billing"
    if any(word in lowered for word in ("429", "rate limit", "too many requests")):
        return "This account is rate limited; wait and retry (no account was switched)"
    if any(word in lowered for word in ("model", "404", "not found")):
        return "This model is unavailable on this connection; change the model in Settings"
    return "AI request failed; check the connection in Settings."


class DispatchedTurnTimeout(ValueError):
    """The prompt was dispatched and the runtime may have acted on it."""


async def stream(run: ConnectionRun, prompt: str, *, idle: float = 300, maximum: float = 3600):
    """A foreground turn with stderr draining, bounded silence and process-group cleanup."""
    ACTIVE_CONNECTIONS[run.connection["id"]] += 1
    proc = None
    stderr_task = None
    timed_out = False
    chunks, errors = [], []
    try:
        connections.get(run.connection["id"])
        # A turn that arrives mid-repair waits for it rather than failing and making the user resend.
        repair_deadline = time.monotonic() + REPAIR_WAIT
        while run.backend in ai_runtime.INSTALLING:
            if time.monotonic() >= repair_deadline:
                raise ValueError("This AI runtime is being repaired; retry when Settings reports success")
            await asyncio.sleep(REPAIR_POLL)
        args = run.args
        if run.backend == CURSOR:
            if not run.session_id:
                run.session_id = await cursor_agent.create_chat(run.args[0], run.env, run.workspace, probe=run.probe)
                run.args = [*run.args, "--resume", run.session_id]
            args = [*run.args, prompt]  # Cursor takes the prompt as its last argument
        proc = await spawn_group(*args, probe=run.probe, cwd=run.workspace, env=run.env,
            cursor_run=run if run.backend == CURSOR else None,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024)
        LIVE_PROCESSES.add(proc)
        async def drain():
            while chunk := await proc.stderr.read(65536):
                errors.append(chunk)
                if len(errors) > 8:
                    del errors[0]
        stderr_task = asyncio.create_task(drain())
        waiting_for_policy = run.backend == "pi"
        deadline, last_output = time.monotonic() + maximum, time.monotonic()

        def remaining():
            return min(deadline, last_output + (idle if run.prompt_dispatched else 30)) - time.monotonic()

        if not waiting_for_policy:
            if run.backend != CURSOR:
                proc.stdin.write(prompt.encode())
                run.prompt_dispatched = True
                await asyncio.wait_for(proc.stdin.drain(), remaining())
            proc.stdin.close()
        while True:
            if remaining() <= 0:
                raise TimeoutError
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), remaining())
            except asyncio.TimeoutError:
                if run.prompt_dispatched and time.monotonic() - last_output < idle / 2 and time.monotonic() < deadline:
                    continue
                raise
            if not raw:
                break
            line = run.redact(raw.decode(errors="replace"))
            chunks.append(line)
            last_output = time.monotonic()
            if run.backend == "pi":
                for event in pi_agent.events(line):
                    if event.get("type") == "extension_ui_request" and event.get("method") == "notify" and event.get("message") == "roosta-policy-ready" and waiting_for_policy:
                        waiting_for_policy = False
                        proc.stdin.write(b'{"id":"roosta-state","type":"get_state"}\n')
                        await asyncio.wait_for(proc.stdin.drain(), remaining())
                    if event.get("type") == "response" and event.get("id") == "roosta-state" and (
                            not waiting_for_policy and not run.prompt_dispatched and event.get("success") is True
                    ):
                        model = (event.get("data") or {}).get("model") or {}
                        if (model.get("provider"), model.get("id")) != (run.connection["provider"], run.model):
                            raise ValueError("Pi selected a different model; choose an exact compatible model in Settings")
                        if "--thinking" in run.args and (event.get("data") or {}).get("thinkingLevel") != run.args[run.args.index("--thinking") + 1]:
                            raise ValueError("Pi selected a different effort; choose a supported effort in Settings")
                        proc.stdin.write((json.dumps({"id": "roosta-prompt", "type": "prompt", "message": prompt}) + "\n").encode())
                        run.prompt_dispatched = True
                        await asyncio.wait_for(proc.stdin.drain(), remaining())
                    if event.get("type") == "response" and event.get("success") is False:
                        raise ValueError(repair_message(run.redact(str(event.get("error", "Pi command failed")))))
                    if event.get("type") == "agent_settled" and run.prompt_dispatched:
                        proc.stdin.close()
            yield line
        async with asyncio.timeout(remaining()):
            await proc.wait()
            await stderr_task
        if not run.prompt_dispatched:
            raise ValueError("Pi permission policy did not load; no prompt was sent")
        stdout = "".join(chunks)
        failure = pi_agent.failure(stdout) if run.backend == "pi" else ""
        if run.backend in (CLAUDE, CURSOR):
            for event in pi_agent.events(stdout):
                if event.get("type") == "result" and event.get("is_error"):
                    failure = str(event.get("result") or event.get("errors") or "AI request failed")
        if proc.returncode is not None and proc.returncode < 0 and not stdout.strip():
            raise ValueError(f"The AI runtime was stopped by macOS (signal {-proc.returncode}) before it replied. "
                             "Endpoint security can kill a process over a word in the message, so try "
                             "rephrasing or removing a link.")
        if proc.returncode or failure:
            stderr = run.redact(b"".join(errors).decode(errors="replace"))
            if is_offline_failure(stderr):
                raise ValueError(OFFLINE_MESSAGE)
            raise ValueError(repair_message(run.redact(failure or stderr or stdout)))
    except TimeoutError:
        if proc is None:  # Runtime preparation or session creation failed before dispatch.
            raise
        timed_out = True
        if not run.prompt_dispatched:
            raise ValueError("Pi did not confirm its permission policy; repair the runtime in Settings") from None
        if time.monotonic() >= deadline:
            raise DispatchedTurnTimeout(f"AI turn exceeded {maximum:g}s") from None
        raise DispatchedTurnTimeout("AI runtime stopped responding; retry this connection") from None
    finally:
        owner = getattr(proc, "_roosta_owner", None)
        force_kill = run.probe or (owner and asyncio.current_task().cancelling())

        async def cleanup():
            if force_kill and proc is not None:
                await _stop_stderr(stderr_task)
                await kill_group(proc)
            else:
                await terminate(proc, stderr_task=stderr_task, stop_owned=timed_out)
                await _stop_stderr(stderr_task)
        cleanup_task = asyncio.create_task(cleanup())
        try:
            await asyncio.shield(cleanup_task)
        except asyncio.CancelledError:
            # A detached pipe holder can keep graceful cleanup waiting for the leader.
            if owner and not force_kill:
                await owner.stop()
                proc._transport.close()
            await asyncio.gather(cleanup_task, return_exceptions=True)
            if owner and not force_kill:
                await kill_group(proc)
            raise
        finally:
            ACTIVE_CONNECTIONS[run.connection["id"]] -= 1
            LIVE_PROCESSES.discard(proc)
            if run.cursor_config is not None:
                run.cursor_config.cleanup()


async def _join_on_cancel(work):
    # Cancellation must join cleanup and bounded offline lookups before releasing the job.
    task = asyncio.create_task(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


async def _first_model(provider: str) -> str:
    """A model to probe with when the harness reports no default: the first one it lists."""
    if provider == "ollama":
        proc = await spawn_group(ai_runtime.OLLAMA, "list", probe=True, env={**os.environ, "PATH": ai_runtime.agent_path()},
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), 20)
        except (asyncio.TimeoutError, OSError):
            stdout = b""
        finally:
            await kill_group(proc)
        models = [m["id"] for m in ai_runtime.parse_ollama_models(stdout.decode(errors="replace"))]
    else:
        models = [m for m in await _join_on_cancel(asyncio.to_thread(ai_runtime.model_catalog, provider))
                  if _acceptable(provider, m)]
    if not models:
        raise ValueError("No models are available for this connection; install or download one first")
    return models[0]


def _acceptable(provider: str, model: str) -> bool:
    try:
        connections.runtime(provider, model)
        return True
    except ValueError:
        return False


async def test_connection(connection_id: str) -> dict:
    """One disclosed billable response plus a read of a random, harmless local file."""
    with tempfile.TemporaryDirectory(prefix="roosta-ai-test-") as temporary:
        nonce = uuid.uuid4().hex
        test_file = Path(temporary) / "connection-test.txt"
        test_file.write_text(nonce)
        connection = connections.get(connection_id)
        model = await _join_on_cancel(asyncio.to_thread(connections.default_model, connection["provider"]))
        if not model and connection["provider"] not in ("anthropic", "cursor"):
            model = await _first_model(connection["provider"])
        run = await _join_on_cancel(asyncio.to_thread(prepare, connection_id, temporary, model=model, probe=True))
        output = "".join([line async for line in stream(run,
            f"Use the read tool to read {test_file}. Reply with only the file contents. Do not run any other tool.",
            idle=90, maximum=120)])
        tool_read = False
        for event in pi_agent.events(output):
            if run.backend == "pi" and event.get("type") == "tool_execution_end" and event.get("toolName") == "read" and not event.get("isError"):
                tool_read = nonce in json.dumps(event.get("result", {}))
            if run.backend == CURSOR and event.get("type") == "tool_call" and event.get("subtype") == "completed":
                tool_read = tool_read or nonce in json.dumps(event.get("tool_call"))
            if run.backend == CLAUDE and event.get("type") == "user":
                tool_read = tool_read or any(p.get("type") == "tool_result" and not p.get("is_error") and nonce in json.dumps(p.get("content"))
                                            for p in event.get("message", {}).get("content", []) if isinstance(p, dict))
        if not tool_read or nonce not in run.text(output):
            raise ValueError("The model responded but did not prove local tool use; choose a tool-capable model")
    ai_runtime.CLAUDE_MODELS.pop(connection_id, None)
    updated = connections.update(connection_id, tested=True)
    if not connections.load().get("default"):
        connections.set_default(connection_id)
    return updated
