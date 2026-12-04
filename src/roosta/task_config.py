"""Worker configuration: the task data model, `.roosta/tasks.yaml` loading and in-place edits."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from roosta import ai_connections, ai_runtime, paths

log = logging.getLogger(__name__)


# Retired privilege keys: ignored with a warning, so an old file never grants anything.
OBSOLETE_PRIVILEGE_FIELDS = ("allow_git_push", "push_on_schedule")
_WARNED: set[tuple] = set()


@dataclass
class TaskConfig:
    id: str
    skill: str
    description: str = ""   # effective: custom_description, else the skill's own
    name: str = ""          # display name in the Skill runner; empty means the id
    nickname: str = ""      # what the Office calls this worker; empty means the id
    custom_description: str = ""  # tasks.yaml `description:` override
    interval: int = 1800
    dir: str = str(paths.WORKSPACE)
    connection: str = ""    # stable named connection id; empty follows the connected default
    model: str = ""         # model for that connection; empty or unsupported means its default
    run_at: str = ""          # HH:MM local time; run once per day at this time
    weekdays_only: bool = False  # skip Saturday and Sunday when True
    days_of_week: list[str] = field(default_factory=list)  # lowercase day names; empty means every day
    writer: bool = False      # rewrites workspace docs / auto-commits; serialised against other writers
    sensor: bool = False      # feeds the board; board health warns when it fails or goes stale
    unrestricted: bool = False  # standing approval for any action; nothing is off limits
    requires: list[str] = field(default_factory=list)  # connector ids that must be signed in
    precheck: str = ""  # cheap command; exit 1 means nothing changed, so skip the model run
    idle_timeout: float = 0   # override TASK_IDLE_TIMEOUT for this task (0 = default)
    max_timeout: float = 0    # override TASK_MAX_TIMEOUT for this task (0 = default)
    configured_dir: str = ""  # YAML path before resolving directory symlinks
    configured_connection: str | None = None  # original selection once bound at dispatch
    config_error: str = ""
    identity_revision: str = ""  # bound at dispatch, never read from tasks.yaml


@dataclass
class TaskState:
    id: str
    skill: str
    interval: int
    description: str = ""
    name: str = ""
    nickname: str = ""
    custom_description: str = ""
    connection: str = ""    # stable named connection id; empty follows the connected default
    model: str = ""
    run_at: str = ""
    weekdays_only: bool = False
    days_of_week: list[str] = field(default_factory=list)
    writer: bool = False
    unrestricted: bool = False
    sensor: bool = False
    requires: list[str] = field(default_factory=list)
    status: str = "idle"  # idle, running, success, error, auth-failed, blocked
    unblock: dict = field(default_factory=dict)
    command_needs_manual_run: bool = False
    command_result: str = ""
    last_run: str = ""
    last_duration: float = 0.0
    verified_at: str = ""  # most recent successful run or unchanged-input check
    last_completed_error: str = ""  # failed check retained until the next successful check
    last_failure_at: str = ""  # run that produced the last completed error
    legacy_failure_at: str = ""  # timestamp of a minute-based engineer failure card
    output_at: str = ""  # board precedence of the carried or newly produced output
    last_output: dict = field(default_factory=dict)
    run_count: int = 0
    last_error: str = ""
    config_error: str = ""
    retry_at: str = ""  # ISO time a run lost to the network/sleep is retried


# --- Config loading ---


def skill_files(skill: str, working_dir: str | Path) -> list[Path]:
    """Existing SKILL.md files for a skill, in the order the runner prefers them."""
    from roosta.skills import find_skill_files
    return find_skill_files(skill, working_dir, paths.WORKSPACE, paths.CORE_SKILLS_DIR)


def skill_description(skill: str, working_dir: str | Path) -> str:
    """Read a skill's description from the first matching SKILL.md."""
    from roosta.workspace import read_document
    try:
        files = skill_files(skill, working_dir)
    except (ValueError, OSError, RuntimeError):
        return ""
    for candidate in files:
        try:
            _, text, _ = read_document(candidate.parent.parent, f"{skill}/SKILL.md")
        except (ValueError, OSError):
            continue
        frontmatter = re.match(r"\A---\s*\n(.*?)\n---(?:\s*\n|$)", text, re.DOTALL)
        if not frontmatter:
            continue
        raw_metadata = frontmatter.group(1)
        try:
            metadata = yaml.safe_load(raw_metadata)
        except yaml.YAMLError:
            metadata = None
        description = metadata.get("description") if isinstance(metadata, dict) else None
        if isinstance(description, str):
            return " ".join(description.split())
        # Some existing skills have an unquoted colon in a one-line description,
        # which strict YAML rejects even though skill loaders accept it.
        fallback = re.search(r"^description:\s*(.+)$", raw_metadata, re.MULTILINE)
        if fallback and fallback.group(1).strip() not in {"|", ">", "|-", ">-"}:
            return " ".join(fallback.group(1).split())
    return ""


# The dashboard invokes these core skills itself; putting one on a schedule would be a mistake.
DASHBOARD_SKILLS = frozenset({"actor", "sender"})


def workspace_skills(workspace: Path) -> list[str]:
    """Names of the installed and workspace skills available to workers."""
    names: set[str] = set()
    for root in (workspace / ".agents" / "skills", workspace / ".claude" / "skills",
                 workspace / ".cursor" / "skills", paths.CORE_SKILLS_DIR,
                 workspace / ".roosta/skill-forks"):
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if (re.fullmatch(r"[A-Za-z0-9._-]{1,100}", entry.name) and not entry.name.startswith(".")
                    and (entry / "SKILL.md").is_file()):
                names.add(entry.name)
    return sorted(names, key=str.lower)


def unscheduled_skills(tasks) -> list[dict]:
    """Workspace skills no task runs, with their own descriptions, for the Workers page."""
    scheduled = {t.skill for t in tasks}
    return [{"skill": name, "description": skill_description(name, paths.WORKSPACE)}
            for name in workspace_skills(paths.WORKSPACE) if name not in scheduled and name not in DASHBOARD_SKILLS]


def connection_task_model(task: TaskConfig, connection: dict) -> str:
    """The model a connection-backed worker runs: its own field when valid for the provider, else the default."""
    provider = connection["provider"]
    candidate = task.model
    try:
        ai_connections.runtime(provider, candidate)
        # A model kept from another provider may pass the format check, so Pi providers need their own list.
        if provider in {"openai", "openrouter"} and candidate not in ai_runtime.model_catalog(provider):
            raise ValueError("Not offered by this provider")
        return candidate
    except (ValueError, OSError):
        return ai_connections.default_model(provider)


def task_engine(task: TaskConfig) -> str:
    """Which engine runs this task: the session store its transcript lands in."""
    try:
        return ai_connections.engine(ai_connections.get(task.connection)["provider"])
    except ValueError:
        return "connection"


EDITABLE_TASK_FIELDS = {
    "name", "nickname", "description", "model", "connection",
    "interval", "run_at", "weekdays_only", "days_of_week",
    "writer", "unrestricted",
}
TASK_SETTING_FLAGS = ("writer", "unrestricted")
DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
TASK_NAME_MAX = 60
TASK_NICKNAME_MAX = 24
TASK_DESCRIPTION_MAX = 500
TASK_INTERVAL_MIN = 60
TASK_INTERVAL_MAX = 30 * 86400


def _yaml_scalar(value) -> str:
    """One-line YAML for a tasks.yaml value; strings are quoted only when YAML
    would otherwise read them differently ("08:00" is a base-60 int unquoted)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_yaml_scalar(item) for item in value) + "]"
    text = str(value)
    if re.fullmatch(r"\d{1,2}:\d{2}", text):
        return json.dumps(text)  # house style: times always quoted, as YAML may read them as numbers
    try:
        bare_ok = (
            text == text.strip() and "#" not in text and "\n" not in text
            and yaml.safe_load(f"k: {text}") == {"k": text}
        )
    except yaml.YAMLError:
        bare_ok = False
    return text if bare_ok else json.dumps(text, ensure_ascii=False)


def _task_block(lines: list[str], task_id: str) -> tuple[int, int, str, yaml.MappingNode]:
    """Locate one block-list entry using YAML marks, keeping neighbouring comments."""
    source = "".join(lines)
    document = yaml.compose(source)
    if not isinstance(document, yaml.MappingNode):
        raise ValueError("expected a tasks mapping")
    sequences = [value for key, value in document.value if key.value == "tasks"]
    if len(sequences) != 1 or not isinstance(sequences[0], yaml.SequenceNode):
        raise ValueError("expected one tasks list")
    tasks = sequences[0]
    if tasks.flow_style:
        raise ValueError("editing requires a block-style tasks list")
    matches = [i for i, node in enumerate(tasks.value) if isinstance(node, yaml.MappingNode)
               and any(key.value == "id" and value.value == task_id for key, value in node.value)]
    if len(matches) != 1:
        raise ValueError("task not found or duplicate id in tasks.yaml")
    column = tasks.start_mark.column
    starts = [token.start_mark.line for token in yaml.scan(source)
              if isinstance(token, yaml.BlockEntryToken) and token.start_mark.column == column
              and tasks.start_mark.index <= token.start_mark.index < tasks.end_mark.index]
    if len(starts) != len(tasks.value):
        raise ValueError("unsupported task layout")
    index = matches[0]
    start = starts[index]
    end = starts[index + 1] if index + 1 < len(starts) else tasks.end_mark.line
    if tasks.end_mark.column and tasks.end_mark.index == len(source):
        end = len(lines)
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
        end -= 1
    return start, end, " " * column, tasks.value[index]


def remove_task(path: Path, task_id: str) -> dict:
    """Remove and return the actual schedule row, keeping other entries intact."""
    destination = Path(path)
    lines = destination.read_text().splitlines(keepends=True)
    expected = yaml.safe_load("".join(lines))
    start, end, indent, _ = _task_block(lines, task_id)
    removed, = (item for item in expected["tasks"] if item.get("id") == task_id)
    remaining = [item for item in expected["tasks"] if item is not removed]
    expected["tasks"] = remaining
    lines[start:end] = [] if remaining else [(indent or "  ") + "[]\n"]
    updated = "".join(lines)
    if yaml.safe_load(updated) != expected:
        raise ValueError("updated tasks.yaml did not validate")
    paths.write_atomic(destination, updated)
    return removed


def update_task_fields(
    path: Path, task_id: str, values: dict, remove: Iterable[str] = (),
) -> dict:
    """Set or remove top-level fields of one task, keeping every other line and comment.

    A field's trailing comment survives only while its value is unchanged, so an
    edited `interval: 3600  # 1 hour` does not keep a now-wrong note.
    """
    remove = set(remove) - set(values)
    unknown = (set(values) - EDITABLE_TASK_FIELDS) | (remove - EDITABLE_TASK_FIELDS)
    if unknown:
        raise ValueError(f"field not editable: {', '.join(sorted(unknown))}")
    destination = Path(path)
    lines = destination.read_text().splitlines(keepends=True)
    start, end, indent, node = _task_block(lines, task_id)
    if node.flow_style:
        raise ValueError("editing requires a block-style task")
    expected = yaml.safe_load("".join(lines))
    target = next(item for item in expected["tasks"] if item.get("id") == task_id)
    field_indent = " " * node.start_mark.column
    missing = [key for key in values if key not in target]
    if missing and not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    lines[end:end] = [f"{field_indent}{key}: {_yaml_scalar(values[key])}\n" for key in missing]
    # Edit bottom-up so YAML source marks stay valid, including keys on the dash line.
    for key, value in reversed(node.value):
        name = key.value
        if name not in remove and (name not in values or values[name] == target.get(name)):
            continue
        row = key.start_mark.line
        stop = value.end_mark.line
        if stop < len(lines) and lines[stop][:value.end_mark.column].strip():
            stop += 1
        if stop <= row or not start <= row < stop <= end:
            raise ValueError("unsupported YAML reference in task field")
        if name in remove:
            lines[row:stop] = [indent + "-\n"] if row == start else []
        else:
            prefix = lines[row][:key.start_mark.column]
            lines[row:stop] = [f"{prefix}{name}: {_yaml_scalar(values[name])}\n"]
    target.update(values)
    for name in remove:
        target.pop(name, None)
    updated = "".join(lines)
    if yaml.safe_load(updated) != expected:
        raise ValueError("updated tasks.yaml did not validate")
    paths.write_atomic(destination, updated)
    return target


def _one_line(value, limit: int, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")
    text = " ".join(value.split())
    if len(text) > limit:
        raise ValueError(f"{label} must be {limit} characters or fewer")
    return text


def task_settings_changes(body: dict) -> tuple[dict, set[str]]:
    """Validate a Skill runner settings form into tasks.yaml edits.

    Only keys present in the body change. Empty name, nickname or description
    remove the field, so the task falls back to its id or skill description.
    Harness and model are handled separately because they need the live engine.
    """
    values: dict = {}
    remove: set[str] = set()
    for key, limit in (("name", TASK_NAME_MAX), ("nickname", TASK_NICKNAME_MAX),
                       ("description", TASK_DESCRIPTION_MAX)):
        if key in body:
            text = _one_line(body[key] if body[key] is not None else "", limit, key)
            if text:
                values[key] = text
            else:
                remove.add(key)
    # Flags are written only when on, so an off flag leaves no line in tasks.yaml.
    for key in TASK_SETTING_FLAGS:
        if key in body:
            if not isinstance(body[key], bool):
                raise ValueError(f"{key} must be true or false")
            if body[key]:
                values[key] = True
            else:
                remove.add(key)
    schedule = body.get("schedule")
    if schedule is None:
        return values, remove
    if not isinstance(schedule, dict):
        raise ValueError("schedule must be an object")
    mode = schedule.get("mode")
    if mode == "interval":
        interval = schedule.get("interval")
        if isinstance(interval, bool) or not isinstance(interval, int) or not (
            TASK_INTERVAL_MIN <= interval <= TASK_INTERVAL_MAX
        ):
            raise ValueError("interval must be between 1 minute and 30 days")
        values["interval"] = interval
        remove.add("run_at")
    elif mode == "daily":
        run_at = str(schedule.get("run_at", ""))
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", run_at):
            raise ValueError("time must be HH:MM")
        values["run_at"] = run_at
    else:
        raise ValueError("schedule mode must be interval or daily")
    days = schedule.get("days", "every")
    if days == "every":
        remove |= {"weekdays_only", "days_of_week"}
    elif days == "weekdays":
        values["weekdays_only"] = True
        remove.add("days_of_week")
    elif days == "specific":
        picked = schedule.get("days_of_week")
        if not isinstance(picked, list) or not picked or any(day not in DAY_NAMES for day in picked):
            raise ValueError("choose at least one day")
        values["days_of_week"] = [day for day in DAY_NAMES if day in picked]
        remove.add("weekdays_only")
    else:
        raise ValueError("days must be every, weekdays or specific")
    return values, remove


def _task_flag(task: dict, key: str) -> bool:
    """Only a real YAML boolean switches a task flag on. A typo such as `true.` or
    a quoted "false" is truthy to bool(), which would silently grant privilege
    flags like `unrestricted`, so anything else fails closed with a warning."""
    value = task.get(key, False)
    if isinstance(value, bool):
        return value
    log.warning("Task %s: %s must be true or false, got %r - treating as false",
                task.get("id"), key, value)
    return False


def load_tasks(*, missing_ok: bool = True) -> list[TaskConfig]:
    tasks = read_task_list()
    if tasks is None and not missing_ok:
        raise ValueError("tasks.yaml must contain a list of tasks")
    return tasks or []


def read_task_list() -> list[TaskConfig] | None:
    """Distinguish an unavailable schedule from an explicitly empty one."""
    if not paths.TASKS_FILE.is_file():
        return None
    with open(paths.TASKS_FILE) as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return None
    tasks = []
    for t in data["tasks"]:
        if not isinstance(t, dict):
            return None
        if t.get("script"):
            log.warning("Task %s has a 'script:' key; script tasks are no longer supported", t.get("id"))
            continue
        if not isinstance(t.get("id"), str) or not t["id"]:
            return None
        tasks.append(parse_task(t))
    return tasks


def parse_task(t: dict) -> TaskConfig:
    """Parse an identified schedule row, retaining invalid settings as a worker error."""
    try:
        return _parse_task(t)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
        return TaskConfig(id=t["id"], skill=str(t.get("skill") or t["id"]),
                          config_error=f"Invalid worker settings: {exc}")


def _parse_task(t: dict) -> TaskConfig:
    configured_dir = t.get("dir", ".")
    working_dir = str((paths.WORKSPACE / Path(configured_dir).expanduser()).resolve())
    custom_description = str(t.get("description", "") or "").strip()
    connection = str(t.get("connection") or "")
    for key in OBSOLETE_PRIVILEGE_FIELDS:
        if t.get(key) and (t.get("id"), key) not in _WARNED:
            _WARNED.add((t.get("id"), key))
            log.warning("Task %s: %s is no longer supported and is ignored; set unrestricted: true "
                        "to give this worker standing approval", t.get("id"), key)
    if connection == "default":  # Read old files without keeping the sentinel alive.
        connection = ""
    return TaskConfig(
        id=t["id"],
        skill=t["skill"],
        description=custom_description or skill_description(t["skill"], working_dir),
        name=str(t.get("name", "") or "").strip(),
        nickname=str(t.get("nickname", "") or "").strip(),
        custom_description=custom_description,
        interval=t.get("interval", 1800),
        dir=working_dir,
        configured_dir=configured_dir,
        connection=connection,
        model=str(t.get("model") or ""),
        run_at=t.get("run_at", ""),
        weekdays_only=_task_flag(t, "weekdays_only"),
        days_of_week=[str(day).lower() for day in t.get("days_of_week", [])],
        writer=_task_flag(t, "writer"),
        sensor=_task_flag(t, "sensor"),
        unrestricted=_task_flag(t, "unrestricted"),
        requires=_task_requires(t),
        precheck=str(t.get("precheck", "") or "").strip(),
        idle_timeout=float(t.get("idle_timeout", 0) or 0),
        max_timeout=float(t.get("max_timeout", 0) or 0),
    )


def _task_requires(t: dict) -> list[str]:
    """Connector ids a task needs."""
    raw = t.get("requires") or []
    return [str(c).strip().lower() for c in (raw if isinstance(raw, list) else [raw]) if str(c).strip()]


def load_tasks_map() -> dict[str, TaskConfig]:
    return {t.id: t for t in load_tasks()}
