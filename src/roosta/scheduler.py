"""Scheduler: the task runner loop, writer serialisation, and one unattended AI run per task."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import asdict, fields, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from roosta import ai_backend, ai_connections, ai_runtime, paths, profile, skills, worker_cache, worker_processes, worker_terminal
from roosta import connectors as connectors_mod
from roosta.activity_log import ActivityLog
from roosta.ai_settings import check_task_runtime, runtime_unavailable_message
from roosta.board import reconcile_board_output
from roosta.task_output import TASK_STATUS_ALIASES, parse_task_output
from roosta.task_config import (
    TASK_SETTING_FLAGS,
    TaskConfig,
    TaskState,
    connection_task_model,
    load_tasks,
    parse_task,
    remove_task,
    skill_description,
    task_engine,
    task_settings_changes,
    update_task_fields,
)

log = logging.getLogger(__name__)

CACHE_DIR = paths.CACHE_DIR
# Skill runs are killed on *inactivity*, not total elapsed time: a busy pass that
# keeps streaming JSON events is left alone, only a silent (presumed hung) one is
# reaped. TASK_MAX_TIMEOUT is an absolute backstop against a pathological loop.
TASK_IDLE_TIMEOUT = 300    # seconds of no stdout before a run is presumed hung
TASK_MAX_TIMEOUT = 3600    # absolute ceiling regardless of activity


PROMPT_TEMPLATE = (
    "You are running as an unattended background task. "
    "Execute the '{skill}' skill from its resolved instructions below. "
    "Make autonomous decisions and complete the workspace work this skill calls for. "
    "Resolve routine local problems yourself. If one step fails, continue independent work and "
    "report what succeeded and what remains. Raise a blocker on the board only when {user} needs to act. "
    "Never create or modify external content or state, including chat messages, tickets, "
    "wiki pages, email, GitHub, deployments or jobs. "
    "Return findings that need {user} as Assistant board items instead. "
    "Assistant board items can link workspace Markdown through "
    "'documents': [{{'label': 'Open draft', 'path': 'drafts/example.md'}}]. "
    "When complete, wrap your final output in <task-output> tags as JSON "
    "with keys: summary, status, details."
)
UNRESTRICTED_PROMPT_TEMPLATE = (
    "You are running as an unattended background task. "
    "Execute the '{skill}' skill from its resolved instructions below. "
    "Make autonomous decisions and complete the workspace work this skill calls for. "
    "Resolve routine local problems yourself. If one step fails, continue independent work and "
    "report what succeeded and what remains. Raise a blocker on the board only when {user} needs to act. "
    "You have standing approval for any local or external action this worker's work needs; nothing is off limits. "
    "Keep credentials and secrets out of messages, files and output. "
    "Wrap your final output in <task-output> tags as JSON with keys: summary, status, details."
)


def outcome_summary(output: dict, error: str) -> str:
    """One brief outcome line for the activity feed."""
    summary = output.get("summary") if isinstance(output, dict) else ""
    return str(summary or error or "")


# --- Task execution ---


def missed_weekly_slot(days: list[str], run_at: str, last_run: str, now_local: datetime) -> bool:
    """True when a weekly task's most recent scheduled slot passed without a run.

    Without this, a Friday task missed while the Mac was off waits a whole week.
    A task that has never run is not caught up; its first run waits for its day.
    """
    if not days or not run_at or not last_run:
        return False
    try:
        h, m = map(int, run_at.split(":"))
        last = datetime.fromisoformat(last_run).astimezone()
    except ValueError:
        return False
    for back in range(8):  # 8: before today's slot, the latest is a week ago
        slot = (now_local - timedelta(days=back)).replace(hour=h, minute=m, second=0, microsecond=0)
        if slot <= now_local and slot.strftime("%A").lower() in days:
            return last < slot
    return False


def task_idle_timeout(task: TaskConfig, override: float | None = None) -> float:
    """Resolve the silence timeout: an explicit override, the task's own, else the default."""
    if override is not None:
        return override
    return task.idle_timeout or TASK_IDLE_TIMEOUT


def task_prompt(task: TaskConfig) -> str:
    """Build the harness prompt from the worker's template and its resolved skill."""
    template = UNRESTRICTED_PROMPT_TEMPLATE if task.unrestricted else PROMPT_TEMPLATE
    return (template.format(skill=task.skill, user=profile.load().user) + "\n"
            + "If a missing registry package requires human approval, return status blocked, a short single-line purpose in summary, "
              "and details.command as an argv array for npm install NAME or python3 -I -m pip install NAME. "
              "Never put credentials in a proposal.\n"
            + skills.instructions(task.skill, task.dir, paths.WORKSPACE))


class WorkerInterrupted(asyncio.CancelledError):
    def __init__(self, session_id: str):
        super().__init__()
        self.session_id = session_id


async def run_task(
    task: TaskConfig,
    *,
    session_id: str | None = None,
    idle_timeout: float | None = None,
    max_timeout: float | None = None,
) -> tuple[str, dict, str, str]:
    """Run the selected harness. Returns (status, output, error, session_id).

    The child is reaped on *inactivity*, not total runtime: harness JSON events
    keep a legitimately long-but-busy pass resetting
    the idle timer and is left to finish. Only a run that goes silent for `idle`
    seconds (presumed hung) is killed - with `maxt` as an absolute backstop against a
    pathological infinite-output loop.
    """
    idle = task_idle_timeout(task, idle_timeout)
    maxt = max_timeout if max_timeout is not None else (task.max_timeout or TASK_MAX_TIMEOUT)
    run = None
    def prepare():
        prompt = task_prompt(task)
        run = ai_backend.prepare(task.connection, task.dir, session_id=session_id or "",
            model=connection_task_model(task, ai_connections.get(task.connection)),
            profile="unrestricted" if task.unrestricted else "safe", subject="task")
        return prompt, run

    try:
        prompt, run = await ai_backend._join_on_cancel(asyncio.to_thread(prepare))
        if run.backend == ai_backend.CLAUDE:  # let long foreground scripts run, leaving time for the report
            run.env["BASH_MAX_TIMEOUT_MS"] = str(int(max(600, maxt - 120) * 1000))
        stdout = "".join([line async for line in ai_backend.stream(run, prompt, idle=idle, maximum=maxt)])
    except asyncio.CancelledError:
        if run is not None and run.session_id:
            raise WorkerInterrupted(run.session_id) from None
        raise
    except (ValueError, OSError) as exc:
        return "error", {}, str(exc), run.session_id if run is not None else (session_id or "")
    text = run.text(stdout)
    try:
        output = parse_task_output(text)
        worker_cache.check_depth(output, depth=1)  # last_output sits inside the cache object.
    except (RecursionError, ValueError):
        return "error", {}, "Worker output is too deeply nested or invalid JSON.", run.session_id
    status = TASK_STATUS_ALIASES.get(str(output.get("status", "")).strip().lower(), output.get("status"))
    if status == "blocked" and isinstance(output.get("details"), dict):
        purpose = output.get("summary")
        if worker_terminal.package_command(output["details"].get("command")) and valid_purpose(purpose):
            return status, output, purpose, run.session_id
        output["details"].pop("command", None)
    if "<task-output>" not in text or status not in ("success", "error"):
        return "error", output, "Harness did not return a valid <task-output> result", run.session_id
    return status, output, "" if status == "success" else str(output.get("summary", ""))[:500], run.session_id


UNCERTAIN_COMMAND = "Command outcome unknown. Check Terminal, then run the worker manually."

OFFLINE_RETRY_SECONDS = 900.0


# --- Runner loop ---


# Settings a task's state mirrors from tasks.yaml, and what a run records in its cache file.
CONFIG_FIELDS = tuple(f.name for f in fields(TaskState) if f.name in {c.name for c in fields(TaskConfig)})
RUN_FIELDS = ("unblock", "command_result", "command_needs_manual_run", "status", "last_run", "last_duration", "verified_at", "last_completed_error", "last_failure_at", "legacy_failure_at", "output_at", "last_output", "run_count", "last_error", "retry_at")


def valid_purpose(text):
    return isinstance(text, str) and 0 < len(text) <= 500 and text.isprintable() and bool(text.strip())


def execution_task(task: TaskConfig, *, require_settings: bool = False) -> TaskConfig:
    try:
        account = ai_connections.get(connection_id=task.connection, connected=False, require_settings=require_settings)
    except ai_connections.MissingConnection:
        return task  # run_task reports the missing connection
    return replace(task, configured_connection=task.connection, connection=account["id"],
                   identity_revision=account.get("identity_revision", ""))


def command_binding(task: TaskConfig) -> str:
    config = asdict(task)
    config["dir"] = config.pop("configured_dir") or task.dir
    del config["config_error"]
    del config["description"]  # Derived from the skill file, which may be temporarily inaccessible.
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def command_matches(offer, task):
    return (task.configured_connection is not None and offer.get("binding") == command_binding(task)
            and offer.get("description") == task.description
            and offer.get("cwd") == command_directory(task.dir))


def command_directory(directory):
    try:
        cwd = Path(directory).resolve(strict=True)
        protected = (ai_connections.CONNECTIONS_DIR, ai_runtime.RUNTIME_ROOT, paths.APP_ROOT)
        if (cwd.is_dir() and cwd.is_relative_to(paths.WORKSPACE) and str(cwd).isprintable()
                and not any(cwd.is_relative_to(root.resolve()) for root in protected)):
            return str(cwd)
    except (RuntimeError, ValueError, OSError):
        pass
    return None


def apply_config(state: TaskState, task: TaskConfig) -> None:
    """Copy every mirrored setting, so an edit to tasks.yaml shows on the next cycle."""
    for name in CONFIG_FIELDS:
        value = getattr(task, name)
        setattr(state, name, list(value) if isinstance(value, list) else value)


async def precheck_unchanged(task: TaskConfig) -> bool:
    """Run a task's cheap pre-check. True only when it says nothing has changed (exit 1).

    Any other outcome, including a missing command or a timeout, runs the skill rather than
    risk missing work.
    """
    try:
        argv = shlex.split(task.precheck) if task.precheck else []
    except ValueError as exc:
        log.warning("Task %s: invalid precheck: %s", task.id, exc)
        return False
    if not argv:
        return False
    code, _, error = await connectors_mod.run_command(argv, PRECHECK_TIMEOUT, cwd=task.dir)
    return error is None and code == 1


PRECHECK_TIMEOUT = 30


class TaskRunner:
    def __init__(
        self,
        *,
        task_loader: Callable[[], list[TaskConfig]] | None = None,
        auth_checker: Callable[[TaskConfig], Awaitable[bool]] | None = None,
        task_executor: Callable[[TaskConfig], Awaitable[tuple[str, dict, str]]] | None = None,
        connector_registry: "connectors_mod.Connectors | None" = None,
        prechecker: Callable[[TaskConfig], Awaitable[bool]] | None = None,
        activity_log=None,
        cache_dir: Path = CACHE_DIR,
        tasks_file: Path = paths.TASKS_FILE,
        startup_delay: float = 2.0,
        poll_interval: float = 30.0,
        auth_retry_interval: float = 60.0,
        weekday_interval: float = 300.0,
        watch_config: bool = True,
        reconcile_interval: float = 30.0,
        offline_retry: float = OFFLINE_RETRY_SECONDS,
    ) -> None:
        self._tasks: list[TaskConfig] = []
        self._unreadable_states: dict[str, TaskState] = {}
        self._states: dict[str, TaskState] = {}
        self._loop_tasks: list[asyncio.Task] = []
        self._triggers: dict[str, asyncio.Event] = {}
        self._active_runs: dict[str, tuple[str, asyncio.Task, asyncio.Future, asyncio.Task]] = {}
        self._cancelled: set[str] = set()
        self._terminal_reviews: set[str] = set()
        self._dormant_offers: dict[str, dict] = {}
        self._pending_revocations: set[str] = set()
        self._command_retries: dict[str, dict] = {}
        self._writer_lock = asyncio.Lock()  # serialises workspace-writing tasks against each other only
        self._writer_holder: str | None = None
        self._writer_waiting: set[str] = set()
        self._running = False
        self._stop_event = asyncio.Event()
        self._task_loader = task_loader
        self._auth_checker = auth_checker
        self._task_executor = task_executor
        self._connectors = (connector_registry if connector_registry is not None
                            else connectors_mod.Connectors(path=paths.CONNECTORS_FILE))
        self._prechecker = prechecker or precheck_unchanged
        self._activity_log = activity_log if activity_log is not None else ActivityLog()
        self._cache_dir = Path(cache_dir)
        self._tasks_file = Path(tasks_file)
        self._startup_delay = startup_delay
        self._poll_interval = poll_interval
        self._auth_retry_interval = auth_retry_interval
        self._weekday_interval = weekday_interval
        self._offline_retry = offline_retry
        self._watch_config_enabled = watch_config
        self._reconcile_interval = reconcile_interval

    def start(self) -> None:
        try:
            self._tasks = self._load_tasks()
        except (OSError, ValueError, TypeError, AttributeError, KeyError, yaml.YAMLError):
            log.warning("Cannot load tasks.yaml. Scheduling will resume after the file is repaired.")
            self._tasks = []
        else:
            self._revoke_absent_offers(self._tasks)
        self._running = True

        for task in self._tasks:
            self._spawn(task)
        if self._watch_config_enabled:
            self._loop_tasks.append(
                asyncio.create_task(self._watch_config(), name="config-watcher")
            )
        if self._reconcile_interval:
            self._loop_tasks.append(
                asyncio.create_task(self._reconcile_loop(), name="config-reconcile")
            )
        log.info("Task runner started with %d task(s)", len(self._tasks))

    def _load_tasks(self) -> list[TaskConfig]:
        return self._task_loader() if self._task_loader else load_tasks(missing_ok=False)

    def _load_tasks_map(self) -> dict[str, TaskConfig]:
        return {t.id: t for t in self._load_tasks()}

    async def _check_auth(self, task: TaskConfig) -> bool:
        checker = self._auth_checker or check_task_runtime
        return await checker(task)

    async def _run_task(self, task: TaskConfig) -> tuple[str, dict, str, str]:
        executor = self._task_executor or run_task
        owner = worker_processes.WorkerProcesses()
        owner.activate()
        try:
            return await executor(task)
        finally:
            try:
                if asyncio.current_task().cancelling():
                    await owner.stop()
            finally:
                owner.close()

    def _activity(self):
        return self._activity_log

    def _spawn(self, task: TaskConfig) -> None:
        """Register a task's state and start its poll loop."""
        self._command_retries.pop(task.id, None)
        self._dormant_offers.pop(task.id, None)
        try:
            self._states[task.id] = self._load_state(task)
        except (OSError, ValueError) as exc:
            log.warning("Task %s: cannot restore cache, will retry on reconciliation: %s", task.id, exc)
            state = TaskState(id=task.id, skill=task.skill, interval=task.interval, status="error",
                              last_error="Cannot read the worker cache. Restore it and Roosta will retry.")
            apply_config(state, task)
            self._unreadable_states[task.id] = state
            return
        self._unreadable_states.pop(task.id, None)
        self._triggers[task.id] = asyncio.Event()
        self._loop_tasks.append(
            asyncio.create_task(self._supervised_loop(task.id, self._states[task.id]), name=f"task-{task.id}")
        )

    async def _supervised_loop(self, task_id: str, state: TaskState | None = None) -> None:
        """Keep a task's poll loop alive through unexpected errors."""
        state = state or self._states.get(task_id)
        while self._running and state is not None and self._states.get(task_id) is state:
            try:
                await self._poll_loop(task_id)
                return
            except Exception as exc:
                log.exception("Task %s: poll loop crashed, restarting", task_id)
                if self._states.get(task_id) is state:
                    prefix = "Scheduler loop crashed and restarted: "
                    error = f"{prefix}{type(exc).__name__}: {exc}"
                    repeated = state.last_completed_error == error
                    if state.legacy_failure_at and not repeated:
                        previous = state.last_completed_error
                        legacy = f"{prefix}{exc!r}"
                        if isinstance(exc, yaml.MarkedYAMLError):
                            # Old PyYAML reprs included process-local Mark addresses.
                            mark = r"<yaml\.error\.Mark object at 0x[0-9a-fA-F]+>"
                            previous = re.sub(mark, "<Mark>", str(previous))
                            legacy = re.sub(mark, "<Mark>", legacy)
                        repeated = previous == legacy
                    if not repeated or not (state.last_failure_at or state.legacy_failure_at):
                        state.last_failure_at = datetime.now(timezone.utc).isoformat()
                        state.legacy_failure_at = ""
                    state.status = "error"
                    state.last_error = state.last_completed_error = error
                    try:
                        self._save_state(state)
                    except (OSError, ValueError):
                        log.exception("Task %s: could not persist scheduler error", task_id)
                await asyncio.sleep(self._poll_interval)

    def _offer_command(self, state, task, argv, purpose, connector="", *, binding=None):
        cwd = command_directory(task.dir)
        if not cwd:
            reason = "Choose an accessible worker directory inside the workspace and outside Roosta's protected paths."
        elif not valid_purpose(purpose) or not task.skill.isprintable():
            reason = "Use a printable skill name and single-line command purpose."
        elif binding is None and task.configured_connection is None:
            reason = "Choose an AI connection in Settings."
        else:
            reason = ""
        if reason:
            state.unblock = {}
            return reason
        offer = dict(argv=argv, purpose=purpose, cwd=cwd, skill=task.skill, description=task.description, connector=connector,
                     binding=binding or command_binding(task))
        if any(state.unblock.get(key) != value for key, value in offer.items()):
            state.unblock = dict(offer, id=uuid.uuid4().hex)

    async def review_command(self, task_id, proposal_id, *, admitted=lambda: True):
        state = self._states.get(task_id)
        offer = state.unblock if state else {}

        def available_task(*, revoke_mismatch=True, tasks=None):
            if (not self._running or not admitted() or not offer or self._states.get(task_id) is not state
                    or state.unblock is not offer or offer["id"] != proposal_id
                    or state.status != "blocked" or self.is_queued(task_id)):
                return None
            try:
                task = (self._load_tasks_map() if tasks is None else tasks).get(task_id)
                if not task:
                    if revoke_mismatch and not offer.get("granted"):
                        self._revoke_offer(state)
                    return None
                if task.config_error:
                    return None
                task = execution_task(task, require_settings=True)
                matches = command_matches(offer, task)
            except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError, yaml.YAMLError):
                return None
            if not matches:
                if revoke_mismatch and not offer.get("granted"):
                    self._withdraw_offer(state, task)
                return None
            cid = offer["connector"]
            if cid:
                self._connectors.refresh()
                connector = self._connectors.by_id.get(cid)
                if cid not in task.requires or not connector or connector.login_argv != offer["argv"]:
                    return None
            return task

        if task_id in self._terminal_reviews or not (original := available_task()):
            raise ValueError("This worker command is no longer available for review.")

        async def current():
            cid = offer["connector"]
            if cid:
                await self._connectors.signed_out([cid])
                if self._connectors.login_offer([cid]) != (cid, offer["argv"]):
                    return False
            return available_task() == original and (not cid or self._connectors.by_id.get(cid) == connector)

        async def grant():
            nonlocal result
            if not await current():
                return False
            offer["granted"] = True
            try:
                self._save_state(state)
            except OSError:
                del offer["granted"]
                raise
            result = UNCERTAIN_COMMAND
            return True

        connector = self._connectors.by_id[offer["connector"]] if offer["connector"] else None
        self._terminal_reviews.add(task_id)
        offer["reviewing"] = True
        state.command_result = "Review the command in Terminal."
        result = "Terminal did not confirm completion. Check Terminal before trying again."
        retry = False
        code = None
        removed_after_grant = False
        try:
            if offer["connector"] and not await current():
                result = "This worker command is no longer available for review."
                raise ValueError(result)
            self._save_state(state)
            try:
                code = await worker_terminal.review(offer["argv"], offer["purpose"], offer["cwd"], grant)
            except worker_terminal.TerminalUnavailable:
                result = "Could not open the terminal review. Check your terminal launcher and try again."
                return result
            except (OSError, ValueError):
                return result
            if code is None:
                result = "Command cancelled or proposal expired."
            elif code:
                result = f"Command failed (exit {code})."
            else:
                result = "Command succeeded. Automatic retry was not queued. You can run the worker manually."
                if offer["connector"]:
                    self._connectors.forget_verdict(offer["connector"])
            if code is not None:
                try:
                    tasks = self._load_tasks_map()
                    removed_after_grant = offer.get("granted") and task_id not in tasks
                    retry = (code == 0 and not state.command_needs_manual_run
                             and available_task(revoke_mismatch=False, tasks=tasks) == original)
                except Exception:
                    log.exception("Task %s: could not verify worker after command completion", task_id)
                if retry:
                    result = "Command succeeded. Worker retry queued."
        finally:
            self._terminal_reviews.discard(task_id)
            if task_id not in self._states and offer.get("granted"):
                removed_after_grant = True
            if removed_after_grant or (self._states.get(task_id) is state and state.unblock is offer):
                offer.pop("reviewing", None)
                offer["id"] = uuid.uuid4().hex
                if offer.get("granted") and task_id in self._triggers:
                    self._triggers[task_id].clear()
                if removed_after_grant or state.command_needs_manual_run or result == UNCERTAIN_COMMAND:
                    state.last_error = result
                    state.command_needs_manual_run = True
                    state.status = "error"
                if code == 0 or state.command_needs_manual_run:
                    state.unblock = {}
                offer.pop("granted", None)
                state.command_result = "Command succeeded." if retry else result
                try:
                    self._save_state(state)
                except OSError:
                    if code == 0:
                        state.command_needs_manual_run = True
                    state.command_result = "Could not save the command review. Check Terminal."
                    raise
        if retry:
            self.trigger(task_id)
            self._command_retries[task_id] = {**offer, "connector_definition": connector}
        return result

    def trigger(self, task_id: str) -> bool:
        """Request an immediate run of a task, bypassing its interval gate.

        Returns False if the task isn't running a loop. The poll loop picks
        the event up within its wait and runs as soon as its scheduling gate allows.
        """
        ev = self._triggers.get(task_id)
        if ev is None or task_id not in self._states:
            return False
        state = self._states[task_id]
        if not ev.is_set() and state.status != "running":
            self._command_retries.pop(task_id, None)
            if state.unblock.get("reviewing"):
                state.unblock["id"] = uuid.uuid4().hex
                if not state.unblock.get("granted"):
                    state.command_result = ""
            ev.set()  # already queued requests coalesce; running work is not run twice
        return True

    async def cancel_run(self, task_id: str, run_id: str) -> str | None:
        active = self._active_runs.get(task_id)
        if not active or active[0] != run_id or active[1].done():
            return "This run has already ended."
        _, run, finished, loop = active
        if loop.cancelling():
            return "This run has already ended."
        if not run.cancelling():
            run.cancel()
        done, _ = await asyncio.wait({finished}, timeout=10)
        if not done:
            return "The worker is still running."
        if run.cancelled():
            if finished.result() == "activity write failed":
                raise OSError("Interrupted worker state was saved. Its terminal activity record could not be saved.")
            if finished.result() != "interrupted":
                raise OSError("The worker stopped, but its interrupted state could not be saved.")
            return None
        return "This run has already ended."

    def cancel_queued(self, task_id: str) -> bool:
        """Drop a manual trigger that has not started running yet."""
        state = self._states.get(task_id)
        ev = self._triggers.get(task_id)
        if state is None or ev is None:
            return False
        if state.status == "running" or not ev.is_set():
            return False
        self._command_retries.pop(task_id, None)
        self._cancelled.add(task_id)
        ev.clear()
        return True

    def remove(self, task_id: str) -> bool:
        """Fire a worker: drop it from tasks.yaml and the board now; its poll loop exits
        on its next cycle. Raises RuntimeError while it is running or queued."""
        state = self._states.get(task_id)
        if state is None:
            return False
        if state.status == "running" or self.is_queued(task_id):
            raise RuntimeError("cannot fire a worker while it is running or queued")
        try:
            removed = remove_task(self._tasks_file, task_id)
        except (OSError, ValueError) as exc:
            raise RuntimeError(str(exc)) from exc
        if not state.unblock.get("granted") and not state.command_needs_manual_run:
            with worker_cache.directory(self._cache_dir) as parent:
                try:
                    os.unlink(worker_cache.filename(task_id, ".json"), dir_fd=parent)
                except FileNotFoundError:
                    pass
        self._dormant_offers.pop(task_id, None)
        self._states.pop(task_id, None)
        self._triggers.pop(task_id, None)
        # The skill's own scratch state, named after the worker; kept while another
        # worker still runs a skill of that name (they share it).
        scratch_name = task_id.casefold()
        if (not state.config_error and removed.get("skill") == task_id == state.skill
                and Path(task_id).name == task_id
                and scratch_name not in {"cache", "assistant", "pages", "ai-connections", ".", ".."}
                and not removed.get("script") and not parse_task(removed).config_error
                and not any(t.id != task_id and str(t.skill).casefold() == scratch_name for t in self._load_tasks())):
            (paths.STATE_DIR / f"{task_id}.json").unlink(missing_ok=True)
            shutil.rmtree(paths.STATE_DIR / task_id, ignore_errors=True)
        return True

    def set_settings(self, task_id: str, body: dict) -> dict | None:
        """Persist the Skill runner settings form: name, nickname, description,
        schedule, connection and model. Raises ValueError for bad
        input and RuntimeError when the task file cannot take the edit."""
        state = self._states.get(task_id)
        if state is None:
            return None
        values, remove = task_settings_changes(body)
        if "connection" in body:
            if state.status == "running" or self.is_queued(task_id):
                raise RuntimeError("AI connection cannot change while the worker is running or queued")
            connection_id = body["connection"]
            if not isinstance(connection_id, str):
                raise ValueError("Choose an AI connection")
            if connection_id:
                ai_connections.get(connection_id)
                values["connection"] = connection_id
            else:
                remove.add("connection")
        connection_model = body.get("connection_model")
        if connection_model is not None:
            if not isinstance(connection_model, str):
                raise ValueError("Choose a model")
            current = values.get("connection", "" if "connection" in remove else state.connection)
            if not current:
                current = "default" if ai_backend.default_connection() else ""
            if not current:
                raise ValueError("Choose an AI connection before choosing its model")
            provider = ai_connections.get("" if current == "default" else current, connected=False)["provider"]
            if connection_model.strip():
                ai_connections.runtime(provider, connection_model.strip())
                values["model"] = connection_model.strip()
            elif state.model:
                remove.add("model")
        if values or remove:
            try:
                update_task_fields(self._tasks_file, task_id, values, remove)
            except (OSError, ValueError) as exc:
                raise RuntimeError(str(exc)) from exc
        for key in ("connection", "model"):
            if key in values or key in remove:
                setattr(state, key, values.get(key, ""))
        # Apply now; the poll loop re-reads tasks.yaml on its next cycle anyway.
        for key in ("name", "nickname"):
            if key in values or key in remove:
                setattr(state, key, values.get(key, ""))
        if "description" in values or "description" in remove:
            state.custom_description = values.get("description", "")
            state.description = state.custom_description or skill_description(
                state.skill, next((t.dir for t in self._tasks if t.id == task_id), paths.WORKSPACE),
            )
        for key in ("interval", "run_at", "weekdays_only", "days_of_week"):
            if key in values:
                setattr(state, key, values[key])
            elif key in remove:
                setattr(state, key, {"run_at": "", "weekdays_only": False, "days_of_week": []}[key])
        for key in TASK_SETTING_FLAGS:
            if key in values or key in remove:
                setattr(state, key, key in values)
        return self.get_state(task_id)

    def _revoke_absent_offers(self, tasks):
        configured = {task.id for task in tasks}
        for task_id in self._unreadable_states.keys() - configured:
            del self._unreadable_states[task_id]
        try:
            with worker_cache.directory(self._cache_dir) as parent, os.scandir(parent) as entries:
                for entry in entries:
                    if entry.name.endswith(".json") and entry.name[:-5] not in configured:
                        self._reconcile_absent_cache(parent, entry.name[:-5])
        except OSError as exc:
            log.warning("Cannot reconcile the worker cache directory: %s", exc)

    def _reconcile_absent_cache(self, parent, task_id):
        state = self._states.get(task_id)
        if state is not None:
            if state.unblock.get("granted"):
                state.command_needs_manual_run = True
            elif state.unblock or task_id in self._dormant_offers:
                self._revoke_offer(state, parent)
            return
        try:
            data = worker_cache.read(parent, task_id)
            worker_cache.revoke(parent, task_id, data)
            self._pending_revocations.discard(task_id)
        except (OSError, ValueError):
            self._pending_revocations.add(task_id)
            try:
                worker_cache.mark(parent, task_id)
            except OSError:
                log.exception("Could not save pending revocation for %s", task_id)
            log.warning("Could not reconcile cached proposals for %s", task_id)

    def _spawn_new_tasks(self) -> None:
        """Start a loop for every task id in tasks.yaml that has none yet."""
        try:
            tasks = self._load_tasks()
            self._revoke_absent_offers(tasks)
            for task in tasks:
                if task.id not in self._states and task.id not in self._terminal_reviews:
                    log.info("Config changed: new task %s, spawning", task.id)
                    self._spawn(task)
        except Exception as e:
            log.warning("Config reload failed: %s", e)

    async def _watch_config(self) -> None:
        """Spawn loops for new task ids as soon as tasks.yaml changes.

        Edits to existing tasks and removals are handled by each poll loop re-reading config
        every cycle. If the watcher itself fails it logs and restarts, so it can never die
        silently and leave new tasks unstarted.
        """
        from watchfiles import awatch

        while self._running:
            try:
                async for _ in awatch(self._tasks_file, stop_event=self._stop_event):
                    self._spawn_new_tasks()
                return  # stop_event was set
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("tasks.yaml watcher failed, restarting")
                await asyncio.sleep(5)

    async def _reconcile_loop(self) -> None:
        """Backstop for missed file events: re-read tasks.yaml on a timer."""
        while self._running:
            await asyncio.sleep(self._reconcile_interval)
            self._spawn_new_tasks()

    async def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        # Each poll loop awaits its worker directly. Cancelling it would cancel that worker again.
        joining = {loop for _, run, _, loop in self._active_runs.values() if run.cancelling()}
        for t in self._loop_tasks:
            if t not in joining:
                t.cancel()
        for t in self._loop_tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._loop_tasks.clear()

    def is_queued(self, task_id: str) -> bool:
        """True once a trigger has been requested but the run hasn't started yet
        (e.g. blocked behind the writer lock)."""
        ev = self._triggers.get(task_id)
        return ev is not None and ev.is_set()

    def waiting_behind(self, task_id: str) -> str:
        """The writer task this one is waiting on, or '' when it is not waiting."""
        return (self._writer_holder or "") if task_id in self._writer_waiting else ""

    def _view(self, s: TaskState) -> dict:
        view = asdict(s)
        if s.id in self._dormant_offers and not s.config_error:
            view.update(package_directory_unavailable=True,
                        last_error="Restore the worker directory to review the package command.")
        return {**view, "run_id": self._active_runs[s.id][0] if s.id in self._active_runs else "",
                "queued": self.is_queued(s.id), "waiting_behind": self.waiting_behind(s.id)}

    def get_states(self) -> list[dict]:
        return [self._view(s) for s in (*self._states.values(), *self._unreadable_states.values())]

    def get_state(self, task_id: str) -> dict | None:
        s = self._states.get(task_id) or self._unreadable_states.get(task_id)
        return self._view(s) if s else None

    @asynccontextmanager
    async def _writer_slot(self, task_id: str):
        """Hold the writer lock, recording who holds it and who is waiting behind them."""
        self._writer_waiting.add(task_id)
        try:
            async with self._writer_lock:
                self._writer_waiting.discard(task_id)
                self._writer_holder = task_id
                try:
                    yield
                finally:
                    self._writer_holder = None
        finally:
            self._writer_waiting.discard(task_id)

    def _load_state(self, task: TaskConfig) -> TaskState:
        state = TaskState(id=task.id, skill=task.skill, interval=task.interval)
        apply_config(state, task)
        with worker_cache.directory(self._cache_dir) as parent:
            pending = worker_cache.has_marker(parent, task.id)
            try:
                data = worker_cache.read(parent, task.id)
            except FileNotFoundError:
                data = {}
            if pending:
                worker_cache.revoke(parent, task.id, data)
                self._pending_revocations.discard(task.id)
        for key in RUN_FIELDS:
            if key in data:
                setattr(state, key, data[key])
        if state.retry_at != "":
            try:
                if datetime.fromisoformat(state.retry_at).tzinfo is None:
                    state.retry_at = ""
            except (TypeError, ValueError):
                state.retry_at = ""
        if "verified_at" not in data:
            if state.status == "interrupted":
                state.verified_at = state.output_at
            elif state.status != "error":
                state.verified_at = state.last_run
        if state.status == "error" and not state.last_failure_at:
            # Older supervisors updated only last_error. A retry clears it before running.
            state.last_completed_error = state.last_error or state.last_completed_error or "last run failed"
            state.legacy_failure_at = state.legacy_failure_at or state.last_run
        elif state.status == "interrupted" and state.last_completed_error and not state.last_failure_at:
            state.legacy_failure_at = state.legacy_failure_at or state.output_at or state.last_run
        if state.status == "running":  # a restart ended that run
            state.status = "idle"
        saved, state.unblock = state.unblock, {}  # Revalidate cached arguments and issue a fresh approval ID.
        if saved.get("granted"):
            self._pending_revocations.discard(task.id)
            state.status = "error"
            state.command_needs_manual_run = True
            state.last_error = state.command_result = UNCERTAIN_COMMAND
            return state
        if state.id in self._pending_revocations:
            if saved:
                self._revoke_offer(state)
            else:
                self._pending_revocations.discard(state.id)
            return state
        if saved.get("reviewing"):
            state.command_result = "Review interrupted. Check Terminal before trying again."
        if (state.status in ("blocked", "error") and not saved.get("connector")
                and worker_terminal.package_command(saved.get("argv")) and valid_purpose(saved.get("purpose"))
                and saved.get("binding")):
            self._restore_offer(task, state, saved)
        return state

    def _restore_offer(self, task, state, saved):
        if task.config_error:
            self._dormant_offers[task.id] = saved
            return
        cwd = command_directory(task.dir)
        try:
            binding = command_binding(execution_task(task, require_settings=True))
        except (OSError, ValueError, TypeError):
            binding = None  # Review and polling will recheck the saved binding.
        if (saved.get("skill") == task.skill and (binding is None or saved["binding"] == binding)
                and (cwd is None or (saved.get("cwd") == cwd and saved.get("description") == task.description))):
            if cwd is None or (binding is None and task.id in self._dormant_offers):
                self._dormant_offers[task.id] = saved
            else:
                self._dormant_offers.pop(task.id, None)
                self._offer_command(state, task, saved["argv"], saved["purpose"], binding=saved["binding"])
            return
        self._revoke_offer(state)

    def _withdraw_offer(self, state, task):
        offer = state.unblock
        if (not offer["connector"] and not offer.get("granted")
                and offer["binding"] == command_binding(task) and command_directory(task.dir) is None):
            self._dormant_offers[state.id] = offer
            state.unblock = {}
        else:
            self._revoke_offer(state)

    def _revoke_offer(self, state, parent=None):
        state.unblock = {}
        self._dormant_offers.pop(state.id, None)
        state.command_result = ""
        self._pending_revocations.add(state.id)
        self._persist_revocation(state, parent)

    def _persist_revocation(self, state, parent=None):
        try:
            with worker_cache.directory(self._cache_dir, parent) as directory:
                try:
                    self._save_state(state, directory)
                    worker_cache.clear_marker(directory, state.id)
                except OSError:
                    worker_cache.mark(directory, state.id)
                    log.warning("Task %s: command revocation marked for retry", state.id)
                else:
                    self._pending_revocations.discard(state.id)
        except OSError:
            state.status = "error"
            state.last_error = "Cannot save command revocation. Restore write access to the worker cache."
            log.exception("Task %s: %s", state.id, state.last_error)

    def _save_state(self, state: TaskState, parent=None) -> None:
        data = asdict(state)
        if state.id in self._dormant_offers:
            data["unblock"] = self._dormant_offers[state.id]
        worker_cache.check_depth(data)
        with worker_cache.directory(self._cache_dir, parent) as directory:
            worker_cache.write(directory, worker_cache.filename(state.id, ".json"), json.dumps(data, indent=2))

    async def _poll_loop(self, task_id: str) -> None:
        state = self._states.get(task_id)
        if state is None:
            return
        # Stagger start by a few seconds per task
        await asyncio.sleep(self._startup_delay)

        while self._running and self._states.get(task_id) is state:
            if task_id in self._pending_revocations:
                self._triggers[task_id].clear()
                self._persist_revocation(state)
                if task_id in self._pending_revocations:
                    await asyncio.sleep(self._poll_interval)
                    continue
            # Re-read config each cycle so interval/skill/dir edits apply live.
            task = self._load_tasks_map().get(task_id)
            if task is None:
                if (state.unblock and not state.unblock.get("granted")) or task_id in self._dormant_offers:
                    self._revoke_offer(state)
                    if task_id in self._pending_revocations:
                        continue
                log.info("Task %s: removed from config, stopping loop", task_id)
                self._states.pop(task_id, None)
                self._triggers.pop(task_id, None)
                return
            apply_config(state, task)
            if task.config_error:
                state.status, state.last_error = "error", task.config_error
                self._triggers[task_id].clear()
                await self._wait_or_trigger(task_id, self._poll_interval)
                continue

            if state.unblock and not state.unblock.get("granted"):
                bound = execution_task(task, require_settings=True)
                if not command_matches(state.unblock, bound):
                    self._withdraw_offer(state, bound)
            elif task_id in self._dormant_offers:
                self._restore_offer(task, state, self._dormant_offers[task_id])
            if (task_id in self._pending_revocations or task_id in self._dormant_offers
                    or state.unblock.get("granted")):
                self._triggers[task_id].clear()
                await self._wait_or_trigger(task_id, self._poll_interval)
                continue

            triggered = self._triggers[task_id].is_set()
            if triggered:
                self._cancelled.discard(task_id)
            else:
                self._command_retries.pop(task_id, None)
            retry = self._command_retries.get(task_id)
            if retry and not command_matches(retry, execution_task(task)):
                self._triggers[task_id].clear()
                self._command_retries.pop(task_id, None)
                triggered = False
                retry = None
            if state.command_needs_manual_run:
                if not triggered:
                    await self._wait_or_trigger(task_id, self._poll_interval)
                    continue
                state.command_needs_manual_run = False
                state.command_result = ""
            if not triggered and (state.unblock.get("reviewing")
                                  or (state.unblock and not state.unblock["connector"])):
                if state.status == "error" and not state.unblock["connector"]:
                    state.status = "blocked"
                    state.last_error = state.unblock["purpose"]
                    self._save_state(state)
                await self._wait_or_trigger(task_id, self._poll_interval)
                continue

            # Day gate: manual runs bypass calendar restrictions.
            now_local = datetime.now().astimezone()
            day_name = now_local.strftime("%A").lower()
            day_blocked = task.days_of_week and day_name not in task.days_of_week
            weekend_blocked = task.weekdays_only and now_local.weekday() >= 5
            # Off-day catch-up only: on the scheduled day the normal run_at gate decides.
            catch_up = bool(day_blocked) and not weekend_blocked and missed_weekly_slot(
                task.days_of_week, task.run_at, state.last_run, now_local)
            if not triggered and not catch_up and (day_blocked or weekend_blocked):
                await self._wait_or_trigger(task_id, self._weekday_interval)
                continue
            if catch_up and not triggered:
                log.info("Task %s: catching up a missed weekly run", task_id)

            # A run lost to the network or sleep retries soon instead of losing its slot.
            retry_due = bool(state.retry_at) and datetime.now(timezone.utc) >= datetime.fromisoformat(state.retry_at)

            if state.retry_at and not retry_due and not triggered:
                await self._wait_or_trigger(task_id, self._poll_interval)
                continue

            # Check scheduling gate (skip if manually triggered, catching up or retrying).
            if not triggered and not catch_up and not retry_due:
                if task.run_at:
                    # Time-of-day scheduling: run once per day at the specified local time.
                    h, m = map(int, task.run_at.split(":"))
                    target_today = now_local.replace(hour=h, minute=m, second=0, microsecond=0)
                    if now_local < target_today:
                        # Before today's window - sleep until close to it.
                        secs = (target_today - now_local).total_seconds()
                        await self._wait_or_trigger(task_id, min(secs, self._poll_interval))
                        continue
                    if state.last_run:
                        try:
                            last_local = datetime.fromisoformat(state.last_run).astimezone()
                            if last_local >= target_today:
                                # Already ran today - sleep until tomorrow's window.
                                target_tomorrow = target_today + timedelta(days=1)
                                secs = (target_tomorrow - now_local).total_seconds()
                                await self._wait_or_trigger(task_id, min(secs, self._poll_interval))
                                continue
                        except ValueError:
                            pass
                elif state.last_run:
                    # Interval-based scheduling.
                    try:
                        last = datetime.fromisoformat(state.last_run)
                        elapsed = (datetime.now(timezone.utc) - last).total_seconds()
                        if elapsed < task.interval:
                            await self._wait_or_trigger(task_id, self._poll_interval)
                            continue
                    except ValueError:
                        pass

            registry = self._connectors
            # A login retry probes its approved connector at dispatch, after any writer wait.
            requires = [cid for cid in task.requires if not retry or cid != retry["connector"]]
            down = await registry.signed_out(requires) if registry is not None and requires else []
            if self._states.get(task_id) is not state:
                return
            if (state.command_needs_manual_run or state.unblock.get("granted")
                    or (state.unblock.get("reviewing") and not self.is_queued(task_id))):
                continue
            if not triggered and self.is_queued(task_id):
                continue
            if down:
                previous_offer = state.unblock
                cid, argv = registry.login_offer(task.requires)
                if argv:
                    self._offer_command(state, execution_task(task), argv, f"Sign in to {cid} for {task.skill}.", cid)
                else:
                    state.unblock = {}
                reason = "Waiting for sign-in: " + ", ".join(down)
                if state.status != "blocked" or state.last_error != reason or previous_offer != state.unblock:
                    state.status = "blocked"
                    state.last_error = reason
                    self._save_state(state)
                    log.info("Task %s: %s", task_id, reason)
                # A manual run cannot bypass this gate, so consume its trigger.
                # Left set, _wait_or_trigger returns instantly and the loop spins
                # at full CPU, starving the event loop that serves the dashboard.
                if triggered:
                    self._triggers[task_id].clear()
                await self._wait_or_trigger(task_id, self._auth_retry_interval)
                continue
            if state.status == "blocked":
                state.unblock = {}
                # The connector is back; a writer may still wait for the lock, so stop blaming it.
                state.status = "idle"
                state.last_error = ""
                self._save_state(state)

            # A cheap pre-check can confirm nothing changed and skip the model run. The
            # last output carries forward, minus any old error the assistant task would re-raise.
            if not triggered and task.precheck:
                started = time.monotonic()
                unchanged = await self._prechecker(task)
                if self._states.get(task_id) is not state:
                    return
                if unchanged:
                    output = dict(state.last_output)
                    details = output.get("details")
                    if isinstance(details, dict) and "error" in details:
                        output["details"] = {k: v for k, v in details.items() if k != "error"}
                    output.update({"summary": "Nothing new since the last run", "status": "success"})
                    state.status = "success"
                    state.output_at = state.output_at or state.last_run
                    state.last_run = datetime.now(timezone.utc).isoformat()
                    state.verified_at = state.last_run
                    state.last_completed_error = ""
                    state.legacy_failure_at = ""
                    state.last_duration = round(time.monotonic() - started, 1)
                    state.last_output = output
                    state.run_count += 1
                    state.last_error = ""
                    state.retry_at = ""
                    self._save_state(state)
                    log.info("Task %s: pre-check unchanged, skipped agent run", task_id)
                    await self._wait_or_trigger(task_id, self._poll_interval)
                    continue

            # Auth check
            ready = await self._check_auth(task)
            if self._states.get(task_id) is not state:
                return
            if not ready:
                state.status = "auth-failed"
                state.last_error = runtime_unavailable_message(task)
                self._save_state(state)
                if triggered:
                    self._triggers[task_id].clear()
                log.info("Task %s: auth failed, skipping", task_id)
                await self._wait_or_trigger(task_id, self._auth_retry_interval)
                continue

            # Run the task. Writers (tasks that rewrite workspace docs / auto-commit) are
            # serialised against each other via _writer_lock; everything else runs
            # freely in parallel, including alongside a writer.
            lock_cm = self._writer_slot(task_id) if task.writer else nullcontext()
            async with lock_cm:
                if self._states.get(task_id) is not state:
                    return
                if (latest := self._load_tasks_map().get(task_id)) is None or latest.config_error:
                    continue
                if task_id in self._cancelled and self.is_queued(task_id):
                    continue  # The replacement trigger needs a fresh poll through every gate.
                if retry and (cid := retry["connector"]):
                    registry.refresh()
                    definition = retry["connector_definition"]
                    verdict = ""
                    verified = False
                    if registry.by_id.get(cid) == definition and definition.check:
                        registry.forget_verdict(cid)
                        verdict, _ = await registry.verdict(cid)
                        registry.refresh()
                        verified = verdict == "success" and registry.by_id.get(cid) == definition
                    if self._command_retries.get(task_id) is not retry:
                        continue
                if retry:
                    latest = self._load_tasks_map().get(task_id)
                    if latest:
                        task = execution_task(latest)
                    if not latest or not command_matches(retry, task):
                        self._triggers[task_id].clear()
                        continue
                    if retry["connector"] and not verified:
                        self._triggers[task_id].clear()
                        state.status = "blocked"
                        state.command_needs_manual_run = registry.by_id.get(cid) != definition or verdict != "auth-failed"
                        state.command_result = state.last_error = f"Check the {cid} connector and its sign-in before retrying."
                        self._save_state(state)
                        continue
                if task_id in self._cancelled:
                    self._cancelled.discard(task_id)
                    self._triggers[task_id].clear()
                else:
                    if not retry:
                        task = execution_task(task)
                    source = "manual" if self._triggers[task_id].is_set() else "scheduled"
                    self._triggers[task_id].clear()
                    state.unblock = {}
                    state.status = "running"
                    state.last_error = ""
                    self._save_state(state)
                    log.info("Task %s: starting (%s)", task_id, source)
                    act_id = self._activity().start(
                        "skill", task.skill, source, task_id=task.id,
                        backend=task_engine(task), connection_id=task.connection, workspace=task.dir,
                    )

                    start = time.monotonic()
                    run = asyncio.create_task(self._run_task(task))
                    finished = asyncio.get_running_loop().create_future()
                    self._active_runs[task_id] = (act_id, run, finished, asyncio.current_task())
                    outcome = "error"
                    try:
                        outcome = await self._finish_run(task, state, act_id, run, start)
                    except Exception as exc:
                        self._activity().finish(act_id, "error", str(exc))
                        raise
                    finally:
                        self._active_runs.pop(task_id, None)
                        finished.set_result(outcome)

            if self._running:
                await self._wait_or_trigger(task_id, self._poll_interval)

    async def _finish_run(self, task: TaskConfig, state: TaskState, act_id: str,
                          run: asyncio.Task, start: float) -> str:
        try:
            status, output, error, session_id = await run
        except asyncio.CancelledError as exc:
            if asyncio.current_task().cancelling():
                raise
            status, error = "interrupted", ""
            session_id = exc.session_id if isinstance(exc, WorkerInterrupted) else ""
            output = {**state.last_output, "status": status,
                      "summary": "Run interrupted. Completed actions still apply."}
            if task.id == "roosta-engineer" and state.last_output.get("status") not in ("interrupted", "error"):
                output["delivery_summary"] = state.last_output.get("summary", "")
            details = output.get("details")
            if isinstance(details, dict):
                output["details"] = {k: v for k, v in details.items() if k != "error"}

        duration = time.monotonic() - start
        if session_id:
            self._activity().set_session(act_id, session_id)
        if status == "blocked":
            reason = self._offer_command(state, task, output["details"]["command"], error)
            if reason:
                status = "error"
                error = f"Cannot offer package approval. {reason}"
                output = {**output, "status": status, "summary": error}
        state.status = status
        previous_stamp = state.output_at or state.last_run
        state.last_run = datetime.now(timezone.utc).isoformat()
        if status == "success":
            state.legacy_failure_at = ""
            state.verified_at = state.last_run
            state.last_completed_error = ""
        elif status in ("error", "blocked"):
            state.legacy_failure_at = ""
            state.last_failure_at = state.last_run
            state.last_completed_error = error or "last run failed"
        elif status == "interrupted" and state.last_completed_error and not state.last_failure_at:
            state.legacy_failure_at = state.legacy_failure_at or previous_stamp or state.last_run
        state.output_at = previous_stamp if status == "interrupted" else state.last_run
        state.last_duration = round(duration, 1)
        previous = (state.last_output or {}).get("details")
        state.last_output = reconcile_board_output(task.id, status, output, previous)
        state.run_count += 1
        state.last_error = error
        state.retry_at = (
            (datetime.now(timezone.utc) + timedelta(seconds=self._offline_retry)).isoformat()
            if status == "error" and ai_backend.is_offline_failure(outcome_summary(output, error))
            else ""
        )
        try:
            self._save_state(state)
        except OSError as exc:
            if status != "interrupted":
                raise
            state.status = status = "error"
            state.last_error = error = f"Could not save interrupted worker state: {exc}"
            state.last_completed_error = error
            state.last_failure_at = state.last_run
            state.legacy_failure_at = ""
            state.last_output.update(status=status, summary=error)
            try:
                self._save_state(state)
            except OSError:
                log.exception("Task %s: could not persist the cache error either", task.id)
        recorded = self._activity().finish(
            act_id,
            status if status in ("interrupted", "blocked", "error") else "success",
            outcome_summary(state.last_output, error),
        )
        if status == "interrupted" and not recorded:
            return "activity write failed"
        log.info("Task %s: finished in %.1fs with status=%s", task.id, duration, status)
        return status

    async def _wait_or_trigger(self, task_id: str, timeout: float) -> None:
        """Sleep up to `timeout`s, returning early if the task is triggered."""
        ev = self._triggers.get(task_id)
        if ev is None:
            await asyncio.sleep(timeout)
            return
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
