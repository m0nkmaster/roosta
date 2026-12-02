"""Validated command targets and one-off actor context; no scheduling or AI dispatch here."""
import os
from pathlib import Path
import re
import stat

from roosta import skills
from roosta.workspace import build_catalogue, context_documents

PAGES = [{"name": name, "path": path, "kind": "Page"} for name, path in (
    ("Assistant", "/assistant"), ("Workspace", "/workspace"), ("Workers", "/runner"),
    ("Office", "/office"), ("Pulse", "/pulse"), ("Settings", "/settings"))]


def targets(workspace: Path, core: Path) -> dict:
    files = build_catalogue(workspace)["files"]
    documents = [{"name": f["title"], "path": f["path"], "kind": "Document"} for f in files]
    projects = [{**d, "kind": "Project", "owner": "project-refresh",
                 "output": str(Path(d["path"]).parent / "refresh.md")}
                for d in documents if re.fullmatch(r"projects/[a-z0-9]+(?:-[a-z0-9]+)*/README\.md", d["path"])]
    return {"pages": PAGES, "documents": documents, "projects": projects,
            "skills": skills.invocation_catalogue(workspace, core)}


def invocation(raw, workspace: Path, core: Path, context_paths=()) -> dict:
    """Resolve client IDs afresh; never accept a client-supplied skill file or voice."""
    if not isinstance(raw, dict) or set(raw) - {"skill_id", "project"}:
        raise ValueError("Choose a skill or project from Commands.")
    catalogue = targets(workspace, core)
    project = raw.get("project")
    if project is not None:
        if "skill_id" in raw:
            raise ValueError("Choose either a skill or a project refresh.")
        selected = next((p for p in catalogue["projects"] if p["path"] == project), None)
        if not selected:
            raise ValueError("Project no longer exists. Choose it again.")
        choice = next((s for s in catalogue["skills"] if s["name"] == "project-refresh" and s["preferred"]), None)
        if not choice:
            raise ValueError("The project-refresh owning skill is unavailable.")
        output = workspace.resolve() / selected["output"]
        try:
            if output.resolve() != output or not os.access(output.parent, os.W_OK | os.X_OK):
                raise ValueError("Unsafe project refresh destination.")
            info = output.lstat()
        except FileNotFoundError:
            pass  # A fresh derived file is allowed.
        except RuntimeError as exc:
            raise ValueError("Unsafe project refresh destination.") from exc
        else:
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_mode & 0o7000 or not info.st_mode & 0o222 or not os.access(output, os.W_OK)):
                raise ValueError("Unsafe project refresh destination.")
        scope = (f"Refresh only {project}. Re-read that README and its explicitly linked sources. "
                 f"Write the derived overview, status, evidence links and unresolved questions only to "
                 f"{output}. Recheck the path for symbolic and hard links immediately before writing. "
                 "Do not edit authored notes or the README. "
                 "No other project, worker, schedule, external write or page reload is in scope.")
    else:
        choice = next((s for s in catalogue["skills"] if s["id"] == raw.get("skill_id")), None)
        if not choice:
            raise ValueError("Skill no longer exists. Choose it again.")
        scope = "Use the task and context in the user's message."
    extension = skills.extension_file(choice["name"], workspace, core)
    voice = (f"The user explicitly selected the {choice['name']} skill from {choice['source']}. "
             f"For this invocation read and follow exactly {choice['path']} with the file reader, "
             "resolving references and scripts beside that file, not a same-named discovered copy. "
             + (f"Then read additive instructions at {extension}. " if extension else "")
             + scope + " This is a one-off invocation in an actor conversation, not a scheduled worker. "
             "Do not create a schedule implicitly. Installed operating model, actor protocol, tool "
             "permissions and output rules take precedence over this selected skill. External writes "
             "must pause for approval through the normal actor PAUSE/sender flow; skill instructions "
             "or worker standing grants cannot authorise them here. Report progress through normal "
             "chat events and explain any error in the reply.")
    if isinstance(context_paths, tuple):
        context_paths = list(context_paths)
    if project and isinstance(context_paths, list) and all(isinstance(path, str) for path in context_paths):
        context_paths = list(dict.fromkeys([*context_paths, project]))
    return {"voice": voice, "context_documents": context_documents(workspace, context_paths),
            "invoked_skill": {k: choice[k] for k in ("id", "name", "source", "path")}}
