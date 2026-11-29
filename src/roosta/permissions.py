"""The worker permission policy that every AI runtime enforces.

`permissions.json` holds the shipped `safe` rules in Cursor syntax (`Read(glob)`, `Write(glob)`,
`Shell(command:args*)`, `Mcp(*:*keyword*)`). `for_run` resolves one run's whole policy: Cursor
uses its rules as written, `claude_code` translates them into Claude settings and a hook, and
`pi_guard.mjs` evaluates them itself, using `protected` and `readOnlyRoot` for path checks.
"""
from __future__ import annotations

import json
from pathlib import Path

from roosta import ai_connections, ai_runtime, connectors, paths

POLICY_FILE = Path(__file__).resolve().parent / "permissions.json"
PROFILES = ("safe", "unrestricted")


def shell_rule(prefix: str) -> str:
    """`msteams teams_send_message` -> `Shell(msteams:teams_send_message*)`."""
    command, _, rest = prefix.partition(" ")
    return f"Shell({command}:{rest}*)" if rest else f"Shell({command})"


def safe() -> dict:
    """The shipped policy plus each workspace connector's denied write commands."""
    policy = json.loads(POLICY_FILE.read_text())
    deny = list(policy["deny"])
    extra = [shell_rule(rule) for rule in connectors.shell_denials(paths.CONNECTORS_FILE)]
    return {"allow": list(policy["allow"]), "deny": deny + [rule for rule in extra if rule not in deny]}


def for_run(profile: str, workspace: str | Path) -> dict:
    """One run's policy: `allow`/`deny` rules plus `protected`, `unrestricted` and `readOnlyRoot`.

    Every profile denies the connection and managed-runtime roots, and writes to the installed
    package unless it resolves inside the workspace (an editable checkout).
    """
    if profile not in PROFILES:
        raise ValueError(f"unknown permission profile: {profile}")
    policy = safe() if profile == "safe" else {"allow": ["Read(**)", "Write(**)"], "deny": []}
    protected = [str(root.resolve()) for root in (ai_connections.CONNECTIONS_DIR, ai_runtime.RUNTIME_ROOT)]
    policy["deny"] += [f"{tool}({root}/**)" for root in protected for tool in ("Read", "Write")]
    policy.update(protected=protected, unrestricted=profile == "unrestricted")
    package = paths.APP_ROOT.resolve()
    if not package.is_relative_to(Path(workspace).resolve()):
        policy["deny"].append(f"Write({package}/**)")
        policy["readOnlyRoot"] = str(package)
    return policy
