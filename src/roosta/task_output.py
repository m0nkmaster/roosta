"""Decode the final worker result envelope shared by runtime adapters."""
import json
import re


TASK_STATUS_ALIASES = {
    **dict.fromkeys(("success", "ok", "complete", "completed", "done", "succeeded"), "success"),
    # An honest partial pass is still incomplete, so it stays visible as a failure.
    **dict.fromkeys(("error", "failed", "failure", "partial", "incomplete"), "error"),
}


def parse_task_output(text: str) -> dict:
    """Extract JSON from <task-output> tags."""
    # The result block is last; earlier prose may quote the tag, so anchor on the final opener.
    start = text.rfind("<task-output>")
    match = re.compile(r"<task-output>(.*?)</task-output>", re.DOTALL).match(text, start) if start >= 0 else None
    if not match:
        return {"summary": text[:500], "status": "unknown", "details": ""}
    raw = match.group(1).strip()
    # Models sometimes drop or add a closing brace; recover the object rather than fail the run.
    for candidate in (raw, _close_json(raw)):
        try:
            parsed, end = json.JSONDecoder().raw_decode(candidate)
            if candidate[end:].strip() not in ("", "}"):
                continue
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {"summary": raw[:500], "status": "unknown", "details": ""}


def _close_json(raw: str) -> str:
    """Append the brackets a JSON document left open, ignoring brackets inside strings."""
    closers, in_string, escaped = [], False, False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            closers.append("}" if ch == "{" else "]")
        elif ch in "}]" and closers:
            closers.pop()
    return raw + "".join(reversed(closers))
