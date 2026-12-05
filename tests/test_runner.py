import asyncio
import json
import os
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roosta import scheduler
from roosta import ai_settings
from roosta import cursor_sessions, task_config
from roosta import app as appmod
from roosta.activity_log import ActivityLog


class FakeActivity:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self._next = 0

    def start(self, kind: str, label: str, source: str, **kwargs) -> str:
        self._next += 1
        eid = f"act-{self._next}"
        self.events.append({
            "event": "start", "id": eid, "kind": kind, "label": label, "source": source, **kwargs,
        })
        return eid

    def set_session(self, eid: str, session_id: str) -> None:
        self.events.append({"event": "session", "id": eid, "session_id": session_id})

    def finish(self, eid: str, status: str = "success", summary: str = "") -> bool:
        self.events.append({"event": "finish", "id": eid, "status": status, "summary": summary})
        return True


async def wait_until(predicate, timeout: float = 1.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


async def always_authed(_task=None) -> bool:
    return True


def cached_state(cache_dir: Path, task_id: str) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{task_id}.json").write_text(json.dumps({
        "status": "success",
        "last_run": datetime.now(timezone.utc).isoformat(),
        "last_duration": 0.1,
        "last_output": {"summary": "previous run"},
        "run_count": 1,
        "last_error": "",
    }))


class FakeConnectors:
    """A one-connector set: `teams`, whose sign-in verdict a test controls."""

    def __init__(self, status=None, on_check=None):
        self._status = status or (lambda: "success")
        self._on_check = on_check or (lambda: None)

    def login_offer(self, requires):
        return "teams", ["msteams", "login"]

    async def signed_out(self, requires):
        if "teams" not in requires:
            return []
        self._on_check()
        return ["Teams (run `msteams login`)"] if self._status() == "auth-failed" else []


def make_runner(
    tmp_path: Path,
    tasks: list[task_config.TaskConfig],
    executor,
    auth_checker=always_authed,
    teams_auth_status=None,
    task_loader=None,
    on_check=None,
    prechecker=None,
):
    return scheduler.TaskRunner(
        task_loader=task_loader or (lambda: tasks),
        auth_checker=auth_checker,
        task_executor=executor,
        connector_registry=FakeConnectors(teams_auth_status, on_check),
        prechecker=prechecker,
        activity_log=FakeActivity(),
        cache_dir=tmp_path / "cache",
        tasks_file=tmp_path / "tasks.yaml",
        startup_delay=0,
        poll_interval=0.02,
        auth_retry_interval=0.02,
        weekday_interval=0.02,
        watch_config=False,
        reconcile_interval=0,
    )


def test_interval_task_runs_automatically_when_due(tmp_path):
    async def scenario():
        started: list[str] = []

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            return "success", {"summary": "ran", "status": "success"}, "", ""

        runner = make_runner(tmp_path, [task_config.TaskConfig(id="scheduled", skill="skill", interval=3600)], executor)
        runner.start()
        try:
            await wait_until(lambda: started == ["scheduled"])
            state = runner.get_state("scheduled")
            assert state["status"] == "success"
            assert state["run_count"] == 1
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_manual_trigger_bypasses_interval_gate(tmp_path):
    async def scenario():
        cache_dir = tmp_path / "cache"
        cached_state(cache_dir, "manual")
        started: list[str] = []

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            return "success", {"summary": "manual ran", "status": "success"}, "", ""

        runner = make_runner(tmp_path, [task_config.TaskConfig(id="manual", skill="skill", interval=3600)], executor)
        runner.start()
        try:
            await asyncio.sleep(0.05)
            assert started == []

            assert runner.trigger("manual") is True
            await wait_until(lambda: started == ["manual"])
            assert runner.get_state("manual")["run_count"] == 2
            assert runner._activity().events[0]["source"] == "manual"
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_days_of_week_gate_blocks_scheduled_run_but_not_manual_run(tmp_path):
    async def scenario():
        started: list[str] = []

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            return "success", {"summary": "ran", "status": "success"}, "", ""

        current_day = datetime.now().astimezone().strftime("%A").lower()
        blocked_day = "monday" if current_day != "monday" else "tuesday"
        task = task_config.TaskConfig(
            id="weekly",
            skill="skill",
            run_at="00:00",
            days_of_week=[blocked_day],
        )
        runner = make_runner(tmp_path, [task], executor)
        runner.start()
        try:
            await asyncio.sleep(0.05)
            assert started == []

            assert runner.trigger("weekly") is True
            await wait_until(lambda: started == ["weekly"])
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_missed_weekly_slot_finds_the_latest_scheduled_day():
    tz = timezone.utc
    monday = datetime(2026, 11, 2, 17, 0, tzinfo=tz)
    friday_run = "2026-10-23T09:25:00+00:00"  # ran the Friday before last
    assert scheduler.missed_weekly_slot(["friday"], "10:00", friday_run, monday) is True
    assert scheduler.missed_weekly_slot(["friday"], "10:00", "2026-10-30T10:01:00+00:00", monday) is False
    assert scheduler.missed_weekly_slot(["friday"], "10:00", "", monday) is False  # never ran
    # Monday 08:00, task due Monday 09:00: last week's slot is the latest, and it ran.
    early = datetime(2026, 11, 2, 8, 0, tzinfo=tz)
    assert scheduler.missed_weekly_slot(["monday"], "09:00", "2026-10-26T09:00:30+00:00", early) is False
    assert scheduler.missed_weekly_slot(["monday"], "09:00", "2026-10-19T09:00:30+00:00", early) is True


def test_weekly_task_missed_on_its_day_catches_up_on_an_off_day(tmp_path):
    async def scenario():
        started: list[str] = []

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            return "success", {"summary": "ran", "status": "success"}, "", ""

        now_local = datetime.now().astimezone()
        yesterday = (now_local - timedelta(days=1)).strftime("%A").lower()
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        (cache_dir / "weekly.json").write_text(json.dumps({
            "status": "success",
            "last_run": (now_local - timedelta(days=8)).isoformat(),
            "last_output": {}, "run_count": 1, "last_error": "",
        }))
        runner = make_runner(tmp_path, [task_config.TaskConfig(
            id="weekly", skill="skill", run_at="00:00", days_of_week=[yesterday],
        )], executor)
        runner.start()
        try:
            await wait_until(lambda: started == ["weekly"])
            await asyncio.sleep(0.1)
            assert started == ["weekly"]  # one catch-up, not a loop
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_non_writer_tasks_run_in_parallel(tmp_path):
    async def scenario():
        started: dict[str, float] = {}
        release = asyncio.Event()

        async def executor(task: task_config.TaskConfig, **_):
            started[task.id] = asyncio.get_running_loop().time()
            await release.wait()
            return "success", {"summary": f"{task.id} ran", "status": "success"}, "", ""

        tasks = [
            task_config.TaskConfig(id="reader-a", skill="a", interval=3600),
            task_config.TaskConfig(id="reader-b", skill="b", interval=3600),
        ]
        runner = make_runner(tmp_path, tasks, executor)
        runner.start()
        try:
            await wait_until(lambda: set(started) == {"reader-a", "reader-b"})
            assert abs(started["reader-a"] - started["reader-b"]) < 0.05
        finally:
            release.set()
            await runner.stop()

    asyncio.run(scenario())


def test_writer_tasks_serialise_but_reader_runs_alongside_writer(tmp_path):
    async def scenario():
        writer_started: list[str] = []
        reader_started = asyncio.Event()
        first_writer_started = asyncio.Event()
        first_writer_release = asyncio.Event()
        second_writer_started = asyncio.Event()

        async def executor(task: task_config.TaskConfig, **_):
            if task.writer:
                writer_started.append(task.id)
                if len(writer_started) == 1:
                    first_writer_started.set()
                    await first_writer_release.wait()
                else:
                    second_writer_started.set()
            else:
                reader_started.set()
            return "success", {"summary": f"{task.id} ran", "status": "success"}, "", ""

        tasks = [
            task_config.TaskConfig(id="writer-a", skill="wa", interval=3600, writer=True),
            task_config.TaskConfig(id="writer-b", skill="wb", interval=3600, writer=True),
            task_config.TaskConfig(id="reader", skill="r", interval=3600),
        ]
        runner = make_runner(tmp_path, tasks, executor)
        runner.start()
        try:
            await wait_until(lambda: first_writer_started.is_set() and reader_started.is_set())
            await asyncio.sleep(0.05)
            assert not second_writer_started.is_set()

            first_writer_release.set()
            await wait_until(second_writer_started.is_set)
            assert set(writer_started) == {"writer-a", "writer-b"}
        finally:
            first_writer_release.set()
            await runner.stop()

    asyncio.run(scenario())


def test_writer_waiting_on_lock_names_the_holder_not_a_stale_teams_block(tmp_path):
    async def scenario():
        teams_status = "auth-failed"
        holder_started = asyncio.Event()
        release = asyncio.Event()
        started: list[str] = []

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            if task.id == "office-director":
                holder_started.set()
                await release.wait()
            return "success", {"summary": "ran", "status": "success"}, "", ""

        tasks = [
            task_config.TaskConfig(id="office-director", skill="od", interval=3600, writer=True),
            task_config.TaskConfig(id="incident-tracker", skill="it", interval=3600, writer=True, requires=["teams"]),
        ]
        runner = make_runner(tmp_path, tasks, executor, teams_auth_status=lambda: teams_status)
        runner.start()
        try:
            await wait_until(holder_started.is_set)
            await wait_until(lambda: runner.get_state("incident-tracker")["status"] == "blocked")
            assert runner.get_state("incident-tracker")["waiting_behind"] == ""

            teams_status = "success"
            await wait_until(lambda: runner.get_state("incident-tracker")["waiting_behind"] == "office-director")
            state = runner.get_state("incident-tracker")
            assert (state["status"], state["last_error"]) == ("idle", "")
            assert runner.get_state("office-director")["waiting_behind"] == ""

            release.set()
            await wait_until(lambda: "incident-tracker" in started)
            await wait_until(lambda: runner.get_state("incident-tracker")["status"] == "success")
            assert runner.get_state("incident-tracker")["waiting_behind"] == ""
        finally:
            release.set()
            await runner.stop()

    asyncio.run(scenario())


def test_auth_failure_clears_manual_trigger_instead_of_staying_queued(tmp_path):
    async def scenario():
        cache_dir = tmp_path / "cache"
        cached_state(cache_dir, "manual")

        async def executor(task: task_config.TaskConfig, **_):
            pytest.fail("task executor should not run when auth fails")

        async def auth_checker(_task) -> bool:
            return False

        runner = make_runner(
            tmp_path,
            [task_config.TaskConfig(id="manual", skill="skill", interval=3600)],
            executor,
            auth_checker=auth_checker,
        )
        runner.start()
        try:
            assert runner.trigger("manual") is True
            await wait_until(lambda: runner.get_state("manual")["status"] == "auth-failed")
            assert runner.get_state("manual")["queued"] is False
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_teams_dependent_task_waits_for_auth_recovery_without_spawning_agent(tmp_path):
    async def scenario():
        started: list[str] = []
        teams_status = "auth-failed"

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            return "success", {"summary": "ran", "status": "success"}, "", ""

        runner = make_runner(
            tmp_path,
            [
                task_config.TaskConfig(
                    id="support",
                    skill="support-watch",
                    interval=3600,
                    requires=["teams"],
                )
            ],
            executor,
            teams_auth_status=lambda: teams_status,
        )
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("support")["status"] == "blocked")
            assert started == []
            assert runner.get_state("support")["run_count"] == 0
            assert runner.get_state("support")["last_error"] == "Waiting for sign-in: Teams (run `msteams login`)"
            assert runner._activity().events == []

            teams_status = "success"
            await wait_until(lambda: started == ["support"])
            assert runner.get_state("support")["status"] == "success"
            assert runner.get_state("support")["last_error"] == ""
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_teams_blocked_manual_trigger_clears_instead_of_spinning(tmp_path):
    """Run now on a Teams-blocked task must consume its trigger.

    Left set, _wait_or_trigger returns without ever awaiting, so the poll loop
    re-reads tasks.yaml and every SKILL.md in a tight loop that yields nothing -
    monopolising the event loop that serves the dashboard. The scenario runs on a
    daemon thread so that failure reports here rather than wedging the suite.
    """
    async def scenario():
        loads = 0

        def counting_loader():
            nonlocal loads
            loads += 1
            return [
                task_config.TaskConfig(
                    id="support",
                    skill="support-watch",
                    interval=3600,
                    requires=["teams"],
                )
            ]

        async def executor(task: task_config.TaskConfig, **_):
            pytest.fail("task executor should not run while Teams auth is failed")

        runner = make_runner(
            tmp_path,
            [],
            executor,
            teams_auth_status=lambda: "auth-failed",
            task_loader=counting_loader,
        )
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("support")["status"] == "blocked")
            assert runner.trigger("support") is True
            await wait_until(lambda: runner.get_state("support")["queued"] is False)

            before = loads
            await asyncio.sleep(0.2)
            # A 0.02s retry interval allows ~10 passes in that window; a spinning
            # loop would manage thousands.
            assert loads - before < 100
        finally:
            await runner.stop()

    outcome: dict = {}

    def run_scenario() -> None:
        try:
            asyncio.run(scenario())
        except BaseException as exc:  # re-raised on the test thread below
            outcome["error"] = exc

    thread = threading.Thread(target=run_scenario, daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive(), "poll loop never yielded - the Teams gate is spinning"
    if "error" in outcome:
        raise outcome["error"]


def test_unchanged_precheck_after_offline_retry_resumes_interval_and_preserves_items(tmp_path):
    async def scenario():
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        item = {"id": "self-chat-existing", "title": "Existing command"}
        (cache_dir / "self-chat-commands.json").write_text(json.dumps({
            "status": "error",
            "last_run": datetime.now(timezone.utc).isoformat(),
            "retry_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            "last_duration": 50.0,
            "last_output": {
                "summary": "Processed 0 new self-chat messages",
                "status": "success",
                "details": {"items": [item],
                            "error": "teams_get_thread returned AUTH_REQUIRED"},
            },
            "run_count": 10,
            "last_error": "AUTH_REQUIRED",
            "last_completed_error": "AUTH_REQUIRED",
        }))

        async def unchanged(_task):
            return True

        async def executor(_task: task_config.TaskConfig, **_):
            pytest.fail("an unchanged pre-check should not start an agent")

        runner = make_runner(
            tmp_path,
            [task_config.TaskConfig(
                id="self-chat-commands",
                skill="self-chat-commands",
                interval=600,
                precheck="check-inbox",
            )],
            executor,
            prechecker=unchanged,
        )
        runner.start()
        try:
            await wait_until(
                lambda: runner.get_state("self-chat-commands")["run_count"] == 11
            )
            await asyncio.sleep(3 * runner._poll_interval)
            state = runner.get_state("self-chat-commands")
            assert state["run_count"] == 11
            assert state["retry_at"] == ""
            assert state["last_completed_error"] == ""
            assert state["status"] == "success"
            assert state["last_output"]["summary"] == "Nothing new since the last run"
            assert state["last_output"]["details"]["items"] == [item]
            assert state["verified_at"] == state["last_run"] > state["output_at"]
            # The successful probe read disproves the earlier auth error.
            assert "error" not in state["last_output"]["details"]
            assert runner._activity().events == []
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("failed_output", [
    {}, {"summary": "blocked", "status": "error", "details": {"reason": "could not read the board"}},
    {"summary": "snapshot failed", "status": "error", "details": {"items": []}},
    {"status": "error", "details": {"items": [{"id": "partial", "title": "Incomplete read"}],
                                    "merges": {"existing-card": "partial"}}},
])
def test_failed_run_keeps_the_previous_board_items(tmp_path, failed_output):
    async def scenario():
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        item = {"id": "existing-card", "title": "Existing card"}
        (cache_dir / "assistant.json").write_text(json.dumps({
            "status": "success", "last_run": "2020-01-01T00:00:00+00:00", "last_duration": 5.0,
            "last_output": {"summary": "ok", "status": "success", "details": {"items": [item]}},
            "run_count": 1, "last_error": "",
        }))

        async def executor(_task: task_config.TaskConfig, **_):
            return "error", dict(failed_output), "AI request failed", ""

        runner = make_runner(tmp_path, [task_config.TaskConfig(id="assistant", skill="assistant", interval=600)],
                             executor)
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("assistant")["run_count"] == 2)
            state = runner.get_state("assistant")
            assert state["status"] == "error" and state["last_error"] == "AI request failed"
            assert runner._activity().events[-1]["status"] == "error"
            assert state["last_output"]["details"]["items"] == [item]
            assert "merges" not in state["last_output"]["details"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_poll_loop_survives_a_crashing_precheck_and_still_serves_manual_runs(tmp_path):
    async def scenario():
        cached_state(tmp_path / "cache", "self-chat-commands")
        started: list[str] = []
        probes = 0

        async def flaky_probe(_task):
            nonlocal probes
            probes += 1
            if probes == 1:
                raise ProcessLookupError()
            return True

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            return "success", {"summary": "ran", "status": "success"}, "", ""

        task = task_config.TaskConfig(id="self-chat-commands", skill="self-chat-commands", interval=0,
                                 precheck="check-inbox")
        runner = make_runner(tmp_path, [task], executor, prechecker=flaky_probe)
        runner.start()
        try:
            await wait_until(lambda: probes >= 2)
            assert runner.trigger("self-chat-commands") is True
            await wait_until(lambda: started == ["self-chat-commands"])
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_manual_run_bypasses_unchanged_precheck(tmp_path):
    async def scenario():
        cache_dir = tmp_path / "cache"
        cached_state(cache_dir, "self-chat-commands")
        started: list[str] = []

        async def unchanged(_task):
            return True

        async def executor(task: task_config.TaskConfig, **_):
            started.append(task.id)
            return "success", {"summary": "forced run", "status": "success"}, "", ""

        runner = make_runner(
            tmp_path,
            [task_config.TaskConfig(
                id="self-chat-commands",
                skill="self-chat-commands",
                interval=600,
                precheck="check-inbox",
            )],
            executor,
            prechecker=unchanged,
        )
        runner.start()
        try:
            assert runner.trigger("self-chat-commands") is True
            await wait_until(lambda: started == ["self-chat-commands"])
            assert runner.get_state("self-chat-commands")["last_output"]["summary"] == "forced run"
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_http_manual_run_endpoint_starts_task(tmp_path, monkeypatch):
    async def scenario():
        from httpx import ASGITransport, AsyncClient

        cache_dir = tmp_path / "cache"
        cached_state(cache_dir, "manual")
        started = asyncio.Event()

        async def executor(task: task_config.TaskConfig, **_):
            started.set()
            return "success", {"summary": "started from API", "status": "success"}, "", ""

        runner = make_runner(tmp_path, [task_config.TaskConfig(id="manual", skill="skill", interval=3600)], executor)
        monkeypatch.setattr(appmod, "runner", runner)
        runner.start()
        try:
            transport = ASGITransport(app=appmod.app)
            async with AsyncClient(transport=transport, base_url="http://localhost") as client:
                response = await client.post("/api/tasks/manual/run")
                assert response.status_code == 200
                assert response.json() == {"triggered": True, "status": "queued"}

                await wait_until(started.is_set)
                state = (await client.get("/api/tasks/manual")).json()
                assert state["run_count"] == 2
                assert state["last_output"]["summary"] == "started from API"
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_load_tasks_reads_model_and_ignores_retired_fields(tmp_path, monkeypatch):
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text(
        "tasks:\n"
        "  - id: plain\n"
        "    skill: first\n"
        "  - id: old\n"
        "    skill: second\n"
        "    model: sonnet\n"
        "    allow_git_push: true\n"
        "    requires: [jira]\n"
        "    precheck: check-inbox --quiet\n"
    )
    monkeypatch.setattr(appmod.paths, "TASKS_FILE", tasks_file)
    plain, old = task_config.load_tasks()
    assert (plain.model, old.model) == ("", "sonnet")
    assert not old.unrestricted  # a retired privilege flag never grants anything
    assert old.requires == ["jira"] and old.precheck == "check-inbox --quiet"


def test_runner_starts_with_invalid_yaml_then_loads_repaired_tasks(tmp_path, monkeypatch):
    path = tmp_path / "tasks.yaml"
    path.write_text("tasks: [")
    monkeypatch.setattr(task_config.paths, "TASKS_FILE", path)
    runner = scheduler.TaskRunner(cache_dir=tmp_path, watch_config=False, reconcile_interval=0)
    spawned = []
    monkeypatch.setattr(runner, "_spawn", spawned.append)
    runner.start()
    assert not spawned
    path.write_text("tasks: [{id: repaired, skill: actor}]")
    runner._spawn_new_tasks()
    assert [task.id for task in spawned] == ["repaired"]
    asyncio.run(runner.stop())


def test_load_tasks_flags_fail_closed_on_non_boolean_values(tmp_path, monkeypatch):
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text(
        "tasks:\n"
        "  - id: typo\n"
        "    skill: first\n"
        "    unrestricted: true.\n"
        "    writer: \"false\"\n"
        "  - id: real\n"
        "    skill: second\n"
        "    unrestricted: true\n"
    )
    monkeypatch.setattr(appmod.paths, "TASKS_FILE", tasks_file)

    typo, real = task_config.load_tasks()

    assert typo.unrestricted is False
    assert typo.writer is False
    assert real.unrestricted is True


def test_shipped_tasks_yaml_flags_are_real_booleans():
    import yaml
    from roosta import paths
    flags = ("weekdays_only", "writer", "unrestricted", "sensor")
    for task in yaml.safe_load((paths.CORE_SKILLS_DIR / "setup" / "references" / "starter-tasks.yaml").read_text())["tasks"]:
        assert "connection" not in task
        for flag in flags:
            assert isinstance(task.get(flag, False), bool), (task["id"], flag)


def test_skill_description_reads_and_compacts_local_frontmatter(tmp_path):
    skill_dir = tmp_path / ".claude" / "skills" / "daily-brief"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: daily-brief\n"
        "description: >-\n"
        "  Summarises the latest activity\n"
        "  without adding noise.\n"
        "---\n"
        "# Daily brief\n"
    )

    assert task_config.skill_description("daily-brief", tmp_path) == (
        "Summarises the latest activity without adding noise."
    )
    assert task_config.skill_description("../daily-brief", tmp_path) == ""

    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: daily-brief\n"
        "description: Summarises activity: briefly and clearly.\n"
        "---\n"
    )
    assert task_config.skill_description("daily-brief", tmp_path) == (
        "Summarises activity: briefly and clearly."
    )


def test_worker_skill_preview_uses_runner_lookup_order(monkeypatch, tmp_path):
    task = task_config.TaskConfig(id="brief-worker", skill="daily-brief", dir=str(tmp_path / "work"))
    monkeypatch.setattr(appmod, "load_tasks_map", lambda: {task.id: task})
    monkeypatch.setattr(appmod.paths, "WORKSPACE", tmp_path / "workspace")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(appmod.paths, "CORE_SKILLS_DIR", tmp_path / "core")
    roots = [Path(task.dir) / ".agents/skills", tmp_path / "home/.agents/skills", tmp_path / "core"]
    for root in roots:
        skill = root / task.skill / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: daily-brief\n---\n# {root}\n")
    for root in (roots[2], roots[0], roots[1]):
        response = asyncio.run(appmod.api_task_skill(task.id))
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert json.loads(response.body) == {
            "skill": task.skill, "content": (root / task.skill / "SKILL.md").read_text(),
        }
        (root / task.skill / "SKILL.md").unlink()
    assert asyncio.run(appmod.api_task_skill(task.id)).status_code == 404
    assert asyncio.run(appmod.api_task_skill("unknown")).status_code == 404


def test_unscheduled_skills_lists_workspace_skills_no_worker_runs(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    monkeypatch.setattr(appmod.paths, "WORKSPACE", workspace)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(appmod.paths, "CORE_SKILLS_DIR", tmp_path / "core")
    for root, name in [(".agents/skills", "daily-brief"), (".agents/skills", "Skill-Auditor"),
                       (".claude/skills", "write-a-skill"), (".agents/skills", "actor"),
                       (".agents/skills", "sender"), (tmp_path / "home/.agents/skills", "global-only"),
                       (tmp_path / "core", "core-only")]:
        skill = (workspace / root if isinstance(root, str) else root) / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: Does {name}.\n---\n")
    (workspace / ".agents/skills/no-skill-file").mkdir()
    (workspace / ".agents/skills/.hidden").mkdir()
    (workspace / ".agents/skills/.hidden/SKILL.md").write_text("---\nname: hidden\n---\n")
    task = task_config.TaskConfig(id="brief", skill="daily-brief", dir=str(workspace))
    monkeypatch.setattr(appmod, "load_tasks_map", lambda: {task.id: task})

    response = asyncio.run(appmod.api_unscheduled_skills())

    assert response.headers["cache-control"] == "no-store"
    assert json.loads(response.body) == {"skills": [
        {"skill": "core-only", "description": "Does core-only."},
        {"skill": "Skill-Auditor", "description": "Does Skill-Auditor."},
        {"skill": "write-a-skill", "description": "Does write-a-skill."},
    ]}
    preview = asyncio.run(appmod.api_workspace_skill("write-a-skill"))
    assert preview.status_code == 200
    assert json.loads(preview.body)["content"].startswith("---\nname: write-a-skill")
    for refused in ("global-only", "no-skill-file", "../workspace", ".hidden"):
        assert asyncio.run(appmod.api_workspace_skill(refused)).status_code == 404


def test_workspace_skill_preview_rejects_symlinks_outside_the_skill_root(monkeypatch, tmp_path):
    monkeypatch.setattr(appmod.paths, "WORKSPACE", tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    outside = tmp_path / "private.md"
    outside.write_text("must not be exposed")
    skill = tmp_path / ".agents/skills/leaky/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.symlink_to(outside)

    response = asyncio.run(appmod.api_workspace_skill("leaky"))

    assert response.status_code == 400
    assert "content" not in json.loads(response.body)


@pytest.mark.parametrize("problem", ["symlink", "large", "encoding", "traversal"])
def test_worker_skill_preview_rejects_unsafe_documents(monkeypatch, tmp_path, problem):
    task = task_config.TaskConfig(id="worker", skill="preview-test", dir=str(tmp_path))
    monkeypatch.setattr(appmod, "load_tasks_map", lambda: {task.id: task})
    monkeypatch.setattr(appmod.paths, "WORKSPACE", tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(appmod.paths, "CORE_SKILLS_DIR", tmp_path / "core")
    skill = tmp_path / ".agents/skills" / task.skill / "SKILL.md"
    skill.parent.mkdir(parents=True)
    if problem == "symlink":
        outside = tmp_path / "private.md"
        outside.write_text("must not be exposed")
        skill.symlink_to(outside)
    elif problem == "large":
        skill.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    elif problem == "encoding":
        skill.write_bytes(b"\xff")
    else:
        task.skill = "../private"
    response = asyncio.run(appmod.api_task_skill(task.id))
    assert response.status_code == (404 if problem == "traversal" else 400)
    assert "content" not in json.loads(response.body)


def test_runtime_model_list_parsers():
    from roosta import ai_runtime, cursor_agent
    cursor = cursor_agent.parse_cursor_models(
        "Available models\n\n"
        "auto - Auto (default)\n"
        "gpt-5.6-sol-high - GPT-5.6 Sol 1M High\n"
    )
    ollama = ai_runtime.parse_ollama_models(
        "NAME ID SIZE MODIFIED\n"
        "qwen3.5:latest abc 6.6 GB 1 day ago\n"
        "qwen3.5:9b-mlx def 8.9 GB 1 day ago\n"
    )
    assert cursor == [
        {"id": "auto", "label": "Auto (default)"},
        {"id": "gpt-5.6-sol-high", "label": "GPT-5.6 Sol 1M High"},
    ]
    assert [model["id"] for model in ollama] == ["qwen3.5:latest", "qwen3.5:9b-mlx"]


def test_settings_edit_identity_and_schedule_in_tasks_yaml(tmp_path, monkeypatch):
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text(
        "tasks:\n"
        "  - id: local\n"
        "    skill: skill  # keep this comment\n"
        "    interval: 3600  # 1 hour\n"
        "    weekdays_only: true\n"
        "    writer: true  # and this one\n"
        "\n"
        "  - id: other\n"
        "    skill: skill\n"
    )
    task = task_config.TaskConfig(id="local", skill="skill", interval=3600, weekdays_only=True)
    runner = make_runner(tmp_path, [task], lambda _task: None)
    runner._tasks = runner._load_tasks()
    runner._states[task.id] = runner._load_state(task)
    runner._triggers[task.id] = asyncio.Event()

    state = runner.set_settings("local", {
        "name": "Local helper",
        "nickname": "Dwight",
        "description": "Does a thing: carefully # really",
        "schedule": {"mode": "daily", "run_at": "08:30", "days": "specific",
                     "days_of_week": ["friday", "monday"]},
    })

    assert (state["name"], state["nickname"]) == ("Local helper", "Dwight")
    assert state["description"] == state["custom_description"] == "Does a thing: carefully # really"
    assert (state["run_at"], state["days_of_week"], state["weekdays_only"]) == (
        "08:30", ["monday", "friday"], False)
    updated = tasks_file.read_text()
    assert "skill: skill  # keep this comment" in updated
    assert "writer: true  # and this one" in updated
    assert "weekdays_only" not in updated
    monkeypatch.setattr(appmod.paths, "TASKS_FILE", tasks_file)
    loaded = task_config.load_tasks_map()
    assert loaded["local"].nickname == "Dwight"
    assert loaded["local"].description == "Does a thing: carefully # really"
    assert loaded["local"].days_of_week == ["monday", "friday"]
    assert loaded["local"].run_at == "08:30"
    assert task_config._yaml_scalar("10:00") == '"10:00"'  # bare 10:00 is YAML base-60 600
    assert loaded["other"].nickname == ""

    runner.set_settings("local", {"nickname": "", "description": "",
                                  "schedule": {"mode": "interval", "interval": 7200, "days": "every"}})
    updated = tasks_file.read_text()
    assert "nickname" not in updated and "description" not in updated
    assert "run_at" not in updated and "days_of_week" not in updated
    assert "    interval: 7200\n" in updated  # stale "# 1 hour" goes with the old value
    assert runner.get_state("local")["run_at"] == ""


def test_settings_toggle_writer(tmp_path, monkeypatch):
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text("tasks:\n  - id: local\n    skill: skill\n    writer: true  # serialise\n")
    task = task_config.TaskConfig(id="local", skill="skill", writer=True)
    runner = make_runner(tmp_path, [task], lambda _task: None)
    runner._states[task.id] = runner._load_state(task)
    runner._triggers[task.id] = asyncio.Event()
    assert runner.get_state("local")["writer"] is True

    state = runner.set_settings("local", {"writer": False})

    assert state["writer"] is False
    assert tasks_file.read_text() == "tasks:\n  - id: local\n    skill: skill\n"
    monkeypatch.setattr(appmod.paths, "TASKS_FILE", tasks_file)
    assert task_config.load_tasks_map()["local"].writer is False


def test_settings_unrestricted_api(tmp_path, monkeypatch):
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text("tasks:\n  - id: local\n    skill: skill  # keep\n")
    monkeypatch.setattr(appmod.paths, "TASKS_FILE", tasks_file)
    task = task_config.load_tasks_map()["local"]
    runner = make_runner(tmp_path, [task], lambda _task: None)
    runner._states[task.id] = runner._load_state(task)
    runner._states[task.id].status = "running"
    monkeypatch.setattr(appmod, "runner", runner)
    url = "/api/tasks/local/settings"
    client = TestClient(appmod.app, base_url="http://localhost", client=("127.0.0.1", 1234))
    remote = TestClient(appmod.app, base_url="http://localhost", client=("192.0.2.1", 1234))
    assert remote.post(url, json={"unrestricted": True}).status_code == 403
    assert client.post(url, json={"unrestricted": True}, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert client.get("/api/tasks").json()[0]["unrestricted"] is False
    assert client.post(url, json={"unrestricted": True}).json()["unrestricted"] is True
    assert task_config.load_tasks_map()["local"].unrestricted is True
    assert task.unrestricted is False  # executing run keeps its config
    assert remote.post(url, json={"nickname": "Helper"}).json()["unrestricted"] is True
    saved = tasks_file.read_bytes()
    for invalid in ("true", "false", 1, 0, None, {}, []):
        assert client.post(url, json={"unrestricted": invalid}).status_code == 400
    assert tasks_file.read_bytes() == saved
    assert client.post(url, json={"unrestricted": False}).json()["unrestricted"] is False
    assert task_config.load_tasks_map()["local"].unrestricted is False
    assert "skill: skill  # keep" in tasks_file.read_text()


def test_unrestricted_state_uses_config_at_startup_and_on_poll(tmp_path):
    task = task_config.TaskConfig(id="local", skill="skill", unrestricted=True)
    runner = make_runner(tmp_path, [task], lambda _task: pytest.fail("unexpected run"))
    assert runner._load_state(task).unrestricted is True
    cached_state(tmp_path / "cache", task.id)
    cache = tmp_path / "cache" / "local.json"
    cache.write_text(json.dumps({**json.loads(cache.read_text()), "unrestricted": False}))

    async def scenario():
        runner.start()
        try:
            assert runner.get_states()[0]["unrestricted"] is True
            task.unrestricted = False
            await wait_until(lambda: runner.get_states()[0]["unrestricted"] is False)
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_settings_reject_bad_input(tmp_path):
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text("tasks:\n  - id: local\n    skill: skill\n")
    task = task_config.TaskConfig(id="local", skill="skill")
    runner = make_runner(tmp_path, [task], lambda _task: None)
    runner._states[task.id] = runner._load_state(task)
    runner._triggers[task.id] = asyncio.Event()
    for body in (
        {"nickname": "x" * 25},
        {"schedule": {"mode": "daily", "run_at": "25:00"}},
        {"schedule": {"mode": "interval", "interval": 10}},
        {"schedule": {"mode": "interval", "interval": 600, "days": "specific", "days_of_week": []}},
        {"writer": "true"},
    ):
        with pytest.raises(ValueError):
            runner.set_settings("local", body)
    assert tasks_file.read_text() == "tasks:\n  - id: local\n    skill: skill\n"


def test_runtime_options_list_ai_connections(monkeypatch):
    data = {"default": "a" * 32, "connections": [{"id": "a" * 32, "provider": "cursor"}]}
    monkeypatch.setattr(ai_settings.ai_connections, "load", lambda: data)
    monkeypatch.setattr(ai_settings.ai_backend, "default_connection", lambda: data["default"])
    assert asyncio.run(ai_settings.available_runtime_options()) == {
        "connections": data["connections"], "default_connection": "a" * 32}


def fake_connection_run(monkeypatch, text, captured=None):
    """Stand in for one AI connection run that prints `text`."""
    class Run:
        backend, env = "pi", {}
        session_id = "11111111-1111-4111-8111-111111111111"

        def text(self, output):
            return output

    def prepare(connection, workspace, **kwargs):
        if captured is not None:
            captured.update(connection=connection, workspace=workspace, **kwargs)
        return Run()

    async def stream(_run, prompt, **_kwargs):
        if captured is not None:
            captured["prompt"] = prompt
        yield text

    monkeypatch.setattr(scheduler.ai_backend, "prepare", prepare)
    monkeypatch.setattr(scheduler.ai_backend, "stream", stream)
    monkeypatch.setattr(scheduler.ai_connections, "get", lambda *_a, **_k: {"id": "c" * 32, "provider": "anthropic"})


@pytest.mark.parametrize("unrestricted,profile", [(False, "safe"), (True, "unrestricted")])
def test_run_task_runs_the_connection_and_parses_task_output(tmp_path, monkeypatch, unrestricted, profile):
    captured = {}
    fake_connection_run(monkeypatch, '<task-output>{"summary":"ok","status":"success","details":{"x":1}}</task-output>',
                        captured)
    status, output, error, session_id = asyncio.run(scheduler.run_task(
        task_config.TaskConfig(id="x", skill="skill", dir=str(tmp_path), unrestricted=unrestricted), idle_timeout=1))
    assert (status, error) == ("success", "")
    assert output == {"summary": "ok", "status": "success", "details": {"x": 1}}
    assert session_id == "11111111-1111-4111-8111-111111111111"
    assert captured["workspace"] == str(tmp_path) and captured["profile"] == profile
    assert "'skill'" in captured["prompt"] and "<task-output>" in captured["prompt"]


def test_run_task_without_an_ai_connection_says_how_to_add_one(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler.ai_connections, "load", lambda: {"default": "", "connections": []})
    status, _, error, session = asyncio.run(scheduler.run_task(
        task_config.TaskConfig(id="x", skill="skill", dir=str(tmp_path)), session_id="original", idle_timeout=1))
    assert status == "error" and error == "Choose an AI connection in Settings"
    assert session == "original"


@pytest.mark.parametrize("text", ["I am still checking the workspace.", "<task-output>not json</task-output>"])
def test_run_without_a_valid_task_output_is_an_error(tmp_path, monkeypatch, text):
    fake_connection_run(monkeypatch, text)
    status, output, error, _ = asyncio.run(scheduler.run_task(
        task_config.TaskConfig(id="x", skill="skill", dir=str(tmp_path)), idle_timeout=1))
    assert (status, output["status"]) == ("error", "unknown")
    assert error == "Harness did not return a valid <task-output> result"


@pytest.mark.parametrize("given,expected", [
    ("ok", "success"), ("complete", "success"), ("Completed", "success"),
    ("failed", "error"), ("maybe", "error"), ("partial", "error"),
])
def test_task_output_status_synonyms_are_normalised(tmp_path, monkeypatch, given, expected):
    fake_connection_run(monkeypatch, f"<task-output>{json.dumps({'summary': 's', 'status': given})}</task-output>")
    status, output, error, _ = asyncio.run(scheduler.run_task(
        task_config.TaskConfig(id="x", skill="skill", dir=str(tmp_path)), idle_timeout=1))
    assert status == expected
    assert output["summary"] == "s"
    assert bool(error) == (expected == "error")


def test_get_states_exposes_run_at_and_days(tmp_path):
    """A run_at task must surface its scheduled time and calendar restrictions through the API,
    not just an interval - the frontend can't render the schedule otherwise."""
    async def scenario():
        async def executor(task, **_):
            return "success", {"summary": "ok", "status": "success"}, "", ""

        runner = make_runner(tmp_path, [
            task_config.TaskConfig(
                id="timed",
                skill="s",
                run_at="09:00",
                weekdays_only=True,
                days_of_week=["monday"],
            ),
            task_config.TaskConfig(id="polled", skill="s", interval=3600),
        ], executor)
        runner.start()
        try:
            states = {s["id"]: s for s in runner.get_states()}
            assert states["timed"]["run_at"] == "09:00"
            assert states["timed"]["weekdays_only"] is True
            assert states["timed"]["days_of_week"] == ["monday"]
            assert states["polled"]["run_at"] == ""
            assert states["polled"]["weekdays_only"] is False
            assert states["polled"]["days_of_week"] == []
        finally:
            await runner.stop()

    asyncio.run(scenario())




def test_cancel_queued_clears_manual_trigger(tmp_path):
    async def scenario():
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def executor(task: task_config.TaskConfig, **_):
            if task.id == "writer-a":
                first_started.set()
                await release_first.wait()
            return "success", {"summary": "ran", "status": "success"}, "", "sess-1"

        runner = make_runner(
            tmp_path,
            [
                task_config.TaskConfig(id="writer-a", skill="skill", interval=3600, writer=True),
                task_config.TaskConfig(id="writer-b", skill="skill", interval=3600, writer=True),
            ],
            executor,
        )
        runner.start()
        try:
            assert runner.trigger("writer-a") is True
            await wait_until(first_started.is_set)
            assert runner.trigger("writer-b") is True
            await wait_until(lambda: runner.get_state("writer-b")["queued"] is True)
            assert runner.cancel_queued("writer-b") is True
            assert runner.get_state("writer-b")["queued"] is False
            release_first.set()
            await wait_until(lambda: runner.get_state("writer-a")["run_count"] >= 1)
            assert runner.get_state("writer-b")["run_count"] == 0
        finally:
            release_first.set()
            await runner.stop()

    asyncio.run(scenario())


def test_cancelled_writer_replacement_uses_fresh_permissions(tmp_path):
    async def scenario():
        grants = []
        worker = task_config.TaskConfig(id="writer", skill="read", writer=True, unrestricted=True)
        tasks = [worker]

        async def execute(task):
            grants.append(task.unrestricted)
            return "success", {}, "", ""

        runner = make_runner(tmp_path, tasks, execute)
        cached_state(runner._cache_dir, worker.id)
        runner.start()
        try:
            async with runner._writer_slot("other"):
                runner.trigger(worker.id)
                await wait_until(lambda: runner.waiting_behind(worker.id) == "other")
                assert runner.cancel_queued(worker.id)
                tasks[0] = scheduler.replace(worker, unrestricted=False)
                runner.trigger(worker.id)
            await wait_until(lambda: runner.get_state(worker.id)["run_count"] == 2)
            assert grants == [False] and not runner.is_queued(worker.id)
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_cancel_queued_rejects_running_task(tmp_path):
    async def scenario():
        release = asyncio.Event()

        async def executor(task: task_config.TaskConfig, **_):
            release.set()
            await asyncio.Event().wait()

        runner = make_runner(
            tmp_path,
            [task_config.TaskConfig(id="writer", skill="skill", interval=3600, writer=True)],
            executor,
        )
        runner.start()
        try:
            assert runner.trigger("writer") is True
            await wait_until(lambda: runner.get_state("writer")["status"] == "running")
            assert runner.cancel_queued("writer") is False
        finally:
            release.set()
            await runner.stop()

    asyncio.run(scenario())


def test_http_cancel_endpoint_drops_queued_run(tmp_path, monkeypatch):
    async def scenario():
        from httpx import ASGITransport, AsyncClient

        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def executor(task: task_config.TaskConfig, **_):
            if task.id == "writer-a":
                first_started.set()
                await release_first.wait()
            return "success", {"summary": "ran", "status": "success"}, "", ""

        runner = make_runner(
            tmp_path,
            [
                task_config.TaskConfig(id="writer-a", skill="skill", interval=3600, writer=True),
                task_config.TaskConfig(id="manual", skill="skill", interval=3600, writer=True),
            ],
            executor,
        )
        monkeypatch.setattr(appmod, "runner", runner)
        runner.start()
        try:
            assert runner.trigger("writer-a") is True
            await wait_until(first_started.is_set)
            transport = ASGITransport(app=appmod.app)
            async with AsyncClient(transport=transport, base_url="http://localhost") as client:
                assert (await client.post("/api/tasks/manual/run")).json() == {"triggered": True, "status": "queued"}
                await wait_until(lambda: runner.get_state("manual")["queued"] is True)
                response = await client.post("/api/tasks/manual/cancel")
                assert response.status_code == 200
                assert response.json() == {"cancelled": True}
                assert runner.get_state("manual")["queued"] is False
            release_first.set()
            await wait_until(lambda: runner.get_state("writer-a")["run_count"] >= 1)
            assert runner.get_state("manual")["run_count"] == 0
        finally:
            release_first.set()
            await runner.stop()

    asyncio.run(scenario())


def test_activity_records_session_id_from_task_run(tmp_path):
    async def scenario():
        async def executor(task: task_config.TaskConfig, **_):
            return "success", {"summary": "ran", "status": "success"}, "", "abcd-efgh"

        activity = FakeActivity()
        runner = scheduler.TaskRunner(
            task_loader=lambda: [task_config.TaskConfig(id="scheduled", skill="skill", interval=3600)],
            auth_checker=always_authed,
            task_executor=executor,
            activity_log=activity,
            cache_dir=tmp_path / "cache",
            tasks_file=tmp_path / "tasks.yaml",
            startup_delay=0,
            poll_interval=0.02,
            watch_config=False,
        )
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("scheduled")["run_count"] >= 1)
            session_events = [e for e in activity.events if e.get("event") == "session"]
            assert session_events == [{"event": "session", "id": "act-1", "session_id": "abcd-efgh"}]
            start = next(e for e in activity.events if e["event"] == "start")
            assert start["backend"] == "connection"  # no AI connection is configured here
            finish = next(e for e in activity.events if e["event"] == "finish")
            assert finish["status"] == "success"
            assert finish["summary"] == "ran"
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_roosta_engineer_run_never_commits_the_workspace(tmp_path, monkeypatch):
    """Other sessions' pending .roosta/ edits stay theirs: no pre-run checkpoint commit."""
    async def scenario():
        spawned: list[tuple] = []

        async def no_subprocess(*args, **_):
            spawned.append(args)
            raise OSError("no subprocesses in this test")

        async def executor(task: task_config.TaskConfig, **_):
            return "success", {"summary": "ran", "status": "success"}, "", ""

        monkeypatch.setattr(appmod.asyncio, "create_subprocess_exec", no_subprocess)
        task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer", interval=3600, writer=True)
        runner = make_runner(tmp_path, [task], executor)
        status, *_ = await runner._run_task(task)
        assert status == "success" and spawned == []

    asyncio.run(scenario())


# --- activity log durability across runner restarts ---


def test_activity_hydrates_history_and_retires_stranded_running(tmp_path):
    """A restart must not empty the feed or leave a dead run showing as live."""
    log = tmp_path / "activity.jsonl"
    log.write_text(
        "\n".join([
            json.dumps({
                "id": "aaa", "kind": "skill", "label": "assistant", "source": "scheduled",
                "status": "running", "started": "2026-09-18T08:00:00+00:00",
            }),
            json.dumps({
                "id": "aaa", "kind": "skill", "label": "assistant", "source": "scheduled",
                "status": "success", "started": "2026-09-18T08:00:00+00:00", "duration": 12.0,
            }),
            json.dumps({
                "id": "bbb", "kind": "skill", "label": "skill-auditor", "source": "scheduled",
                "status": "running", "started": "2026-09-18T08:30:00+00:00",
            }),
            "{not json",
        ]) + "\n"
    )

    log_obj = ActivityLog()
    log_obj.hydrate(log)
    entries = {entry["id"]: entry for entry in log_obj.recent(50)}

    assert [entry["id"] for entry in log_obj.recent(50)] == ["aaa", "bbb"]
    assert entries["aaa"]["status"] == "success"
    assert entries["bbb"]["status"] == "interrupted"
    assert log_obj.running() == []


def test_activity_log_is_trimmed_to_its_newest_whole_lines_on_startup(tmp_path, monkeypatch):
    """The append-only log must not grow forever; the newest runs survive intact."""
    monkeypatch.setattr(ActivityLog, "KEEP_BYTES", 2000)
    log = tmp_path / "activity.jsonl"
    rows = [
        json.dumps({"id": f"r{i:04d}", "kind": "skill", "label": "assistant",
                    "source": "scheduled", "status": "success",
                    "started": f"2026-10-01T00:00:{i % 60:02d}+00:00"})
        for i in range(200)
    ]
    log.write_text("\n".join(rows) + "\n")
    ActivityLog().hydrate(log)
    assert log.stat().st_size > 2000  # importing app (hydrate) must never rewrite the log

    log_obj = ActivityLog()
    log_obj.compact(log)
    log_obj.hydrate(log)

    kept = log.read_text().splitlines()
    assert log.stat().st_size <= 2000
    assert kept[-1] == rows[-1]
    assert all(json.loads(line) for line in kept)  # no partial first record
    assert log_obj.recent(1)[0]["id"] in {json.loads(line)["id"] for line in kept}


def test_activity_hydrate_survives_a_missing_log(tmp_path):
    log_obj = ActivityLog()
    log_obj.hydrate(tmp_path / "nope.jsonl")
    assert log_obj.recent(10) == []


def _make_store(config_dir, uuid, age_days):
    """Create a fake Cursor CLI session store and backdate its files."""
    store = config_dir / "chats" / "hash0" / uuid
    store.mkdir(parents=True)
    db = store / "store.db"
    db.write_bytes(b"x" * 16)
    when = time.time() - age_days * 86400
    os.utime(db, (when, when))
    os.utime(store, (when, when))
    return store


def test_prune_removes_only_old_unreferenced_cursor_session_stores(tmp_path, monkeypatch):
    """Old scratch is reclaimed; recent or still-referenced stores survive intact."""
    safe = tmp_path / ("a" * 32) / "cursor"
    gitpush = tmp_path / ("b" * 32) / "cursor"
    monkeypatch.setattr(appmod.ai_connections, "CONNECTIONS_DIR", tmp_path)

    stale = _make_store(safe, "stale-0000", age_days=90)
    recent = _make_store(safe, "recent-0000", age_days=1)
    referenced = _make_store(safe, "keepme-0000", age_days=90)
    stale_push = _make_store(gitpush, "stale-push0", age_days=90)

    removed = cursor_sessions.prune_cursor_session_stores(referenced={"keepme-0000"})

    assert removed == 2
    assert not stale.exists()
    assert not stale_push.exists()
    assert recent.exists()       # inside the retention window
    assert referenced.exists()   # a resumable chat is never pulled from under the CLI


def test_only_tasks_that_require_a_connector_check_it_before_running(tmp_path):
    async def scenario():
        checks = []

        async def executor(task, **_):
            return "success", {"summary": "ran", "status": "success"}, "", ""

        runner = make_runner(
            tmp_path,
            [
                task_config.TaskConfig(id="watch", skill="watch", interval=3600, requires=["teams"]),
                task_config.TaskConfig(id="other", skill="assistant", interval=3600),
            ],
            executor,
            on_check=lambda: checks.append(1),
        )
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("watch")["run_count"] == 1
                             and runner.get_state("other")["run_count"] == 1)
            assert checks == [1]
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_task_output_with_a_missing_or_extra_closing_brace_still_parses():
    missing = '<task-output>{"summary":"No incident changes.","status":"success","details":{"notes":"a {b} c"}</task-output>'
    extra = '<task-output>{"summary":"No new activity.","status":"success","details":{"auth":"ok"}}}</task-output>'
    assert scheduler.parse_task_output(missing)["status"] == "success"
    assert scheduler.parse_task_output(missing)["details"] == {"notes": "a {b} c"}
    assert scheduler.parse_task_output(extra)["summary"] == "No new activity."
    assert scheduler.parse_task_output("<task-output>not json</task-output>")["status"] == "unknown"


def test_task_output_quoted_in_prose_does_not_hide_the_real_block():
    text = 'It said "invalid <task-output> result". <task-output>{"summary": "ok", "status": "success"}</task-output>'
    assert scheduler.parse_task_output(text) == {"summary": "ok", "status": "success"}


def test_partial_pass_reports_its_own_summary_not_an_invalid_result(tmp_path, monkeypatch):
    payload = json.dumps({"summary": "Scan only: open-file refresh not done.", "status": "partial"})
    fake_connection_run(monkeypatch, f"<task-output>{payload}</task-output>")
    status, _, error, _ = asyncio.run(scheduler.run_task(
        task_config.TaskConfig(id="x", skill="skill", dir=str(tmp_path)), idle_timeout=1))
    assert (status, error) == ("error", "Scan only: open-file refresh not done.")


def test_daily_run_lost_to_the_network_retries_soon_but_real_errors_wait(tmp_path):
    async def scenario():
        calls: list[str] = []

        async def executor(task: task_config.TaskConfig, **_):
            calls.append(task.id)
            if calls.count(task.id) == 1:
                reason = ("API Error: Can't reach the API server — check your internet"
                          if task.id == "offline" else "Skill crashed")
                return "error", {}, reason, ""
            return "success", {"summary": "ran", "status": "success"}, "", ""

        tasks = [
            task_config.TaskConfig(id="offline", skill="s", interval=86400, run_at="00:00"),
            task_config.TaskConfig(id="broken", skill="s", interval=86400, run_at="00:00"),
        ]
        runner = make_runner(tmp_path, tasks, executor)
        runner._offline_retry = 0.1
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("offline")["retry_at"])
            assert runner.get_state("offline")["status"] == "error"
            await wait_until(lambda: runner.get_state("offline")["status"] == "success")
            assert runner.get_state("offline")["retry_at"] == ""
            await asyncio.sleep(0.2)
            assert calls.count("offline") == 2
            assert calls.count("broken") == 1
            assert runner.get_state("broken")["retry_at"] == ""
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_a_task_added_to_tasks_yaml_starts_even_without_file_events(tmp_path):
    """Setup writes the schedule while the runner is up; a missed file event must not hide it."""
    async def scenario():
        tasks = []
        started = []

        async def executor(task, **_):
            started.append(task.id)
            return "success", {"summary": "ran", "status": "success"}, "", ""

        runner = scheduler.TaskRunner(
            task_loader=lambda: list(tasks), auth_checker=always_authed, task_executor=executor,
            connector_registry=FakeConnectors(), activity_log=FakeActivity(),
            cache_dir=tmp_path / "cache", tasks_file=tmp_path / "tasks.yaml", startup_delay=0,
            poll_interval=0.02, auth_retry_interval=0.02, weekday_interval=0.02,
            watch_config=False, reconcile_interval=0.05,
        )
        runner.start()
        try:
            tasks.append(task_config.TaskConfig(id="gardener", skill="workspace-gardener", interval=3600))
            await wait_until(lambda: started == ["gardener"])
            assert runner.get_state("gardener") is not None
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("task_id,skill,keep_scratch", [
    ("local", "local", False),
    ("local", "different", True),
    ("ai-connections", "ai-connections", True),
    ("AI-Connections", "AI-Connections", True),
    ("SKILL", "SKILL", True),
])
def test_firing_a_worker_removes_only_owned_scratch(tmp_path, monkeypatch, task_id, skill, keep_scratch):
    (tmp_path / "tasks.yaml").write_text(
        f"tasks:\n  - id: {task_id}\n    skill: {skill}\n  - id: other\n    skill: skill\n")
    monkeypatch.setattr(appmod.paths, "STATE_DIR", tmp_path / "state")
    (tmp_path / "state" / task_id).mkdir(parents=True)
    (tmp_path / "state" / f"{task_id}.json").write_text("{}")
    task = task_config.TaskConfig(id=task_id, skill=skill, interval=3600)
    other = task_config.TaskConfig(id="other", skill="skill")
    runner = make_runner(tmp_path, [task, other], lambda _task: None)
    runner._states[task.id] = runner._load_state(task)
    runner._save_state(runner._states[task.id])
    runner._triggers[task.id] = asyncio.Event()

    assert runner.remove(task_id) is True
    assert task_id not in (tmp_path / "tasks.yaml").read_text()
    assert runner.get_state(task_id) is None
    assert not (tmp_path / "cache" / f"{task_id}.json").exists()
    assert (tmp_path / "state" / f"{task_id}.json").exists() is keep_scratch
    assert (tmp_path / "state" / task_id).exists() is keep_scratch
    assert runner.remove(task_id) is False


def test_every_task_state_field_is_loaded_from_config_or_cache():
    """A new TaskState field must come from tasks.yaml or the run cache, or it silently resets."""
    from dataclasses import fields
    names = {f.name for f in fields(task_config.TaskState)}
    assert names == set(scheduler.CONFIG_FIELDS) | set(scheduler.RUN_FIELDS)


def test_load_state_restores_run_fields_and_ends_a_running_run(tmp_path):
    task = task_config.TaskConfig(id="t", skill="s", interval=60, nickname="Tess", days_of_week=["monday"])
    (tmp_path / "t.json").write_text(json.dumps({"status": "running", "run_count": 4, "last_run": "x",
                                                 "nickname": "stale"}))
    state = scheduler.TaskRunner(cache_dir=tmp_path, watch_config=False)._load_state(task)
    assert (state.status, state.run_count, state.last_run, state.nickname) == ("idle", 4, "x", "Tess")
    assert state.days_of_week == ["monday"] and state.days_of_week is not task.days_of_week
    (tmp_path / "t.json").write_text("[1, 2")
    with pytest.raises(ValueError):
        scheduler.TaskRunner(cache_dir=tmp_path, watch_config=False)._load_state(task)


def test_cancel_active_writer_targets_one_run_and_preserves_schedule(tmp_path, monkeypatch):
    from httpx import ASGITransport, AsyncClient

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        completing = asyncio.Event()

        async def execute(task):
            if task.id == "writer":
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    if not completing.is_set():
                        raise
            else:
                await release.wait()
            return "success", {"summary": "finished"}, "", ""

        runner = make_runner(tmp_path, [
            task_config.TaskConfig(id=name, skill=name, interval=3600, writer=name == "writer")
            for name in ("writer", "reader")
        ], execute)
        monkeypatch.setattr(appmod, "runner", runner)
        runner.start()
        try:
            async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://localhost") as client:
                await asyncio.wait_for(started.wait(), 1)
                run_id = runner.get_state("writer")["run_id"]
                url = f"/api/tasks/writer/runs/{run_id}/cancel"
                assert (await client.post(url)).json() == {"cancelled": True}
                state = runner.get_state("writer")
                assert state["status"] == "interrupted" and state["run_count"] == 1
                assert not state["retry_at"] and not state["run_id"]
                assert runner.get_state("reader")["status"] == "running"
                assert any(e.get("status") == "interrupted" and e["id"] == run_id
                           for e in runner._activity().events)

                started.clear()
                assert runner.trigger("writer")
                await asyncio.wait_for(started.wait(), 1)
                assert (await client.post(url)).status_code == 409
                new_id = runner.get_state("writer")["run_id"]
                completing.set()
                assert (await client.post(f"/api/tasks/writer/runs/{new_id}/cancel")).status_code == 409
                assert runner.get_state("writer")["status"] == "success"
                release.set()
                await wait_until(lambda: runner.get_state("reader")["status"] == "success")
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("leader_exits", [False, True])
@pytest.mark.parametrize("detached", [False, True])
def test_cancel_writer_reaps_child_that_ignores_term(tmp_path, monkeypatch, leader_exits, detached):
    import signal
    import sys

    from roosta import ai_backend

    marker = tmp_path / "child"
    child_code = """
import os, pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(30)
"""
    leader_code = """
import subprocess, sys, time
leader_exits = sys.argv[1] == "True"
output = None if leader_exits else subprocess.DEVNULL
subprocess.Popen(sys.argv[3:], start_new_session=sys.argv[2] == "True",
                 stdin=subprocess.DEVNULL, stdout=output, stderr=output)
if not leader_exits:
    time.sleep(30)
"""
    run = ai_backend.ConnectionRun({"id": "test", "provider": "anthropic"}, ai_backend.CLAUDE,
        [sys.executable, "-c", leader_code, str(leader_exits), str(detached), sys.executable, "-c", child_code, str(marker)],
        {}, str(tmp_path))
    monkeypatch.setattr(ai_backend.connections, "get", lambda *args, **kwargs: run.connection)

    async def execute(task):
        async for _ in ai_backend.stream(run, "test"):
            pass

    def child_gone():
        pid = int(marker.read_text())
        try:
            if sys.platform == "linux":
                return Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].startswith(b"Z ")
            os.kill(pid, 0)
        except FileNotFoundError:
            return True
        except ProcessLookupError:
            return True
        return False

    async def scenario():
        import subprocess
        from roosta import worker_processes

        next_started = asyncio.Event()

        async def run_writer(task):
            if task.id == "w":
                return await execute(task)
            next_started.set()
            return "success", {}, "", ""

        runner = make_runner(tmp_path, [
            task_config.TaskConfig(id=name, skill=name, interval=3600, writer=True, connection="test")
            for name in ("w", "next")
        ], run_writer)
        runner.start()
        try:
            await wait_until(lambda: marker.exists() and marker.read_text(), timeout=5)
            if leader_exits:
                await wait_until(lambda: any(p.returncode == 0 for p in ai_backend.LIVE_PROCESSES))
            send_signal = worker_processes._signal
            attempted = threading.Event()
            allow = threading.Event()

            def hold_child(process, sig):
                if process.pid == int(marker.read_text()) and not allow.is_set():
                    attempted.set()
                    return
                send_signal(process, sig)

            monkeypatch.setattr(worker_processes, "_signal", hold_child)
            sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                       start_new_session=True)
            try:
                cancel = asyncio.create_task(runner.cancel_run("w", runner.get_state("w")["run_id"]))
                assert await asyncio.to_thread(attempted.wait, 2)
                assert not cancel.done() and runner._writer_lock.locked()
                assert not next_started.is_set()
                allow.set()
                assert await asyncio.wait_for(cancel, 3) is None
                assert child_gone()
                await asyncio.wait_for(next_started.wait(), 1)
                assert sibling.poll() is None
            finally:
                allow.set()
                sibling.kill()
                sibling.wait(timeout=2)
        finally:
            await runner.stop()
            if marker.exists() and not child_gone():
                os.kill(int(marker.read_text()), signal.SIGKILL)

    asyncio.run(scenario())


def fail_next_interrupted_save(runner, monkeypatch):
    save = runner._save_state

    def fail_once(state):
        if state.status == "interrupted":
            monkeypatch.setattr(runner, "_save_state", save)
            raise OSError("disk full")
        save(state)

    monkeypatch.setattr(runner, "_save_state", fail_once)


@pytest.mark.parametrize("fail_first_save", [False, True])
def test_interrupted_output_keeps_board_precedence(tmp_path, monkeypatch, fail_first_save):
    from roosta.board import board_health, merge_board_feed_items

    complete = asyncio.Event()

    async def execute(task):
        await complete.wait()
        return "success", {}, "", ""

    task = task_config.TaskConfig(id="feed", skill="feed", interval=3600, sensor=True)
    runner = make_runner(tmp_path, [task], execute)
    old = "2024-01-01T00:00:00+00:00"
    output = {"details": {"items": [{"id": "card", "title": "Old"}]}}
    runner._cache_dir.mkdir()
    (runner._cache_dir / "feed.json").write_text(json.dumps({"last_run": old, "last_output": output}))
    newer = {"id": "newer", "last_run": "2024-01-02T00:00:00+00:00",
             "last_output": {"details": {"items": [{"id": "card", "title": "Corrected"}]}}}

    async def scenario(runner):
        runner.start()
        try:
            if fail_first_save:
                fail_next_interrupted_save(runner, monkeypatch)
            for attempt in range(2):
                runner.trigger("feed")
                await wait_until(lambda: runner.get_state("feed")["run_id"])
                cancel = runner.cancel_run("feed", runner.get_state("feed")["run_id"])
                if fail_first_save and attempt == 0:
                    with pytest.raises(OSError, match="could not be saved"):
                        await cancel
                else:
                    assert await cancel is None
                await runner.stop()
                runner = make_runner(tmp_path, [task], execute)
                runner.start()
                saved = runner.get_state("feed")
                assert saved["last_run"] > newer["last_run"]
                assert merge_board_feed_items([], [saved, newer])[0]["title"] == "Corrected"
                reason = "Could not save interrupted worker state: disk full" if fail_first_save else "stale"
                assert board_health([saved])["degraded"][0]["reason"] == reason
            complete.set()
            runner.trigger("feed")
            await wait_until(lambda: runner.get_state("feed")["status"] == "success")
            assert board_health([runner.get_state("feed")])["ok"]
        finally:
            await runner.stop()

    asyncio.run(scenario(runner))


@pytest.mark.parametrize("commit,identity", [("abc1234", "abc1234"), ("", "202401010000")])
@pytest.mark.parametrize("fail_first_save", [False, True])
def test_engineer_delivery_survives_cancel_and_reload(tmp_path, monkeypatch, commit, identity, fail_first_save):
    from roosta.board import roosta_engineer_item

    task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer", interval=3600)

    async def execute(_task):
        await asyncio.Future()

    runner = make_runner(tmp_path, [task], execute)
    delivered = "2024-01-01T00:00:00+00:00"
    summary = "Shipped attention history"
    runner._cache_dir.mkdir()
    (runner._cache_dir / f"{task.id}.json").write_text(json.dumps({
        "status": "success", "last_run": delivered, "output_at": delivered,
        "last_output": {"status": "success", "summary": summary,
                        "details": {"built": [{"what": "attention history", "commit": commit}]}},
    }))

    async def scenario():
        runner.start()
        try:
            card = roosta_engineer_item(runner.get_states())
            assert card["id"] == f"dashboard-improvement-{identity}"
            assert card["situation"] == summary
            if fail_first_save:
                fail_next_interrupted_save(runner, monkeypatch)
            for attempt in range(2):
                runner.trigger(task.id)
                await wait_until(lambda: runner.get_state(task.id)["run_id"])
                cancel = runner.cancel_run(task.id, runner.get_state(task.id)["run_id"])
                if fail_first_save and attempt == 0:
                    with pytest.raises(OSError, match="could not be saved"):
                        await cancel
                    failure = roosta_engineer_item(runner.get_states())
                    assert failure["title"] == "Dashboard engineer needs attention"
                    state = runner.get_state(task.id)
                    stamp = "".join(c for c in state["last_run"] if c.isdigit())
                    assert failure["id"].startswith(f"roosta-engineer-failed-{stamp}-")
                    assert failure["situation"] == "Could not save interrupted worker state: disk full"
                    assert state["last_completed_error"] == failure["situation"]
                    assert state["output_at"] == delivered
                    card = failure
                    continue
                assert await cancel is None
                state = runner.get_state(task.id)
                assert state["status"] == "interrupted"
                assert state["last_output"]["summary"] == "Run interrupted. Completed actions still apply."
                assert state["output_at"] == delivered < state["last_run"]
                assert roosta_engineer_item([state]) == card
        finally:
            await runner.stop()

        reloaded = make_runner(tmp_path, [task], execute)
        reloaded.start()
        try:
            assert roosta_engineer_item(reloaded.get_states()) == card
        finally:
            await reloaded.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("fallback_writable", [True, False])
def test_cancel_reports_interrupted_cache_write_failure(tmp_path, monkeypatch, fallback_writable):
    from httpx import ASGITransport, AsyncClient

    async def execute(task):
        await asyncio.Future()

    runner = make_runner(tmp_path, [task_config.TaskConfig(id="w", skill="w", interval=3600)], execute)
    save = runner._save_state

    def fail_interrupted(state):
        if state.status == "interrupted" or (state.status == "error" and not fallback_writable):
            raise OSError("disk full")
        save(state)

    monkeypatch.setattr(runner, "_save_state", fail_interrupted)
    monkeypatch.setattr(appmod, "runner", runner)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("w")["run_id"])
            run_id = runner.get_state("w")["run_id"]
            async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://localhost") as client:
                response = await client.post(f"/api/tasks/w/runs/{run_id}/cancel")
            assert response.status_code == 500
            assert "save" in response.json()["error"]
            assert runner.get_state("w")["status"] == "error"
            cached = json.loads((runner._cache_dir / "w.json").read_text())
            if fallback_writable:
                assert cached["status"] == cached["last_output"]["status"] == "error"
            else:
                assert cached["status"] == "running"  # last successful atomic write
            assert [e["status"] for e in runner._activity().events if e["event"] == "finish"] == ["error"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_worker_cleanup_preserves_reused_pid_and_holds_for_unidentified_orphan(monkeypatch):
    from roosta import worker_processes as processes

    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="darwin"))
    before = processes.Process(10, 100, 1, 10, 1)
    recycled = processes.Process(20, 201, before.birth, 20, 3)
    orphan = processes.Process(30, 300, 299, 30, 4)
    table = [before, recycled, orphan]
    monkeypatch.setattr(processes, "_darwin_process", lambda pid: next((p for p in table if p.pid == pid), None))
    monkeypatch.setattr(processes, "_darwin_environment", lambda _: b"")
    monkeypatch.setattr(processes, "_snapshot", lambda owned: table)
    monkeypatch.setattr(processes, "_signal", lambda p, sig: pytest.fail(f"Signalled unrelated process {p}"))
    owner = processes.WorkerProcesses()
    owner.before = {(before.pid, before.birth)}
    owner.owned.add((recycled.pid, 200))
    assert owner._sweep()
    table.remove(orphan)
    table.remove(before)  # Only the saved fork-time identity identifies the recycled PID as unrelated.
    assert not owner._sweep()


def test_cancel_reports_terminal_activity_append_failure(tmp_path, monkeypatch, isolated_activity_log):
    async def execute(task):
        await asyncio.Future()

    runner = make_runner(tmp_path, [task_config.TaskConfig(id="w", skill="w", interval=3600)], execute)
    runner._activity_log = ActivityLog()
    monkeypatch.setattr(appmod, "runner", runner)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("w")["run_id"])
            run_id = runner.get_state("w")["run_id"]
            # The start record succeeded. Only the terminal append fails.
            monkeypatch.setattr("roosta.activity_log.ACTIVITY_FILE", tmp_path)
            response = await appmod.api_cancel_worker_run("w", run_id)
            assert response.status_code == 500
            assert "activity" in json.loads(response.body)["error"]
            assert json.loads((runner._cache_dir / "w.json").read_text())["status"] == "interrupted"
            assert runner._activity().get(run_id)["status"] == "interrupted"
            assert json.loads(isolated_activity_log.read_text())["status"] == "running"
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_interrupted_worker_transcript_uses_allocated_provider_session(tmp_path, monkeypatch):
    session = "01234567-abcd-4321-8765-123456789abc"
    entered = asyncio.Event()
    fake_connection_run(monkeypatch, "")

    async def stream(run, *args, **kwargs):
        run.session_id = session  # Cursor allocates its ID inside stream.
        entered.set()
        await asyncio.Future()
        yield ""

    task = task_config.TaskConfig(id="w", skill="w", interval=3600, connection="test", dir=str(tmp_path))
    runner = make_runner(tmp_path, [task], None)
    runner._activity_log = ActivityLog()
    monkeypatch.setattr(scheduler.ai_backend, "stream", stream)
    monkeypatch.setattr(scheduler.ai_backend, "transcript", lambda *args: [{"text": args[2]}])

    async def scenario():
        runner.start()
        try:
            await asyncio.wait_for(entered.wait(), 2)
            run_id = runner.get_state("w")["run_id"]
            assert await runner.cancel_run("w", run_id) is None
            restored = ActivityLog()
            restored.hydrate()
            monkeypatch.setattr(appmod, "activity", restored)
            assert restored.get(run_id)["status"] == "interrupted"
            response = await appmod.api_activity_transcript(run_id)
            assert response.status_code == 200
            assert json.loads(response.body)["turns"] == [{"text": session}]
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("runner_parent, ambiguous", [(1, False), (20, True), (99, True)])
def test_linux_worker_cleanup_with_live_shell(tmp_path, monkeypatch, runner_parent, ambiguous):
    from roosta import worker_processes as processes

    runner = processes.Process(os.getpid(), 250, runner_parent, 10, 0)
    shell = processes.Process(20, 200, 1, 20, 0)
    job = processes.Process(30, 300, shell.pid, 30, 0)
    table = [runner, shell]
    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(processes, "_snapshot", lambda *_: table)
    monkeypatch.setattr(processes, "_linux_process", lambda pid: next((p for p in table if p.pid == pid), None))
    monkeypatch.setattr(processes, "_signal", lambda *args: pytest.fail("Signalled unrelated job"))
    monkeypatch.setattr(processes, "Path", lambda path: tmp_path / Path(path).name)
    (tmp_path / "status").write_bytes(b"NSpid:\t20\n")
    owner = processes.WorkerProcesses()
    owner.before_spawn()
    table[:] = [shell, job]
    # An ancestor could be a subreaper. An incomplete ancestry snapshot cannot exclude it.
    assert owner._sweep() is ambiguous
    wrapper = processes.Process(25, 275, shell.pid, shell.session, 0)
    table[:] = [shell, wrapper, job._replace(parent=wrapper.pid)]
    assert owner._sweep() is ambiguous
    with monkeypatch.context() as changed:
        changed.setattr(processes, "_linux_process", lambda pid: None)
        assert owner._sweep()
    for uncertain_parent in (1, 99, wrapper.pid):
        table[1] = wrapper._replace(parent=uncertain_parent)
        assert owner._sweep()
    table[1] = wrapper._replace(birth=job.birth + 1)
    assert owner._sweep()
    # Once reparented to init, this unmarked process really is ambiguous.
    table[-1] = job._replace(parent=1)
    assert owner._sweep()


@pytest.mark.parametrize("preexisting, session", [(True, 20), (False, 15), (False, 20)])
def test_linux_worker_cleanup_marks_orphan_adopted_by_namespace_init(tmp_path, monkeypatch, preexisting, session):
    from roosta import worker_processes as processes

    runner = processes.Process(os.getpid(), 250, 1, 10, 0)
    shell = processes.Process(15, 150, 1, 15, 0)
    init = processes.Process(20, 200, shell.pid, session, 0)
    orphan = processes.Process(30, 300, init.pid, 30, 0)
    table = [runner, shell, init] if preexisting else [runner, shell]
    signals = []
    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(processes, "_snapshot", lambda *_: table)
    monkeypatch.setattr(processes, "_signal", lambda p, sig: signals.append((p, sig)))
    monkeypatch.setattr(processes, "Path", lambda path: tmp_path / Path(path).relative_to("/proc"))
    monkeypatch.setattr(processes, "_linux_process", lambda pid: next((p for p in table if p.pid == pid), None))
    (tmp_path / "15").mkdir()
    (tmp_path / "15/status").write_bytes(b"NSpid:\t15\n")
    (tmp_path / "20").mkdir()
    (tmp_path / "20/status").write_bytes(b"NSpid:\t20\t1\n")
    (tmp_path / "30").mkdir()
    owner = processes.WorkerProcesses()
    owner.before_spawn()
    if not preexisting:
        table.append(init)
    table.append(orphan)
    assert owner._sweep()
    assert not signals
    (tmp_path / "30/environ").write_bytes(f"ROOSTA_WORKER_RUN={owner.marker}\0".encode())
    assert owner._sweep()
    assert signals == [(orphan, processes.signal.SIGKILL)]


def test_linux_snapshot_skips_denied_outsider_but_checks_owned_pid(monkeypatch):
    from roosta import worker_processes as processes

    child = processes.Process(20, 200, os.getpid(), 20, 0)
    denied = {30}

    def inspect(pid):
        if pid in denied:
            raise PermissionError(pid)
        return child if pid == child.pid else None

    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(processes.os, "listdir", lambda _: ["20", "30"])
    monkeypatch.setattr(processes, "_linux_process", inspect)
    owner = processes.WorkerProcesses()
    owner.before_spawn()
    assert owner.before == {(20, 200)}
    denied.add(20)
    proc = types.SimpleNamespace(pid=20, returncode=None)
    owner.spawned(proc)
    assert owner.unidentified == [proc]
    with pytest.raises(PermissionError):
        processes._snapshot({(20, 200)})


@pytest.mark.skipif(os.uname().sysname != "Darwin", reason="Darwin process inspection")
@pytest.mark.parametrize("exit_after_setsid", [False, True])
def test_before_spawn_retries_pid_changing_session(monkeypatch, exit_after_setsid):
    import subprocess
    import sys
    from roosta import worker_processes as processes

    code = "import os; input(); os.setsid(); print('ready', flush=True); input()"
    with subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as child:
        try:
            getsid = os.getsid
            reads = []

            def getsid_during_fork(pid):
                session = getsid(pid)
                if pid == child.pid:
                    reads.append(session)
                    if len(reads) == 1:
                        child.stdin.write("\n")
                        child.stdin.flush()
                        assert child.stdout.readline().strip() == "ready"
                    elif len(reads) == 2 and exit_after_setsid:
                        child.stdin.write("\n")
                        child.stdin.flush()
                        child.wait(timeout=2)
                return session

            monkeypatch.setattr(processes.os, "getsid", getsid_during_fork)
            owner = processes.WorkerProcesses()
            owner.before_spawn()
            assert reads[:2] == [os.getsid(os.getpid()), child.pid]
            if exit_after_setsid:
                assert child.pid not in {pid for pid, _ in owner.before}
            else:
                assert len(reads) >= 4
                assert (child.pid, processes._darwin_process(child.pid).birth) in owner.before
        finally:
            child.kill()


def test_sensor_error_survives_cancelled_retry_and_reload(tmp_path):
    from roosta.board import board_health, CLAUDE_SIGNIN_MESSAGE

    task = task_config.TaskConfig(id="feed", skill="feed", interval=3600, sensor=True)
    outcomes = iter(["success", "error", "wait", "success"])

    async def execute(_task):
        status = next(outcomes)
        if status == "wait":
            await asyncio.Future()
        return status, {}, CLAUDE_SIGNIN_MESSAGE if status == "error" else "", ""

    async def scenario():
        runner = make_runner(tmp_path, [task], execute)
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("feed")["status"] == "success")
            verified = runner.get_state("feed")["verified_at"]
            runner.trigger("feed")
            await wait_until(lambda: runner.get_state("feed")["status"] == "error")
            runner.trigger("feed")
            await wait_until(lambda: runner.get_state("feed")["run_id"])
            assert await runner.cancel_run("feed", runner.get_state("feed")["run_id"]) is None
        finally:
            await runner.stop()

        runner = make_runner(tmp_path, [task], execute)
        runner.start()
        try:
            state = runner.get_state("feed")
            assert state["status"] == "interrupted" and state["verified_at"] == verified
            health = board_health([state])
            assert not health["ok"] and health["claude_signin_expired"]
            assert health["degraded"][0]["reason"] == CLAUDE_SIGNIN_MESSAGE
            runner.trigger("feed")
            await wait_until(lambda: runner.get_state("feed")["status"] == "success")
            assert board_health([runner.get_state("feed")])["ok"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("task_id", ["maintenance", "roosta-engineer"])
def test_failed_card_survives_cancelled_retry(tmp_path, task_id):
    from roosta.board import board_health, roosta_engineer_item

    failed_at = "2024-01-01T00:00:00+00:00"
    task = task_config.TaskConfig(id=task_id, skill=task_id, interval=3600)

    async def execute(_task):
        await asyncio.Future()

    def failure(states):
        if task_id == "roosta-engineer":
            return roosta_engineer_item(states)
        return board_health(states)["automation_failures"]

    async def scenario():
        runner = make_runner(tmp_path, [task], execute)
        runner._cache_dir.mkdir()
        (runner._cache_dir / f"{task_id}.json").write_text(json.dumps({
            "status": "error", "last_run": failed_at, "output_at": failed_at,
            "last_error": "build failed", "last_completed_error": "build failed",
        }))
        runner.start()
        try:
            card = failure(runner.get_states())
            if task_id == "roosta-engineer":
                assert card["id"] == "roosta-engineer-failed-202401010000"
                assert card["situation"] == "build failed"
            else:
                assert card[0]["reason"] == "build failed"
            await wait_until(lambda: runner.get_state(task_id)["run_id"])
            assert await runner.cancel_run(task_id, runner.get_state(task_id)["run_id"]) is None
            assert failure(runner.get_states()) == card
        finally:
            await runner.stop()
        assert failure([vars(runner._load_state(task))]) == card

    asyncio.run(scenario())


@pytest.mark.parametrize("dismissal", ["close", "snooze"])
def test_repeated_supervisor_error_keeps_engineer_card_dismissed(tmp_path, monkeypatch, dismissal):
    from unittest.mock import AsyncMock, Mock
    from roosta import board

    task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer")
    cached_state(tmp_path / "cache", task.id)
    closed = board.BoardState(tmp_path / "board")
    monkeypatch.setattr(board, "setup_item", lambda _: None)
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 2, 12, 0, 59, tzinfo=timezone.utc)
    monkeypatch.setattr(scheduler, "datetime", clock)
    execute = AsyncMock()
    schedule = tmp_path / "tasks.yaml"
    monkeypatch.setattr(task_config.paths, "TASKS_FILE", schedule)
    load = Mock(wraps=task_config.load_tasks)
    schedule.write_text("tasks: [{id: roosta-engineer, skill: roosta-engineer}]")
    runner = make_runner(tmp_path, [task], execute, task_loader=load)

    async def scenario():
        runner.start()
        try:
            schedule.write_text("tasks: [")
            await wait_until(lambda: runner.get_state(task.id)["status"] == "error")
            active, _ = board.board_lanes([], runner.get_states(), closed)
            card, = active
            if dismissal == "close":
                closed.mark_handled(card["id"], "Closed", card)
            else:
                closed.snooze(card["id"], "2099-01-01T00:00:00+00:00")
            polls = load.call_count
            clock.now.return_value += timedelta(seconds=1)
            await wait_until(lambda: load.call_count > polls)

            execute.assert_not_awaited()
            state = vars(runner._load_state(task))
            assert state["run_count"] == 1
            active, later = board.board_lanes([], [state], closed)
            assert active == []
            assert [item["id"] for item in later] == ([card["id"]] if dismissal == "snooze" else [])
            assert board.roosta_engineer_item([state]) == card
            assert state["last_failure_at"] == "2026-12-02T12:00:59+00:00"
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_legacy_supervisor_failure_stays_closed_until_diagnostic_changes(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from roosta import board

    task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer", run_at="25:00")
    execute = AsyncMock()
    runner = make_runner(tmp_path, [task], execute)
    runner._cache_dir.mkdir()
    (runner._cache_dir / f"{task.id}.json").write_text(json.dumps({
        "status": "error", "last_run": "2024-01-01T12:34:56+00:00", "run_count": 1,
        "last_error": "Scheduler loop crashed and restarted: ValueError('hour must be in 0..23')",
        "last_completed_error": "",
    }))
    closed = board.BoardState(tmp_path / "board")
    monkeypatch.setattr(board, "setup_item", lambda _: None)

    async def scenario():
        runner.start()
        try:
            (card,), _ = board.board_lanes([], runner.get_states(), closed)
            assert card["id"] == "roosta-engineer-failed-202401011234"
            closed.mark_handled(card["id"], "Closed", card)
            await wait_until(lambda: "ValueError:" in runner.get_state(task.id)["last_completed_error"])
            state = vars(runner._load_state(task))
            assert not state["last_failure_at"]
            assert board.board_lanes([], [state], closed) == ([], [])

            task.run_at = "12:60"
            await wait_until(lambda: "minute" in runner.get_state(task.id)["last_error"])
            state = vars(runner._load_state(task))
            assert state["last_failure_at"] > state["last_run"]
            (changed,), _ = board.board_lanes([], [state], closed)
            assert changed["id"] != card["id"]
            execute.assert_not_awaited()
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_merge_base_yaml_failure_keeps_dismissal(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from roosta import board

    task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer")
    schedule = tmp_path / "tasks.yaml"
    monkeypatch.setattr(task_config.paths, "TASKS_FILE", schedule)
    schedule.write_text("tasks: [")
    with pytest.raises(scheduler.yaml.YAMLError) as old:
        task_config.load_tasks()
    # Holding the exception also keeps its Mark objects distinct from the next parse.
    diagnostic = f"Scheduler loop crashed and restarted: {old.value!r}"
    schedule.write_text("tasks: [{id: roosta-engineer, skill: roosta-engineer}]")
    load = Mock(wraps=task_config.load_tasks)
    execute = AsyncMock()
    runner = make_runner(tmp_path, [task], execute, task_loader=load)
    runner._cache_dir.mkdir()
    (runner._cache_dir / f"{task.id}.json").write_text(json.dumps({
        "status": "error", "last_run": "2024-01-01T12:34:56+00:00",
        "last_error": diagnostic, "last_completed_error": "",
    }))
    closed = board.BoardState(tmp_path / "board")
    monkeypatch.setattr(board, "setup_item", lambda _: None)

    async def scenario():
        runner.start()
        try:
            (card,), _ = board.board_lanes([], runner.get_states(), closed)
            closed.mark_handled(card["id"], "Closed", card)
            schedule.write_text("tasks: [")
            await wait_until(lambda: load.call_count >= 3)
            assert board.board_lanes([], [vars(runner._load_state(task))], closed) == ([], [])

            schedule.write_text("tasks: [\n")
            await wait_until(lambda: "line 2" in runner.get_state(task.id)["last_error"])
            (changed,), _ = board.board_lanes([], runner.get_states(), closed)
            assert changed["id"] != card["id"]
            execute.assert_not_awaited()
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_cancelled_legacy_retry_preserves_older_delivery_and_snooze(tmp_path, monkeypatch):
    from roosta import board

    task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer", interval=3600)
    failed_at = "2024-01-02T12:34:56+00:00"
    output_at = "2024-01-01T00:00:00+00:00"
    diagnostic = "Scheduler loop crashed and restarted: ValueError: hour must be in 0..23"

    async def execute(_task):
        await asyncio.Future()

    runner = make_runner(tmp_path, [task], execute)
    runner._cache_dir.mkdir()
    (runner._cache_dir / f"{task.id}.json").write_text(json.dumps({
        "status": "error", "last_run": failed_at, "output_at": output_at,
        "last_error": diagnostic,
        "last_completed_error": diagnostic,
    }))
    parked = board.BoardState(tmp_path / "board")
    monkeypatch.setattr(board, "setup_item", lambda _: None)

    async def scenario():
        runner.start()
        try:
            (card,), _ = board.board_lanes([], runner.get_states(), parked)
            parked.snooze(card["id"], "2099-01-01T00:00:00+00:00")
            runner.trigger(task.id)
            await wait_until(lambda: runner.get_state(task.id)["run_id"])
            assert await runner.cancel_run(task.id, runner.get_state(task.id)["run_id"]) is None
            state = vars(runner._load_state(task))
            assert state["output_at"] == output_at
            assert state["last_run"] > failed_at
            active, later = board.board_lanes([], [state], parked)
            assert active == []
            assert [(item["id"], item["situation"]) for item in later] == [(card["id"], card["situation"])]
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_engineer_run_failure_after_dismissed_supervisor_error(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from roosta import board

    task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer", run_at="25:00")
    cached_state(tmp_path / "cache", task.id)
    closed = board.BoardState(tmp_path / "board")
    monkeypatch.setattr(board, "setup_item", lambda _: None)
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 2, 12, 0, 1, 100, tzinfo=timezone.utc)
    monkeypatch.setattr(scheduler, "datetime", clock)
    execute = AsyncMock(return_value=("error", {}, "build failed", ""))
    runner = make_runner(tmp_path, [task], execute)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: runner.get_state(task.id)["status"] == "error")
            (first,), _ = board.board_lanes([], runner.get_states(), closed)
            closed.mark_handled(first["id"], "Closed", first)
            task.run_at = ""
            runner.trigger(task.id)
            await wait_until(lambda: runner.get_state(task.id)["last_error"] == "build failed")
            state = vars(runner._load_state(task))
            (second,), _ = board.board_lanes([], [state], closed)
            assert second["situation"] == "build failed"
            assert second["id"] != first["id"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_engineer_start_cache_failure_survives_cancelled_retry_and_reload(tmp_path, monkeypatch):
    from roosta.board import roosta_engineer_item

    task = task_config.TaskConfig(id="roosta-engineer", skill="roosta-engineer", interval=3600)
    old = "2024-01-01T00:00:00+00:00"

    async def execute(_task):
        await asyncio.Future()

    async def scenario():
        runner = make_runner(tmp_path, [task], execute)
        runner._cache_dir.mkdir()
        (runner._cache_dir / f"{task.id}.json").write_text(json.dumps({
            "status": "interrupted", "last_run": "2024-01-02T00:00:00+00:00",
            "last_failure_at": old, "output_at": old,
            "last_error": "", "last_completed_error": "old failure",
        }))
        save = runner._save_state
        failed = asyncio.Event()

        def fail_start(state):
            if state.status == "running":
                failed.set()
                raise OSError("disk full")
            save(state)

        monkeypatch.setattr(runner, "_save_state", fail_start)
        runner.start()
        try:
            await asyncio.wait_for(failed.wait(), 1)
        finally:
            await runner.stop()
        runner = make_runner(tmp_path, [task], execute)
        runner.start()
        try:
            saved = runner.get_state(task.id)
            card = roosta_engineer_item([saved])
            assert "disk full" in card["situation"]
            runner.trigger(task.id)
            await wait_until(lambda: runner.get_state(task.id)["run_id"])
            assert await runner.cancel_run(task.id, runner.get_state(task.id)["run_id"]) is None
        finally:
            await runner.stop()

        state = vars(runner._load_state(task))
        assert state["status"] == "interrupted"
        assert roosta_engineer_item([state]) == card
        assert state["last_completed_error"] == card["situation"]
        assert state["last_failure_at"] == saved["last_failure_at"] > old
        stamp = "".join(c for c in saved["last_failure_at"] if c.isdigit())
        assert card["id"].startswith(f"roosta-engineer-failed-{stamp}-")
        assert state["output_at"] == old

    asyncio.run(scenario())


def test_worker_cleanup_excludes_exited_overlapping_chat_root(monkeypatch):
    from roosta import worker_processes as processes

    runner = processes.Process(os.getpid(), 100, 1, 10, 1)
    leader = processes.Process(20, 200, runner.birth, 20, 1)
    helper = processes.Process(30, 300, leader.birth, 30, 1)
    unknown = processes.Process(40, 400, 201, 40, 1)
    table = {runner.pid: runner}
    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(processes, "_snapshot", lambda *_: list(table.values()))
    monkeypatch.setattr(processes, "_darwin_process", table.get)
    monkeypatch.setattr(processes, "_signal", lambda p, sig: pytest.fail(f"Signalled unrelated {p}"))

    writer, chat = processes.WorkerProcesses(), processes.WorkerProcesses()
    writer.activate()
    try:
        writer.before_spawn()
        chat.activate()
        try:
            table[leader.pid] = leader
            chat.spawned(types.SimpleNamespace(pid=leader.pid, returncode=None))
            table[helper.pid] = helper
            del table[leader.pid]
        finally:
            chat.close()
        table[unknown.pid] = unknown
        assert writer._sweep()
        del table[unknown.pid]
        assert not writer._sweep()
    finally:
        writer.close()

    later = processes.WorkerProcesses()
    later.activate()
    try:
        assert not later.other_roots
    finally:
        later.close()


def test_cancel_acknowledged_after_activity_window_fills(tmp_path, monkeypatch, isolated_activity_log):
    async def execute(task):
        await asyncio.Future()

    runner = make_runner(tmp_path, [task_config.TaskConfig(id="w", skill="w", interval=3600)], execute)
    feed = runner._activity_log = ActivityLog()
    monkeypatch.setattr(appmod, "runner", runner)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("w")["run_id"])
            run_id = runner.get_state("w")["run_id"]
            for _ in range(feed.MAX + 1):
                assert feed.finish(feed.start("chat", "reply", "you"))
            assert [entry["id"] for entry in feed.running()] == [run_id]
            assert len(feed.recent(1000)) == feed.MAX + 1
            assert await appmod.api_cancel_worker_run("w", run_id) == {"cancelled": True}
            terminal = json.loads(isolated_activity_log.read_text().splitlines()[-1])
            assert (terminal["id"], terminal["status"]) == (run_id, "interrupted")
            assert len(feed.recent(1000)) == feed.MAX and feed.get(run_id) is None
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_owned_inspection_failure_holds_writer_until_retry(tmp_path, monkeypatch):
    import sys
    from roosta import ai_backend, worker_processes

    denied, retry = threading.Event(), threading.Event()
    snapshot = worker_processes._snapshot

    def inspect(owned=()):
        if owned and not retry.is_set():
            denied.set()
            raise PermissionError("inspection unavailable")
        return snapshot(owned)

    monkeypatch.setattr(worker_processes, "_snapshot", inspect)
    run = ai_backend.ConnectionRun({"id": "test", "provider": "anthropic"}, ai_backend.CLAUDE,
        [sys.executable, "-c", "import time; time.sleep(20)"], {}, str(tmp_path))
    monkeypatch.setattr(ai_backend.connections, "get", lambda *args, **kwargs: run.connection)

    async def execute(task):
        with pytest.raises(ValueError, match="stopped responding"):
            async for _ in ai_backend.stream(run, "test", idle=.1):
                pass
        return "error", {}, "idle timeout", ""

    async def scenario():
        runner = make_runner(tmp_path, [task_config.TaskConfig(id="w", skill="w", interval=3600,
                                                               writer=True, connection="test")], execute)
        runner.start()
        proc = None
        try:
            await wait_until(lambda: ai_backend.LIVE_PROCESSES)
            proc, = ai_backend.LIVE_PROCESSES
            await wait_until(denied.is_set)
            assert proc in ai_backend.LIVE_PROCESSES
            assert proc.returncode is None and runner._writer_lock.locked()
            retry.set()
            await wait_until(lambda: runner.get_state("w")["status"] == "error", timeout=5)
            assert proc.returncode is not None and proc not in ai_backend.LIVE_PROCESSES
            assert not runner._writer_lock.locked()
        finally:
            retry.set()
            await runner.stop()
            if proc and proc.returncode is None:
                proc.kill()
                await proc.wait()

    asyncio.run(scenario())


def test_shutdown_joins_manual_writer_cleanup(tmp_path, monkeypatch, isolated_activity_log):
    from roosta import worker_processes

    async def scenario():
        started, checking, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def execute(task):
            started.set()
            await asyncio.Future()

        async def check(owner):
            checking.set()
            await release.wait()

        monkeypatch.setattr(worker_processes.WorkerProcesses, "stop", check)
        tasks = [task_config.TaskConfig(id="w", skill="w", interval=3600, writer=True)]
        runner = make_runner(tmp_path, tasks, execute)
        runner._activity_log = ActivityLog()
        runner.start()
        await asyncio.wait_for(started.wait(), 1)
        owner, = worker_processes._active_roots
        run_id = runner.get_state("w")["run_id"]
        cancel = asyncio.create_task(runner.cancel_run("w", run_id))
        await asyncio.wait_for(checking.wait(), 1)
        shutdown = asyncio.create_task(runner.stop())
        try:
            done, _ = await asyncio.wait({shutdown}, timeout=.05)
            assert not done and runner._writer_lock.locked()
            assert owner in worker_processes._active_roots
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(cancel, shutdown), 1)
        assert not runner._writer_lock.locked() and owner not in worker_processes._active_roots
        assert not runner._active_runs
        assert cancel.result() is None
        cache = json.loads((tmp_path / "cache/w.json").read_text())
        assert cache["status"] == "interrupted" and cache["last_run"] and cache["run_count"] == 1
        events = [json.loads(line) for line in isolated_activity_log.read_text().splitlines()]
        assert [(e["id"], e["status"]) for e in events] == [(run_id, "running"), (run_id, "interrupted")]

        restored = ActivityLog()
        restored.hydrate()
        assert restored.get(run_id)["status"] == "interrupted"
        restarted = make_runner(tmp_path, tasks, execute)
        waiting = asyncio.Event()

        async def wait_for_schedule(task_id, timeout):
            waiting.set()
            await asyncio.Future()

        monkeypatch.setattr(restarted, "_wait_or_trigger", wait_for_schedule)
        started.clear()
        restarted.start()
        try:
            await asyncio.wait_for(waiting.wait(), 1)
            assert not started.is_set()
            state = restarted.get_state("w")
            assert state["status"] == "interrupted" and state["last_run"] and state["run_count"] == 1
        finally:
            await restarted.stop()

    asyncio.run(scenario())


def test_cancel_run_during_shutdown_cleanup(tmp_path, monkeypatch):
    from roosta import worker_processes

    async def scenario():
        started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def execute(task):
            started.set()
            await asyncio.Future()

        async def stop(owner):
            cleaning.set()
            await release.wait()

        monkeypatch.setattr(worker_processes.WorkerProcesses, "stop", stop)
        runner = make_runner(tmp_path, [task_config.TaskConfig(id="w", skill="w", writer=True)], execute)
        runner.start()
        await asyncio.wait_for(started.wait(), 1)
        run_id = runner.get_state("w")["run_id"]
        shutdown = asyncio.create_task(runner.stop())
        try:
            await asyncio.wait_for(cleaning.wait(), 1)
            assert await asyncio.wait_for(runner.cancel_run("w", run_id), 1) == "This run has already ended."
            assert not shutdown.done() and runner._writer_lock.locked()
        finally:
            release.set()
            await asyncio.wait_for(shutdown, 1)
        assert not runner._active_runs and not runner._writer_lock.locked()

    asyncio.run(scenario())


@pytest.mark.parametrize("peer_first", [False, True])
def test_linux_orphan_with_exited_peer_marker(tmp_path, monkeypatch, peer_first):
    from roosta import worker_processes as processes

    orphan = processes.Process(30, 300, 1, 30, 0)
    monkeypatch.setattr(processes, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(processes, "_snapshot", lambda *_: [orphan])
    monkeypatch.setattr(processes, "_signal", lambda *args: pytest.fail("Signalled unrelated helper"))
    monkeypatch.setattr(processes, "Path", lambda path: tmp_path / Path(path).name)
    writer, peer = processes.WorkerProcesses(), processes.WorkerProcesses()
    first, second = (peer, writer) if peer_first else (writer, peer)
    first.activate()
    second.activate()
    try:
        # Keep the marker through peer deregistration as well as root exit.
        if not peer_first:
            peer.close()
        writer.before = set()
        env = tmp_path / "environ"
        env.write_bytes(f"ROOSTA_WORKER_RUN={peer.marker}\0".encode())
        assert not writer._sweep()
        env.write_bytes(f"ROOSTA_WORKER_RUN={peer.marker}suffix\0".encode())
        assert writer._sweep()
    finally:
        if peer_first:
            second.close()
        first.close()


@pytest.fixture
def command_account(tmp_path, monkeypatch):
    account = {"id": "a" * 32, "provider": "anthropic"}
    settings = tmp_path / "command-accounts.json"
    settings.write_text(json.dumps({"default": account["id"], "connections": [account]}))
    monkeypatch.setattr(scheduler.ai_connections, "CONNECTIONS_FILE", settings)
    return account["id"]


@pytest.mark.parametrize("outcome", [0, 7, None, "lost", "unavailable"])
def test_worker_command_review_retries_only_original_block(tmp_path, monkeypatch, outcome):
    async def scenario():
        argv = ["npm", "install", "yaml"]
        output = {"status": "blocked", "summary": "Read the YAML feed", "details": {"command": argv}}
        fake_connection_run(monkeypatch, f"<task-output>{json.dumps(output)}</task-output>")
        worker = task_config.TaskConfig(id="reader", skill="read-feed", dir=str(tmp_path))
        other = task_config.TaskConfig(id="other", skill="archive", dir=str(tmp_path))
        monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
        cached_state(tmp_path / "cache", other.id)
        attempts = []
        async def execute(task):
            attempts.append(task.id)
            if len(attempts) == 1:
                return await scheduler.run_task(task)
            return "success", {"summary": "done"}, "", ""

        runner = make_runner(tmp_path, [worker, other], execute)
        async def review(command, purpose, cwd, current):
            assert (command, purpose, cwd) == (argv, "Read the YAML feed", str(tmp_path))
            assert await current()
            with pytest.raises(ValueError):
                await runner.review_command(worker.id, proposal)
            if outcome == "unavailable":
                raise scheduler.worker_terminal.TerminalUnavailable("private CLI diagnostic")
            if outcome == "lost":
                raise OSError("private CLI diagnostic")
            return outcome

        monkeypatch.setattr(scheduler.worker_terminal, "review", review)
        runner.start()
        try:
            await wait_until(lambda: runner.get_state(worker.id)["status"] == "blocked")
            proposal = runner.get_state(worker.id)["unblock"]["id"]
            assert runner._activity().events[-1]["status"] == "blocked"
            result = await runner.review_command(worker.id, proposal)
            with pytest.raises(ValueError):
                await runner.review_command(worker.id, proposal)
            if outcome == 0:
                await wait_until(lambda: runner.get_state(worker.id)["status"] == "success")
                assert attempts == [worker.id, worker.id]
            else:
                assert attempts == [worker.id] and not runner.is_queued(worker.id)
                assert "private CLI diagnostic" not in result
                if outcome == "unavailable":
                    assert "Could not open" in result
            assert not runner.is_queued(other.id)
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_cancel_after_package_approval_keeps_engineer_failure_id(tmp_path, monkeypatch, command_account):
    from roosta.board import roosta_engineer_item

    worker = task_config.TaskConfig(id="roosta-engineer", skill="build", dir=str(tmp_path))
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)

    async def review(command, purpose, cwd, grant):
        assert await grant()
        return 0

    async def execute(task):
        if runner.get_state(task.id)["run_count"]:
            await asyncio.Future()
        return "blocked", {"details": {"command": ["npm", "install", "yaml"]}}, "Read YAML", ""

    monkeypatch.setattr(scheduler.worker_terminal, "review", review)
    runner = make_runner(tmp_path, [worker], execute)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: runner.get_state(worker.id)["unblock"])
            state = runner.get_state(worker.id)
            card = roosta_engineer_item([state])
            assert card["action_label"] == "Review package"
            await runner.review_command(worker.id, state["unblock"]["id"])
            await wait_until(lambda: runner.get_state(worker.id)["run_id"])
            assert await runner.cancel_run(worker.id, runner.get_state(worker.id)["run_id"]) is None
        finally:
            await runner.stop()
        saved = vars(runner._load_state(worker))
        assert saved["status"] == "interrupted" and not saved["unblock"]
        restored = roosta_engineer_item([saved])
        assert restored["id"] == card["id"]
        assert restored["situation"] == "Read YAML"

    asyncio.run(scenario())


@pytest.mark.parametrize("exit_code", [0, 7])
@pytest.mark.parametrize("removal", ["dashboard", "schedule", "reconciled"])
def test_removed_worker_saves_terminal_outcome(tmp_path, monkeypatch, command_account, exit_code, removal):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    tasks = [worker]
    runner = make_runner(tmp_path, tasks, None)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    monkeypatch.setattr(scheduler.paths, "STATE_DIR", tmp_path / "state")
    runner._tasks_file.write_text("tasks:\n  - id: reader\n    skill: read\n")
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._running = True
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")

    async def review(argv, purpose, cwd, grant):
        assert await grant()
        tasks.clear()
        if removal == "dashboard":
            assert runner.remove(worker.id)
            tasks.append(worker)
            runner._spawn_new_tasks()  # Re-add the same ID before Terminal reports its exit.
        elif removal == "reconciled":
            runner._spawn_new_tasks()
            tasks.append(worker)
        return exit_code

    monkeypatch.setattr(scheduler.worker_terminal, "review", review)
    result = asyncio.run(runner.review_command(worker.id, state.unblock["id"]))
    restored = runner._load_state(worker)
    assert ("exit 7" if exit_code else "succeeded") in result
    assert restored.command_result == result
    assert restored.command_needs_manual_run and not restored.unblock
    assert not runner.is_queued(worker.id) and not runner._command_retries


def test_changed_connector_or_escaped_directory_revokes_review(tmp_path, monkeypatch, command_account):
    from roosta import connectors
    root = tmp_path / "workspace"
    root.mkdir()
    alias = root / "project"
    alias.symlink_to(root)
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(alias), requires=["gh"])
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", root)
    registry = connectors.Connectors([connectors.Connector("gh", ["probe"], login="gh auth login")], clock=lambda: 0)
    runner = scheduler.TaskRunner(task_loader=lambda: [worker], cache_dir=tmp_path, connector_registry=registry)
    state = runner._states[worker.id] = runner._load_state(worker)
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["gh", "auth", "login"], "Read issues", "gh")
    proposal = state.unblock["id"]
    runner._running = True
    registry._cache["gh"] = (0, "auth-failed", "")

    async def review(_argv, _purpose, _cwd, current):
        original = registry.by_id["gh"]
        registry._cache["gh"] = (0, "success", "")
        assert not await current()
        registry._cache["gh"] = (0, "auth-failed", "")
        registry.by_id["gh"] = connectors.Connector("gh", ["replacement"], login="gh auth login")
        assert not await current()
        assert not json.loads((tmp_path / "reader.json").read_text())["unblock"].get("granted")
        registry.by_id["gh"] = connectors.Connector("gh", login="different login")
        assert not await current()
        registry.by_id["gh"] = original
        assert await current()
        return None

    monkeypatch.setattr(scheduler.worker_terminal, "review", review)
    assert "cancelled" in asyncio.run(runner.review_command(worker.id, proposal))
    alias.unlink()
    alias.symlink_to(tmp_path)
    runner._offer_command(state, scheduler.execution_task(worker), ["gh", "auth", "login"], "Read issues", "gh")
    assert not state.unblock


@pytest.mark.parametrize("change_connection", [False, True])
def test_approved_connector_login_rechecks_signin_for_one_worker(tmp_path, monkeypatch, command_account, change_connection):
    from roosta import connectors

    async def scenario():
        checked, ran = [], []
        async def checker(connector):
            checked.append(connector.id)
            return ("auth-failed" if len(checked) == 1 else "success"), ""

        async def execute(task):
            ran.append(task.id)
            return "success", {"summary": "done"}, "", ""

        tasks = [task_config.TaskConfig(id=id, skill="reader", dir=str(tmp_path), requires=["teams"])
                 for id in ("first", "second")]
        registry = connectors.Connectors([connectors.Connector("teams", ["probe"], login="msteams login")],
                                         checker=checker)
        runner = make_runner(tmp_path, tasks, execute)
        runner._connectors = registry
        runner._auth_retry_interval = 3600
        monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)

        async def review(argv, purpose, cwd, current):
            assert await current() and argv == ["msteams", "login"] and "reader" in purpose
            if change_connection:
                tasks[1].connection = "replacement"
                return 0
            registry.forget_verdict("teams")
            assert await registry.signed_out(["teams"]) == []
            return 0

        monkeypatch.setattr(scheduler.worker_terminal, "review", review)
        runner.start()
        try:
            await wait_until(lambda: all(s["status"] == "blocked" for s in runner.get_states()))
            proposal = runner.get_state("second")["unblock"]["id"]
            result = await runner.review_command("second", proposal)
            if change_connection:
                assert "not queued" in result and not runner.is_queued("second")
                assert not runner._command_retries and not ran
                assert await registry.signed_out(["teams"]) == []
                assert checked == ["teams"] * 2
            else:
                await wait_until(lambda: runner.get_state("second")["status"] == "success")
                assert ran == ["second"] and checked == ["teams"] * 3
            assert runner.get_state("first")["status"] == "blocked"
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_command_review_route_rejects_cross_origin_and_unknown_proposal():
    import httpx

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=appmod.app),
                                     base_url="http://localhost") as client:
            url = "/api/tasks/missing/command/stale"
            assert (await client.post(url, headers={"Origin": "https://example.org"})).status_code == 403
            assert (await client.post(url, json={"argv": ["npm", "install", "yaml"]})).status_code == 409

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["storage", "config", "manual", "protected", "shutdown"])
def test_worker_command_success_must_still_belong_to_worker(tmp_path, monkeypatch, command_account, change):
    from dataclasses import replace
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    tasks = [worker]
    runner = make_runner(tmp_path, tasks, None)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    runner._running = True
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._triggers[worker.id] = asyncio.Event()
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    proposal = state.unblock["id"]
    admitted = True

    async def review(_argv, _purpose, _cwd, current):
        nonlocal admitted
        assert await current()
        if change == "config":
            tasks[0] = replace(worker, unrestricted=True)
        elif change == "manual":
            runner.trigger(worker.id)
            assert runner.cancel_queued(worker.id)
            assert state.unblock["reviewing"]
            with pytest.raises(ValueError):
                await runner.review_command(worker.id, state.unblock["id"])
        elif change == "storage":
            def fail(_state):
                raise OSError("private path")
            monkeypatch.setattr(runner, "_save_state", fail)
            return 0
        elif change == "protected":
            monkeypatch.setattr(scheduler.ai_connections, "CONNECTIONS_DIR", tmp_path)
        else:
            admitted = False
        assert not await current()
        return 0

    monkeypatch.setattr(scheduler.worker_terminal, "review", review)
    job = runner.review_command(worker.id, proposal, admitted=lambda: admitted)
    if change == "storage":
        with pytest.raises(OSError):
            asyncio.run(job)
        restored = runner._load_state(worker)
        assert not restored.unblock and "outcome unknown" in restored.last_error

        async def recover():
            async def execute(task):
                return "success", {}, "", ""

            worker.interval = 0  # Immediately due even without a manual run.
            restarted = make_runner(tmp_path, [worker], execute)
            restarted.start()
            try:
                await asyncio.sleep(2 * restarted._poll_interval)
                assert restarted.get_state(worker.id)["run_count"] == 0
                restarted.trigger(worker.id)
                await wait_until(lambda: restarted.get_state(worker.id)["status"] == "success")
            finally:
                await restarted.stop()

        asyncio.run(recover())

    else:
        assert "not queued" in asyncio.run(job)
    assert not runner.is_queued(worker.id)
    assert not runner._command_retries


def test_worker_command_cache_validates_before_reoffer(tmp_path, monkeypatch):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    runner = make_runner(tmp_path, [worker], None)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    default = "a" * 32
    monkeypatch.setattr(scheduler.ai_connections, "get", lambda **_: {"id": default})
    state = runner._load_state(worker)
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    state.unblock["reviewing"] = True
    state.command_result = "Review the command in Terminal."
    runner._save_state(state)
    restored = runner._load_state(worker)
    assert restored.unblock["id"] != state.unblock["id"]
    assert restored.unblock["purpose"] == "Read YAML" and not restored.unblock.get("reviewing")
    assert "interrupted" in restored.command_result.lower()
    default = "b" * 32
    revoked = runner._load_state(worker)
    assert not revoked.unblock and not revoked.command_result
    default = "a" * 32
    restored = runner._load_state(worker)
    assert not restored.unblock and not restored.command_result
    state.unblock["argv"] = ["unsupported"]
    runner._save_state(state)
    assert not runner._load_state(worker).unblock


@pytest.mark.parametrize("change_connection", [False, True])
def test_cached_offer_binding_checked_with_unavailable_directory(tmp_path, monkeypatch, command_account, change_connection):
    root = tmp_path / "workspace"
    root.mkdir()
    alias = root / "project"
    alias.symlink_to(root)
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(alias), connection=command_account)
    runner = make_runner(tmp_path, [worker], None)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", root)
    state = runner._load_state(worker)
    state.status = "blocked"
    state.last_run = datetime.now(timezone.utc).isoformat()
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    runner._save_state(state)

    alias.unlink()
    alias.symlink_to(tmp_path)
    if change_connection:
        worker.connection = "replacement"

    async def scenario():
        runner.start()
        try:
            assert not runner.get_state(worker.id)["unblock"]
            await asyncio.sleep(2 * runner._poll_interval)
            alias.unlink()
            alias.symlink_to(root)
            worker.connection = command_account
            if change_connection:
                await asyncio.sleep(2 * runner._poll_interval)
                assert not runner.get_state(worker.id)["unblock"]
            else:
                await wait_until(lambda: runner.get_state(worker.id)["unblock"])
                restored = runner.get_state(worker.id)["unblock"]
                assert restored["binding"] == state.unblock["binding"]
                assert restored["id"] != state.unblock["id"]
            assert runner.get_state(worker.id)["run_count"] == 0
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["skill", "default connection", "unrestricted", "pin default"])
def test_command_retry_rechecks_worker_after_writer_queue(tmp_path, monkeypatch, change):
    async def scenario():
        ran = []
        argv = ["npm", "install", "yaml"]

        async def execute(task):
            ran.append(task.skill)
            return "blocked", {"details": {"command": argv}}, "Read YAML", ""

        async def approve(*args):
            return 0

        tasks = [task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path), writer=True)]
        default = "first"
        monkeypatch.setattr(scheduler.ai_connections, "get", lambda *a, **k: {"id": default, "provider": "pi"})
        monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
        monkeypatch.setattr(scheduler.worker_terminal, "review", approve)
        runner = make_runner(tmp_path, tasks, execute)
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("reader")["status"] == "blocked")
            async with runner._writer_slot("other"):
                proposal = runner.get_state("reader")["unblock"]["id"]
                await runner.review_command("reader", proposal)
                assert runner.trigger("reader")
                await wait_until(lambda: runner.waiting_behind("reader") == "other")
                if change == "skill":
                    tasks[0].skill = "replacement"
                elif change == "pin default":
                    tasks[0].connection = default
                elif change == "unrestricted":
                    tasks[0].unrestricted = True
                else:
                    default = "replacement"
            await wait_until(lambda: not runner.is_queued("reader"))
            assert ran == ["read"] and not runner.is_queued("reader")
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_worker_command_route_redacts_storage_failure(monkeypatch):
    import httpx

    async def fail(*args, **kwargs):
        raise OSError("private diagnostic")

    monkeypatch.setattr(appmod.runner, "review_command", fail)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=appmod.app),
                                     base_url="http://localhost") as client:
            response = await client.post("/api/tasks/reader/command/ticket")
            assert response.status_code == 500
            assert "Check Terminal" in response.json()["error"]
            assert "private diagnostic" not in response.text

    asyncio.run(scenario())

@pytest.mark.parametrize("change", [{"unrestricted": True}, {"connection": "replacement"}])
def test_config_edit_before_review_revokes_live_and_saved_offer(tmp_path, monkeypatch, command_account, change):
    from dataclasses import replace
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path), connection=command_account)
    tasks = [worker]
    runner = make_runner(tmp_path, tasks, None)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._running = True
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    runner._save_state(state)
    tasks[0] = replace(worker, **change)
    assert not runner._load_state(tasks[0]).unblock
    with pytest.raises(ValueError):
        asyncio.run(runner.review_command(worker.id, state.unblock["id"]))
    assert not state.unblock and not runner._command_retries


@pytest.mark.parametrize("change", ["unreadable", "other account", "yaml date"])
def test_successful_command_consumed_if_final_match_unavailable(tmp_path, monkeypatch, change):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    settings = tmp_path / "connections.json"
    account = {"id": "a" * 32, "provider": "anthropic"}
    original = json.dumps({"default": account["id"], "connections": [account]})
    settings.write_text(original)
    monkeypatch.setattr(scheduler.ai_connections, "CONNECTIONS_FILE", settings)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    runner = make_runner(tmp_path, [worker], None)
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._running = True
    runner._triggers[worker.id] = asyncio.Event()
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")

    async def approve(argv, purpose, cwd, current):
        assert await current()
        if change == "unreadable":
            settings.write_text("{")
        elif change == "other account":
            replacement = {**account, "id": "b" * 32}
            settings.write_text(json.dumps({"default": replacement["id"], "connections": [account, replacement]}))
        else:
            worker.run_at = scheduler.yaml.safe_load("2026-12-03")
        return 0

    monkeypatch.setattr(scheduler.worker_terminal, "review", approve)
    result = asyncio.run(runner.review_command(worker.id, state.unblock["id"]))
    assert not state.unblock and not runner.is_queued(worker.id) and not runner._command_retries
    settings.write_text(original)
    restored = runner._load_state(worker)
    assert not restored.unblock and restored.command_result == result
    assert "Command succeeded" in result and "not queued" in result and "manually" in result


@pytest.mark.parametrize("malformed", [
    "missing",
    "missing-pinned",
    None,
    {"default": []},
    {"connections": [None]},
    {"connections": [{"id": "a" * 32}]},
], ids=["missing-file", "missing-pinned-file", "invalid-json", "default-list", "null-account", "missing-provider"])
def test_connection_read_error_preserves_command_review(tmp_path, monkeypatch, malformed):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path),
                                    connection="a" * 32 if malformed == "missing-pinned" else "")
    settings = tmp_path / "connections.json"
    account = {"id": "a" * 32, "provider": "anthropic"}
    original = json.dumps({"default": account["id"], "connections": [account]})
    settings.write_text(original)
    monkeypatch.setattr(scheduler.ai_connections, "CONNECTIONS_FILE", settings)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    runner = make_runner(tmp_path, [worker], None)
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._running = True
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    runner._save_state(state)
    proposal = state.unblock["id"]

    async def cancel(argv, purpose, cwd, current):
        assert settings.read_text() == original and await current()
        return None

    monkeypatch.setattr(scheduler.worker_terminal, "review", cancel)
    if malformed in ("missing", "missing-pinned"):
        settings.unlink()
    else:
        settings.write_text("{" if malformed is None else json.dumps(json.loads(original) | malformed))
        with pytest.raises(ValueError, match="AI connection settings") as exc:
            scheduler.ai_connections.get(connected=False)
        assert not isinstance(exc.value, scheduler.ai_connections.MissingConnection)
    with pytest.raises(ValueError, match="no longer available"):
        asyncio.run(runner.review_command(worker.id, proposal))
    assert state.unblock.get("id") == proposal
    restored = runner._load_state(worker)
    assert restored.unblock["binding"] == state.unblock["binding"]
    assert restored.unblock["id"] != proposal

    async def recover():
        runner._triggers[worker.id] = asyncio.Event()
        loop = asyncio.create_task(runner._supervised_loop(worker.id))
        try:
            await wait_until(lambda: state.status == "error")
            settings.write_text(original)
            await wait_until(lambda: state.status == "blocked")
        finally:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)

    asyncio.run(recover())
    assert runner._load_state(worker).unblock["purpose"] == "Read YAML"
    assert "cancelled" in asyncio.run(runner.review_command(worker.id, proposal))

    remaining = [] if malformed in ("missing", "missing-pinned") else [account]
    settings.write_text(json.dumps({"default": "b" * 32, "connections": remaining}))
    with pytest.raises(scheduler.ai_connections.MissingConnection):
        scheduler.ai_connections.get(connected=False)
    assert not runner._load_state(worker).unblock
    with pytest.raises(ValueError, match="no longer available"):
        asyncio.run(runner.review_command(worker.id, state.unblock["id"]))
    settings.write_text(original)
    assert not state.unblock and not runner._load_state(worker).unblock


@pytest.mark.parametrize("edit", [False, True])
def test_package_block_recovers_after_config_read_error(tmp_path, monkeypatch, command_account, edit):
    async def scenario():
        worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
        broken = False

        def load():
            if broken:
                raise ValueError("invalid task config")
            return [worker]

        async def execute(task):
            if task.unrestricted:
                return "success", {"summary": "done"}, "", ""
            return "blocked", {"details": {"command": ["npm", "install", "yaml"]}}, "Read YAML", ""

        monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
        runner = make_runner(tmp_path, [worker], execute, task_loader=load)
        runner.start()
        try:
            state = runner._states[worker.id]
            await wait_until(lambda: state.status == "blocked")
            proposal = state.unblock["id"]
            broken = True
            await wait_until(lambda: state.status == "error")
            worker.unrestricted = edit
            broken = False
            if edit:
                worker.interval = 0
                await wait_until(lambda: state.status == "success")
                assert not state.unblock
            else:
                await wait_until(lambda: state.status == "blocked")
                assert state.unblock["id"] == proposal and state.last_error == "Read YAML"
                async def cancel(argv, purpose, cwd, current):
                    assert await current()
                    return None
                monkeypatch.setattr(scheduler.worker_terminal, "review", cancel)
                assert "cancelled" in await runner.review_command(worker.id, proposal)
                assert state.run_count == 1
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("expire_at", ["open", "approve"])
def test_expired_login_is_reprobed_before_execution(tmp_path, monkeypatch, command_account, expire_at):
    from roosta import connectors
    from unittest.mock import AsyncMock

    async def scenario():
        clock = 0
        worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path), requires=["gh"])
        checker = AsyncMock(side_effect=[("auth-failed", ""), ("success", "")])
        registry = connectors.Connectors([connectors.Connector("gh", ["probe"], login="gh auth login")],
                                         clock=lambda: clock, checker=checker)
        runner = scheduler.TaskRunner(task_loader=lambda: [worker], cache_dir=tmp_path, connector_registry=registry)
        monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
        state = runner._states[worker.id] = runner._load_state(worker)
        state.status = "blocked"
        runner._running = True
        assert await registry.signed_out(["gh"])
        cid, argv = registry.login_offer(["gh"])
        runner._offer_command(state, scheduler.execution_task(worker), argv, "Read issues", cid)

        async def review(_argv, _purpose, _cwd, current):
            nonlocal clock
            assert expire_at == "approve"
            clock += connectors.CHECK_CACHE_SECONDS
            assert not await current()
            return None

        monkeypatch.setattr(scheduler.worker_terminal, "review", review)
        if expire_at == "open":
            clock += connectors.CHECK_CACHE_SECONDS
            assert registry.login_offer(["gh"]) == ("", [])
            with pytest.raises(ValueError):
                await runner.review_command(worker.id, state.unblock["id"])
        else:
            assert "cancelled" in await runner.review_command(worker.id, state.unblock["id"])
        assert checker.await_count == 2 and not runner._command_retries

    asyncio.run(scenario())


@pytest.mark.parametrize("when", ["startup", "poll", "review"])
def test_stale_command_revocation_retries_after_write_failure(tmp_path, monkeypatch, command_account, when):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    other = task_config.TaskConfig(id="other", skill="other")
    ran = []

    async def execute(task):
        ran.append(task.id)
        return "success", {}, "", ""

    runner = make_runner(tmp_path, [worker, other], execute)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    state = runner._load_state(worker)
    state.status = "blocked"
    state.last_run = datetime.now(timezone.utc).isoformat()
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    proposal = state.unblock["id"]
    runner._save_state(state)
    save = runner._save_state
    failures = []

    def fail(state, parent=None):
        if state.id == worker.id:
            failures.append(1)
            raise OSError("read-only cache")
        save(state)

    async def scenario():
        worker.unrestricted = when == "startup"
        monkeypatch.setattr(runner, "_save_state", fail)
        runner.start()
        try:
            if when != "startup":
                proposal_id = runner.get_state(worker.id)["unblock"]["id"]
                worker.unrestricted = True
                if when == "review":
                    with pytest.raises(ValueError):
                        await runner.review_command(worker.id, proposal_id)
                await wait_until(lambda: failures)
            worker.unrestricted = False  # A confirmed revocation must survive this reversal.
            runner.trigger(worker.id)
            await wait_until(lambda: ran == ["other"] and len(failures) >= 2)
            assert not runner.get_state(worker.id)["unblock"] and not runner.is_queued(worker.id)
            with pytest.raises(ValueError, match="no longer available"):
                await runner.review_command(worker.id, proposal)
            monkeypatch.setattr(runner, "_save_state", save)
            cache = runner._cache_dir / "reader.json"
            await wait_until(lambda: not json.loads(cache.read_text())["unblock"])
            assert not runner._load_state(worker).unblock and ran == ["other"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("operation", ["replace key", "login"])
def test_worker_command_identity_change_revokes_offer_and_queued_retry(tmp_path, monkeypatch, pinned, operation):
    from unittest.mock import AsyncMock, Mock

    connections = scheduler.ai_connections
    monkeypatch.setattr(connections, "CONNECTIONS_FILE", tmp_path / "accounts.json")
    store = Mock()
    monkeypatch.setattr(connections, "_keyring", lambda: store)
    account = connections.create({"provider": "openai", "auth": "cli" if operation == "login" else "api_key",
                                  "api_key": "old", "default_if_unset": True})
    tasks = [task_config.TaskConfig(id=name, skill="read", dir=str(tmp_path), writer=True,
                                    connection=account["id"] if pinned else "") for name in ("offer", "retry")]
    calls = []

    async def execute(task):
        calls.append(task.id)
        return "blocked", {"details": {"command": ["npm", "install", "yaml"]}}, "Read YAML", ""

    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    monkeypatch.setattr(appmod, "read_task_list", lambda: tasks)
    monkeypatch.setattr(ai_settings, "jobs", {})
    monkeypatch.setattr(ai_settings, "job_tasks", {})
    monkeypatch.setattr(ai_settings, "run_operation", AsyncMock())
    monkeypatch.setattr(scheduler.worker_terminal, "review", AsyncMock(return_value=0))
    runner = make_runner(tmp_path, tasks, execute)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: all(runner.get_state(t.id)["unblock"] for t in tasks))
            proposal = runner.get_state("offer")["unblock"]["id"]
            async with runner._writer_slot("other"):
                await runner.review_command("retry", runner.get_state("retry")["unblock"]["id"])
                await wait_until(lambda: runner.waiting_behind("retry") == "other")
                if operation == "login":
                    result = await appmod.api_ai_operation({"id": account["id"], "operation": "login"})
                    assert result.status_code == 202
                    await ai_settings.job_tasks[account["id"]]
                else:
                    result = await appmod.api_ai_change(account["id"], {"api_key": "new"})
                    assert result.status_code == 200
                    store.set_password.assert_called_with("Roosta AI", account["credential_ref"], "new")
                with pytest.raises(ValueError, match="no longer available"):
                    await runner.review_command("offer", proposal)
            await wait_until(lambda: not runner.is_queued("retry"))
            assert not runner.get_state("offer")["unblock"] and sorted(calls) == ["offer", "retry"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["delete pinned", "pin default"])
def test_account_change_at_terminal_refuses_grant(tmp_path, monkeypatch, command_account, change):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path),
                                    connection=command_account if change == "delete pinned" else "")
    runner = make_runner(tmp_path, [worker], None)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._running = True
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")

    async def review(argv, purpose, cwd, grant):
        if change == "delete pinned":
            scheduler.ai_connections.CONNECTIONS_FILE.write_text('{"connections":[]}')
        else:
            worker.connection = command_account
        assert not await grant()
        return None

    monkeypatch.setattr(scheduler.worker_terminal, "review", review)
    asyncio.run(runner.review_command(worker.id, state.unblock["id"]))
    assert not state.unblock and not runner._load_state(worker).unblock


@pytest.mark.parametrize("writer", [False, True])
@pytest.mark.parametrize("change", ["definition", "signed out", "probe error", "removed during probe", "replaced during probe", "worker edited during probe", "superseded during probe"])
def test_queued_login_retry_requires_current_connector(tmp_path, monkeypatch, command_account, change, writer):
    from dataclasses import replace
    from roosta import connectors

    async def scenario():
        status = "auth-failed"
        connector = connectors.Connector("gh", ["probe"], login="gh auth login")
        probing, release = asyncio.Event(), asyncio.Event()

        async def checker(_connector):
            if status == "final probe":
                if change == "superseded during probe":
                    probing.set()
                    await release.wait()
                    return "success", ""
                if change == "worker edited during probe":
                    worker.requires = []
                    return "error", ""
                if change == "removed during probe":
                    del registry.by_id["gh"]
                else:
                    registry.by_id["gh"] = replace(connector, check=["different"])
                return "auth-failed", ""
            return status, ""

        registry = connectors.Connectors([connector], checker=checker)
        worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path), requires=["gh"], writer=writer)
        dispatched = []
        async def execute(task):
            dispatched.append(task.id)
            return "success", {}, "", ""

        def change_connector():
            nonlocal status
            if change == "definition":
                registry.by_id["gh"] = replace(connector, check=["different"])
            elif change.endswith("during probe"):
                status = "final probe"
            else:
                status = "auth-failed" if change == "signed out" else "error"

        async def check_auth(task):
            if not writer:
                change_connector()
            return True

        async def approve(argv, purpose, cwd, grant):
            nonlocal status
            assert await grant()
            status = "success"
            return 0

        runner = make_runner(tmp_path, [worker], execute, auth_checker=check_auth)
        runner._connectors = registry
        monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
        monkeypatch.setattr(scheduler.worker_terminal, "review", approve)
        runner.start()
        try:
            state = runner._states[worker.id]
            await wait_until(lambda: state.unblock)
            async with runner._writer_slot("other"):
                await runner.review_command(worker.id, state.unblock["id"])
                if writer:
                    await wait_until(lambda: runner.waiting_behind(worker.id) == "other")
                    change_connector()
            if change == "superseded during probe":
                await asyncio.wait_for(probing.wait(), 2)
                status = "auth-failed"
                registry.forget_verdict("gh")
                assert await registry.verdict("gh") == ("auth-failed", "")
                release.set()
            if change == "worker edited during probe":
                await wait_until(lambda: dispatched)
                assert not runner._load_state(worker).command_needs_manual_run
                assert not state.requires
                assert [e["source"] for e in runner._activity().events if e["event"] == "start"] == ["scheduled"]
                return
            await wait_until(lambda: dispatched or (state.status == "blocked" and not runner.is_queued(worker.id)))
            assert not dispatched
            assert "gh" in state.last_error and state.run_count == 0
            if change.endswith("during probe"):
                assert runner._load_state(worker).command_needs_manual_run
                await asyncio.sleep(2 * runner._poll_interval)
                assert not dispatched
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("restart", [False, True])
def test_yaml_directory_link_outage_preserves_package_offer(tmp_path, monkeypatch, command_account, restart):
    from roosta.board import board_health, roosta_engineer_item

    root = tmp_path / "workspace"
    target = root / "data"
    target.mkdir(parents=True)
    alias = root / "project"
    alias.symlink_to(target)
    tasks_file = root / "tasks.yaml"
    tasks_file.write_text("tasks:\n  - id: reader\n    skill: read\n    dir: project\n")
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", root)
    monkeypatch.setattr(scheduler.paths, "TASKS_FILE", tasks_file)
    worker, = task_config.load_tasks()
    runner = make_runner(tmp_path, [], None, task_loader=task_config.load_tasks)
    state = runner._load_state(worker)
    state.status = "blocked"
    state.last_run = datetime.now(timezone.utc).isoformat()
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    runner._save_state(state)

    async def scenario():
        if restart:
            alias.unlink()
        runner.start()
        try:
            if not restart:
                assert runner.get_state(worker.id)["unblock"]
                alias.unlink()
            await wait_until(lambda: worker.id in runner._dormant_offers)
            blocked = runner.get_state(worker.id)
            assert not blocked["unblock"] and blocked["status"] == "blocked"
            failure, = board_health([blocked])["automation_failures"]
            assert failure["reason"] == blocked["last_error"]
            assert "directory" in failure["reason"]
            card = roosta_engineer_item([dict(blocked, id="roosta-engineer")])
            assert card["situation"] == failure["reason"] and card["action_label"] != "Review package"
            alias.symlink_to(target)
            await wait_until(lambda: runner.get_state(worker.id)["unblock"])
            restored = runner.get_state(worker.id)["unblock"]
            assert restored["cwd"] == str(target) and restored["id"] != state.unblock["id"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_ineligible_package_directory_is_a_board_failure(tmp_path, monkeypatch, command_account):
    from roosta.board import board_health

    async def scenario():
        root = tmp_path / "workspace"
        root.mkdir()
        monkeypatch.setattr(scheduler.paths, "WORKSPACE", root)
        worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
        async def execute(task):
            return "blocked", {"details": {"command": ["npm", "install", "yaml"]}}, "Read YAML", ""

        runner = make_runner(tmp_path, [worker], execute)
        runner.start()
        try:
            await wait_until(lambda: runner.get_state(worker.id)["run_count"])
            state = runner.get_state(worker.id)
            assert not state["unblock"] and state["status"] == state["last_output"]["status"] == "error"
            failure, = board_health([state])["automation_failures"]
            assert failure["id"] == worker.id and "inside the workspace" in failure["reason"]
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_terminal_grant_requires_saved_permission(tmp_path, monkeypatch, command_account):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    runner = make_runner(tmp_path, [worker], None)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._running = True
    state.status = "blocked"
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    save = runner._save_state

    def fail_grant(state):
        if state.unblock.get("granted"):
            raise OSError("cache unavailable")
        save(state)

    async def approve(argv, purpose, cwd, grant):
        await grant()
        pytest.fail("Terminal received permission before the grant was saved")

    monkeypatch.setattr(runner, "_save_state", fail_grant)
    monkeypatch.setattr(scheduler.worker_terminal, "review", approve)
    asyncio.run(runner.review_command(worker.id, state.unblock["id"]))
    restored = runner._load_state(worker)
    assert restored.unblock and not restored.command_needs_manual_run and not runner.is_queued(worker.id)


@pytest.mark.parametrize("connector", ["", "gh"])
def test_disconnect_during_terminal_review_refuses_grant(tmp_path, monkeypatch, connector):
    from unittest.mock import AsyncMock
    from roosta import connectors

    accounts = scheduler.ai_connections
    monkeypatch.setattr(accounts, "CONNECTIONS_FILE", tmp_path / "accounts.json")
    account = accounts.create({"provider": "ollama", "default_if_unset": True})
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path), requires=["gh"])
    runner = make_runner(tmp_path, [worker], None)
    registry = connectors.Connectors([connectors.Connector("gh", ["probe"], login="gh auth login")],
                                     checker=AsyncMock(return_value=("auth-failed", "")))
    runner._connectors = registry
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    monkeypatch.setattr(appmod, "read_task_list", lambda: [worker])
    monkeypatch.setattr(appmod, "chat_router", None)
    state = runner._states[worker.id] = runner._load_state(worker)
    runner._running = True
    state.status = "blocked"
    argv = ["gh", "auth", "login"] if connector else ["npm", "install", "yaml"]
    runner._offer_command(state, scheduler.execution_task(worker), argv, "Read issues", connector)

    async def review(argv, purpose, cwd, grant):
        assert (await appmod.api_ai_disconnect(account["id"])).status_code == 200
        assert not await grant()
        return None

    monkeypatch.setattr(scheduler.worker_terminal, "review", review)
    asyncio.run(runner.review_command(worker.id, state.unblock["id"]))


@pytest.mark.parametrize("offer_kind", ["active", "dormant", "granted"])
def test_removed_worker_cannot_restore_ungranted_offer(tmp_path, monkeypatch, command_account, offer_kind):
    directory = tmp_path / "project"
    directory.mkdir()
    tasks_file = tmp_path / "tasks.yaml"
    tasks_file.write_text("tasks:\n  - id: reader\n    skill: read\n    dir: project\n")
    monkeypatch.setattr(scheduler.paths, "TASKS_FILE", tasks_file)
    runner = make_runner(tmp_path, [], None)
    runner._task_loader = None  # Read the schedule through the production loader.
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    worker, = task_config.load_tasks()
    state = runner._load_state(worker)
    state.status = "blocked"
    state.run_count = 3
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    runner._save_state(state)
    if offer_kind == "dormant":
        directory.rmdir()

    async def scenario():
        runner.start()
        try:
            if offer_kind == "granted":
                live = runner._states[worker.id]
                live.unblock["granted"] = True
                runner._save_state(live)
            else:
                tasks_file.unlink()
                await wait_until(lambda: runner.get_state(worker.id)["status"] == "error")
                assert json.loads((runner._cache_dir / "reader.json").read_text())["unblock"]
                save = runner._save_state

                def fail_first_write(state, parent=None):
                    monkeypatch.setattr(runner, "_save_state", save)
                    raise OSError("temporarily read-only cache")

                monkeypatch.setattr(runner, "_save_state", fail_first_write)
            tasks_file.write_text("tasks: []\n")
            await wait_until(lambda: runner.get_state(worker.id) is None)
            directory.mkdir(exist_ok=True)
            restored = runner._load_state(worker)
            assert not restored.unblock
            assert restored.run_count == 3
            assert restored.command_needs_manual_run == (offer_kind == "granted")
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("poll_before_result", [True, False])
def test_manual_run_during_grant_preserves_unknown_outcome(tmp_path, monkeypatch, command_account, poll_before_result):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    async def execute(task):
        return "blocked", {"details": {"command": ["npm", "install", "yaml"]}}, "Read YAML", ""

    runner = make_runner(tmp_path, [worker], execute)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)

    async def review(argv, purpose, cwd, grant):
        assert await grant()
        worker.nickname = "Edited after approval"
        with pytest.raises(ValueError):
            await runner.review_command(worker.id, runner.get_state(worker.id)["unblock"]["id"])
        runner.trigger(worker.id)
        if poll_before_result:
            await wait_until(lambda: not runner.is_queued(worker.id))
        assert runner._load_state(worker).command_needs_manual_run
        raise OSError("Terminal disconnected")

    monkeypatch.setattr(scheduler.worker_terminal, "review", review)
    async def scenario():
        runner.start()
        try:
            state = runner._states[worker.id]
            await wait_until(lambda: state.unblock)
            result = await runner.review_command(worker.id, state.unblock["id"])
            await asyncio.sleep(2 * runner._poll_interval)
            saved = runner._load_state(worker)
            assert result == saved.command_result == scheduler.UNCERTAIN_COMMAND
            assert saved.command_needs_manual_run and saved.run_count == 1
            assert not runner.is_queued(worker.id)
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("initial", ["absent", "unreadable", "tasks: false", "tasks: null", "{}", "unreadable caches", "symlink caches"])
def test_absent_cached_workers_reconciled_only_after_schedule_read(tmp_path, monkeypatch, command_account, initial):
    tasks_file = tmp_path / "tasks.yaml"
    monkeypatch.setattr(scheduler.paths, "TASKS_FILE", tasks_file)
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    runner = make_runner(tmp_path, [], None)
    runner._task_loader = None
    schedule = "tasks:\n  - id: pending\n    skill: read\n  - id: granted\n    skill: read\n"
    tasks_file.write_text(schedule)
    workers = task_config.load_tasks()
    tasks_file.unlink()
    for worker in workers:
        state = runner._load_state(worker)
        state.run_count = 3
        state.status = "blocked"
        runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
        if worker.id == "granted":
            state.unblock["granted"] = True
        runner._save_state(state)

    async def scenario():
        nonlocal runner
        if initial == "symlink caches":
            for worker in workers:
                cache = runner._cache_dir / f"{worker.id}.json"
                target = tmp_path / worker.id
                cache.rename(target)
                cache.symlink_to(target)
            tasks_file.write_text("tasks: []")
            runner.start()
        elif initial == "unreadable caches":
            tasks_file.write_text("tasks: []")
            with monkeypatch.context() as patch:
                def fail_read(parent, task_id):
                    raise PermissionError("cache unavailable")
                patch.setattr(scheduler.worker_cache, "read", fail_read)
                runner.start()
        else:
            if initial != "unreadable":
                tasks_file.write_text("tasks: []" if initial == "absent" else initial)
            runner.start()
        try:
            if initial not in ("absent", "unreadable caches", "symlink caches"):
                assert runner._load_state(workers[0]).unblock
                tasks_file.write_text("tasks: []")
                runner._spawn_new_tasks()
            if initial in ("unreadable caches", "symlink caches"):
                await runner.stop()
                runner = make_runner(tmp_path, [], None)
                runner._task_loader = None
                tasks_file.write_text(schedule)
                runner.start()
                if initial == "symlink caches":
                    for worker in workers:
                        assert worker.id not in runner._states
                        target = tmp_path / worker.id
                        assert json.loads(target.read_text())["unblock"]
                        target.replace(runner._cache_dir / f"{worker.id}.json")
            else:
                assert not json.loads((runner._cache_dir / "pending.json").read_text())["unblock"]
            tasks_file.write_text(schedule)
            runner._spawn_new_tasks()
            for worker in workers:
                state = runner._states[worker.id]
                assert not state.unblock and state.run_count == 3
                assert state.command_needs_manual_run == (worker.id == "granted")
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", [
    "permission", "truncated", "[]", '{"unblock":false}', '{"unblock":{"granted":null}}',
    '{"command_needs_manual_run":0}',
])
def test_unreadable_cache_waits_for_reconciliation(tmp_path, monkeypatch, fault):
    from roosta.board import board_health

    worker, peer = [task_config.TaskConfig(id=name, skill="read", sensor=True) for name in ("worker", "peer")]
    ran = []

    async def execute(task):
        ran.append(task.id)
        return "success", {}, "", ""

    runner = make_runner(tmp_path, [worker, peer], execute)
    cache = runner._cache_dir / "worker.json"
    cache.parent.mkdir()
    granted = '{"unblock":{"granted":true}}'
    contents = granted if fault == "permission" else fault
    cache.write_text(contents)
    read = scheduler.worker_cache.read

    def read_cache(parent, task_id):
        if task_id == worker.id and fault == "permission":
            raise PermissionError("temporarily unavailable")
        return read(parent, task_id)

    async def scenario():
        try:
            with monkeypatch.context() as patch:
                patch.setattr(scheduler.worker_cache, "read", read_cache)
                runner.start()
                runner._spawn_new_tasks()
                await wait_until(lambda: "peer" in ran)
                assert ran == ["peer"]
                health = board_health(runner.get_states())
                assert not health["ok"]
                failure, = health["degraded"]
                assert failure["id"] == worker.id and "Restore" in failure["reason"]
                assert cache.read_text() == contents
            cache.write_text(granted)
            runner._spawn_new_tasks()
            await asyncio.sleep(2 * runner._poll_interval)
            assert runner.get_state(worker.id)["command_needs_manual_run"]
            assert ran == ["peer"] and cache.read_text() == granted
        finally:
            await runner.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("special", ["directory", "fifo"])
@pytest.mark.parametrize("replace_cache", [False, True])
def test_removed_worker_special_cache_revokes_after_repair(tmp_path, monkeypatch, special, replace_cache):
    worker = task_config.TaskConfig(id="reader", skill="read")
    runner = make_runner(tmp_path, [], None)
    cache = runner._cache_dir
    cache.mkdir()
    path = cache / "reader.json"
    if special == "directory":
        path.mkdir()
    else:
        os.mkfifo(path)
    original_open = os.open

    def checked_open(name, *args, **kwargs):
        assert name != path.name, "special cache file must stay unopened"
        return original_open(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", checked_open)
        runner._revoke_absent_offers([])
    assert (cache / "reader.revoke").is_file()
    if special == "directory":
        path.rmdir()
    else:
        path.unlink()
    if replace_cache:
        path.write_text('{"run_count":3,"unblock":{"purpose":"old proposal"}}')
    restarted = make_runner(tmp_path, [worker], None)
    assert restarted._load_state(worker).run_count == (3 if replace_cache else 0)
    if replace_cache:
        assert json.loads(path.read_text())["unblock"] == {}
    assert not (cache / "reader.revoke").exists()


def test_cache_read_closes_descriptor_when_fdopen_fails(tmp_path, monkeypatch):
    (tmp_path / "reader.json").write_text("{}")
    descriptors = []

    def fail(fd, **kwargs):
        descriptors.append(fd)
        raise OSError("stream unavailable")

    monkeypatch.setattr(os, "fdopen", fail)
    with scheduler.worker_cache.directory(tmp_path) as parent:
        with pytest.raises(OSError, match="stream unavailable"):
            scheduler.worker_cache.read(parent, "reader")
        with pytest.raises(OSError):
            os.fstat(descriptors[0])


@pytest.mark.parametrize("linked", [".roosta", "state", "cache"])
def test_cache_reconciliation_refuses_linked_directory(tmp_path, linked):
    workspace = tmp_path / "workspace"
    cache = workspace / ".roosta/state/cache"
    cache.mkdir(parents=True)
    component = next(path for path in (cache, *cache.parents) if path.name == linked)
    external = tmp_path / "outside"
    component.rename(external)
    component.symlink_to(external, target_is_directory=True)
    contents = '{"unblock":{"argv":["npm","install","yaml"]}}'
    for name in ("configured", "removed"):
        (cache / f"{name}.json").write_text(contents)
        (cache / f"{name}.revoke").touch()

    worker = task_config.TaskConfig(id="configured", skill="read")
    runner = make_runner(tmp_path, [worker], None)
    runner._cache_dir = cache
    async def scenario():
        runner.start()
        try:
            runner._spawn_new_tasks()
            assert "Restore" in runner.get_state(worker.id)["last_error"]
            for name in ("configured", "removed"):
                assert (cache / f"{name}.json").read_text() == contents
                assert (cache / f"{name}.revoke").exists()
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_cache_swap_during_scan_keeps_writes_in_open_directory(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, [], None)
    cache = runner._cache_dir
    external = tmp_path / "outside"
    original = tmp_path / "original"
    contents = '{"unblock":{"purpose":"stale"}}'
    for directory in (cache, external):
        directory.mkdir()
        (directory / "removed.json").write_text(contents)
        (directory / "removed.revoke").touch()
    read = scheduler.worker_cache.read

    def swap(parent, task_id):
        cache.rename(original)
        cache.symlink_to(external, target_is_directory=True)
        return read(parent, task_id)

    monkeypatch.setattr(scheduler.worker_cache, "read", swap)
    runner._revoke_absent_offers([])
    assert (external / "removed.json").read_text() == contents
    assert (external / "removed.revoke").exists()
    assert json.loads((original / "removed.json").read_text())["unblock"] == {}
    assert not (original / "removed.revoke").exists()


@pytest.mark.parametrize("depth", [4000, 12000])
def test_deep_caches_allow_peer_startup_and_recovery(tmp_path, depth):
    workers = [task_config.TaskConfig(id=name, skill="read") for name in ("configured", "peer")]
    ran = []

    async def execute(task):
        ran.append(task.id)
        return "success", {}, "", ""

    runner = make_runner(tmp_path, workers, execute)
    cache = runner._cache_dir
    cache.mkdir()
    contents = '{"details":' + '[' * depth + '0' + ']' * depth + '}'
    for name in ("configured", "removed"):
        (cache / f"{name}.json").write_text(contents)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: ran == ["peer"])
            assert "Restore" in runner.get_state("configured")["last_error"]
            assert (cache / "removed.revoke").exists()
            for name in ("configured", "removed"):
                assert (cache / f"{name}.json").read_text() == contents
                (cache / f"{name}.json").write_text('{"unblock":{"granted":true}}')
            runner._spawn_new_tasks()
            assert runner.get_state("configured")["command_needs_manual_run"]
            assert json.loads((cache / "removed.json").read_text())["unblock"]["granted"]
            assert not (cache / "removed.revoke").exists()
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_live_revocation_survives_restart_after_cache_write_fails(tmp_path, monkeypatch, command_account):
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    monkeypatch.setattr(scheduler.paths, "WORKSPACE", tmp_path)
    runner = make_runner(tmp_path, [worker], None)
    state = runner._load_state(worker)
    state.status = "blocked"
    state.run_count = 3
    runner._offer_command(state, scheduler.execution_task(worker), ["npm", "install", "yaml"], "Read YAML")
    runner._save_state(state)

    def fail(*args):
        raise OSError("read-only cache")

    runner._states[worker.id] = state
    runner._running = True
    worker.unrestricted = True
    monkeypatch.setattr(runner, "_save_state", fail)
    with pytest.raises(ValueError, match="no longer available"):
        asyncio.run(runner.review_command(worker.id, state.unblock["id"]))
    marker = runner._cache_dir / "reader.revoke"
    assert marker.exists()
    assert json.loads((runner._cache_dir / "reader.json").read_text())["unblock"]
    worker.unrestricted = False
    restored = make_runner(tmp_path, [worker], None)._load_state(worker)
    assert not restored.unblock and restored.run_count == 3
    assert not marker.exists()


def test_revocation_reports_failure_to_save_cache_and_marker(tmp_path, monkeypatch):
    worker = task_config.TaskConfig(id="reader", skill="read")
    runner = make_runner(tmp_path, [worker], None)
    state = runner._load_state(worker)
    def fail(*args):
        raise OSError("read-only cache")
    monkeypatch.setattr(scheduler.worker_cache, "write", fail)
    runner._revoke_offer(state)
    assert state.status == "error" and "Cannot save command revocation" in state.last_error
    assert worker.id in runner._pending_revocations


@pytest.mark.parametrize("arrays", [126, 127, 1500])
def test_model_output_fits_restorable_worker_cache(tmp_path, monkeypatch, arrays):
    text = '{"status":"success","details":' + "[" * arrays + "0" + "]" * arrays + "}"
    fake_connection_run(monkeypatch, f"<task-output>{text}</task-output>")
    worker = task_config.TaskConfig(id="reader", skill="read", dir=str(tmp_path))
    runner = make_runner(tmp_path, [worker], scheduler.run_task)

    async def scenario():
        runner.start()
        try:
            await wait_until(lambda: runner._states[worker.id].run_count)
            restored = runner._load_state(worker)
            assert restored.status == ("success" if arrays == 126 else "error")
            if arrays > 126:
                assert "deep" in restored.last_error and "details" not in restored.last_output
        finally:
            await runner.stop()

    asyncio.run(scenario())


def test_storage_recovery_keeps_supervisor_and_manual_trigger(tmp_path, monkeypatch):
    async def scenario():
        task = task_config.TaskConfig(id="worker", skill="skill")
        async def execute(task):
            return "success", {}, "", ""
        runner = make_runner(tmp_path, [task], execute)
        failed = asyncio.Event()
        def full_disk(state):
            if state.status == "error":
                failed.set()
            raise OSError("fixture disk full")
        runner.start()
        try:
            with monkeypatch.context() as patch:
                patch.setattr(runner, "_save_state", full_disk)
                await asyncio.wait_for(failed.wait(), 1)
            assert runner.trigger(task.id)
            await wait_until(lambda: runner.get_state(task.id)["run_count"] == 1)
        finally:
            await runner.stop()
    asyncio.run(scenario())


def test_removed_scheduled_writer_never_dispatches(tmp_path):
    async def scenario():
        tasks = [task_config.TaskConfig(id="waiting", skill="skill", writer=True)]
        calls = []
        async def execute(task):
            calls.append(task.id)
            return "success", {}, "", ""
        runner = make_runner(tmp_path, tasks, execute)
        async with runner._writer_slot("first"):
            runner.start()
            await wait_until(lambda: runner.waiting_behind("waiting") == "first")
            tasks.clear()
        try:
            await wait_until(lambda: runner.get_state("waiting") is None)
            assert not calls and not runner.trigger("waiting")
        finally:
            await runner.stop()
    asyncio.run(scenario())


def test_bad_row_and_bad_retry_do_not_disable_healthy_sibling(tmp_path, monkeypatch):
    schedule = tmp_path / "tasks.yaml"
    monkeypatch.setattr(task_config.paths, "TASKS_FILE", schedule)
    schedule.write_text("tasks:\n  - id: healthy\n    skill: healthy\n  - id: typo\n    skill: typo\n    idle_timeout: soon\n")
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "healthy.json").write_text('{"retry_at": "yesterday"}')
    async def scenario():
        async def execute(task):
            return "success", {}, "", ""
        runner = make_runner(tmp_path, [], execute, task_loader=task_config.load_tasks)
        runner.start()
        try:
            assert runner.trigger("healthy")
            await wait_until(lambda: runner.get_state("healthy")["run_count"] == 1)
            assert runner.get_state("typo")["status"] == "error"
            assert not runner.get_state("healthy")["retry_at"]
            schedule.write_text(schedule.read_text().replace("soon", "90"))
            await wait_until(lambda: runner.get_state("typo")["run_count"] == 1)
        finally:
            await runner.stop()
    asyncio.run(scenario())


def test_precheck_uses_worker_directory_and_treats_bad_quotes_as_inconclusive(tmp_path):
    import shlex
    import sys
    (tmp_path / "unchanged.py").write_text("raise SystemExit(1)")
    task = task_config.TaskConfig(id="worker", skill="skill", dir=str(tmp_path),
                                  precheck=shlex.join([sys.executable, "unchanged.py"]))
    assert asyncio.run(scheduler.precheck_unchanged(task))
    task.precheck = "broken '"
    assert not asyncio.run(scheduler.precheck_unchanged(task))


def test_offline_deadline_overrides_short_interval_until_manual_trigger(tmp_path):
    async def scenario():
        calls = []
        async def offline(task):
            calls.append(task.id)
            return "error", {}, scheduler.ai_backend.OFFLINE_MESSAGE, ""
        task = task_config.TaskConfig(id="worker", skill="skill", interval=.01)
        runner = make_runner(tmp_path, [task], offline)
        runner.start()
        try:
            await wait_until(lambda: runner.get_state("worker")["retry_at"])
            await asyncio.sleep(.08)
            assert calls == ["worker"]
            assert runner.trigger("worker")
            await wait_until(lambda: len(calls) == 2)
        finally:
            await runner.stop()
    asyncio.run(scenario())


def test_add_task_field_at_unterminated_eof(tmp_path):
    path = tmp_path / "tasks.yaml"
    path.write_text("tasks:\n  - id: test\n    skill: example")
    task_config.update_task_fields(path, "test", {"name": "Worker"})
    assert task_config.yaml.safe_load(path.read_text())["tasks"] == [
        {"id": "test", "skill": "example", "name": "Worker"}]


def test_edit_and_clear_first_task_field_preserves_neighbour(tmp_path):
    path = tmp_path / "tasks.yaml"
    other = "  # other worker\n  - id: other\n    skill: other\n"
    path.write_text("tasks:\n  - name: Before\n    id: test\n    skill: example\n" + other)
    task_config.update_task_fields(path, "test", {"name": "After"})
    assert path.read_text().count("name:") == 1
    task_config.update_task_fields(path, "test", {}, ["name"])
    assert "name:" not in path.read_text() and path.read_text().endswith(other)


@pytest.mark.parametrize("extra", ["junk", '{"status":"error"}'])
def test_result_envelope_rejects_trailing_content(extra):
    text = '<task-output>{"status":"success"}' + extra + '</task-output>'
    assert scheduler.parse_task_output(text)["status"] == "unknown"


def test_worker_runtime_discovery_yields_to_event_loop(monkeypatch):
    async def scenario():
        progressed = threading.Event()
        asyncio.get_running_loop().call_soon(progressed.set)
        monkeypatch.setattr(ai_settings.ai_backend, "connection_available", lambda _: progressed.wait(.5))
        assert await ai_settings.check_task_runtime(task_config.TaskConfig(id="a", skill="a"))
    asyncio.run(scenario())


def test_cursor_pruning_preserves_chat_only_sessions_and_defers_on_read_failure(tmp_path, monkeypatch):
    accounts = tmp_path / "accounts"
    monkeypatch.setattr(appmod.ai_connections, "CONNECTIONS_DIR", accounts)
    config = accounts / ("c" * 32) / "cursor"
    sid = "dddddddd-dddd-dddd-dddd-dddddddddddd"
    saved = _make_store(config, sid, age_days=90)
    activity = _make_store(config, "activity-only", age_days=90)
    orphan = _make_store(config, "orphan", age_days=90)
    sessions = tmp_path / "sessions.json"
    sessions.write_text("invalid")
    prune = cursor_sessions.prune_cursor_session_stores
    assert prune(referenced={"activity-only"}, sessions_file=sessions) == 0
    assert orphan.exists()
    sessions.write_text(json.dumps({"doc:a.md": {"session_id": sid, "connection": "c" * 32}}))
    assert prune(referenced={"activity-only"}, sessions_file=sessions) == 1
    assert saved.exists() and activity.exists() and not orphan.exists()


@pytest.mark.parametrize("stale", [False, True])
def test_firing_malformed_worker_preserves_unowned_scratch(tmp_path, monkeypatch, stale):
    schedule = tmp_path / "tasks.yaml"
    schedule.write_text("tasks:\n  - id: notes\n")
    monkeypatch.setattr(task_config.paths, "TASKS_FILE", schedule)
    monkeypatch.setattr(task_config.paths, "STATE_DIR", tmp_path / "state")
    scratch = tmp_path / "state/notes/existing"
    scratch.parent.mkdir(parents=True)
    scratch.write_text("authored")
    task, = task_config.read_task_list()
    assert task.config_error
    if stale:
        task = task_config.TaskConfig(id="notes", skill="notes")  # Last poll preceded the edit.
    runner = make_runner(tmp_path, [task], None)
    runner._states[task.id] = runner._load_state(task)
    assert runner.remove("notes")
    assert not task_config.read_task_list()
    assert scratch.read_text() == "authored"


@pytest.mark.parametrize("edit", ["dir: []", "script: legacy.sh"])
def test_firing_newly_malformed_worker_uses_removed_row(tmp_path, monkeypatch, edit):
    schedule = tmp_path / "tasks.yaml"
    valid = "tasks:\n  - id: notes\n    skill: notes\n"
    schedule.write_text(valid)
    monkeypatch.setattr(task_config.paths, "TASKS_FILE", schedule)
    monkeypatch.setattr(task_config.paths, "STATE_DIR", tmp_path / "state")
    task, = task_config.read_task_list()
    assert not task.config_error
    runner = make_runner(tmp_path, [task], None, task_loader=task_config.read_task_list)
    runner._states[task.id] = runner._load_state(task)
    scratch = tmp_path / "state/notes/authored"
    scratch.parent.mkdir(parents=True)
    scratch.write_text("authored")
    metadata = tmp_path / "state/notes.json"
    metadata.write_text("{}")

    schedule.write_text(valid + f"    {edit}\n")
    current = task_config.read_task_list()
    assert current == [] or current[0].config_error
    assert runner.remove("notes")
    assert task_config.read_task_list() == []
    assert scratch.read_text() == "authored"
    assert metadata.read_text() == "{}"


@pytest.mark.parametrize("change", ["delete", "invalidate", "fire"])
def test_worker_removed_during_readiness(tmp_path, change):
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        tasks = [task_config.TaskConfig(id="worker", skill="skill")]
        calls = []
        async def auth(task):
            started.set()
            await release.wait()
            return change != "fire"
        async def execute(task):
            calls.append(task.id)
            return "success", {}, "", ""
        runner = make_runner(tmp_path, tasks, execute, auth_checker=auth)
        (tmp_path / "tasks.yaml").write_text("tasks:\n  - id: worker\n    skill: skill\n")
        runner.start()
        try:
            await asyncio.wait_for(started.wait(), 1)
            if change == "invalidate":
                tasks[0].config_error = "invalid"
            else:
                if change == "fire":
                    assert runner.remove("worker")
                tasks.clear()
            release.set()
            if change == "invalidate":
                await wait_until(lambda: runner.get_state("worker")["last_error"] == "invalid")
            else:
                await wait_until(lambda: runner.get_state("worker") is None)
        finally:
            release.set()
            await asyncio.sleep(0)
            await runner.stop()
        assert calls == []
        assert not (tmp_path / "cache/worker.json").exists()
    asyncio.run(scenario())


# Wednesday 2026-12-02 09:00 UTC; the task's slot is 08:00 on Mondays.
_WED = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("task, last_run, retry_at, expected", [
    (dict(run_at="10:00"), "", "", 60),                                  # before today's slot
    (dict(run_at="08:00"), "2026-12-02T08:30:00+00:00", "", 60),         # already ran today
    (dict(run_at="08:00"), "2026-12-01T08:00:00+00:00", "", None),       # due
    (dict(interval=3600), "2026-12-02T08:30:00+00:00", "", 60),          # interval not elapsed
    (dict(interval=3600), "2026-12-02T07:59:00+00:00", "", None),
    (dict(weekdays_only=True), "", "", None),
    (dict(days_of_week=["monday"], run_at="08:00"), "", "", 300),        # off day, never ran
    (dict(days_of_week=["monday"], run_at="08:00"), "2026-11-23T08:00:00+00:00", "", None),  # missed Monday
    (dict(days_of_week=["monday"], run_at="08:00"), "2026-11-23T08:00:00+00:00",
     "2026-12-02T09:30:00+00:00", 60),                                   # a pending retry outranks catch-up
    (dict(interval=3600), "2026-12-02T08:59:00+00:00", "2026-12-02T08:00:00+00:00", None),  # retry due
])
def test_schedule_wait(task, last_run, retry_at, expected):
    config = task_config.TaskConfig(id="t", skill="s", **task)
    assert scheduler.schedule_wait(config, last_run, retry_at, _WED, 60, 300) == expected
