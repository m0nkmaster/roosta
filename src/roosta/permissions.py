"""The `safe` worker permission policy that every AI runtime enforces.

`permissions.json` holds the shipped rules in Cursor syntax (`Read(glob)`, `Write(glob)`,
`Shell(command:args*)`, `Mcp(*:*keyword*)`). Cursor uses them as written, `claude_code`
translates them into Claude settings and a hook, and `pi_guard.mjs` evaluates them itself.
"""
from __future__ import annotations

import json
from pathlib import Path

from roosta import connectors, paths

POLICY_FILE = Path(__file__).resolve().parent / "permissions.json"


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
