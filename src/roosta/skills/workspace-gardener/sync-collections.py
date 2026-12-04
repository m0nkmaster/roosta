#!/usr/bin/env python3
"""workspace-gardener helper: keep Workspace collection indexes in step with
their frontmatter membership rules.

A collection overview linked from WORKSPACE.md may declare, in its frontmatter:

    collect_tag: ai                       # visible docs tagged `ai` become members
    collect_path: projects/*/README.md    # and/or a glob from the workspace root
    collect_order: newest-first           # optional: newest-first | alphabetical
    exclude: [../notes/old.md]            # optional; paths relative to the index

The helper only ever ADDS list items. It never removes, reorders or rewrites
existing entries, headings or prose, so curated lists survive. To keep a page
out, add its path to `exclude` (deleting the line alone lets the next run re-add
it). Links whose target no longer exists are reported, never removed.

Usage (from the workspace root):
  sync-collections.py            # dry run: print what would change
  sync-collections.py --write    # apply
  sync-collections.py --json     # machine-readable report

Run through `roosta sync-collections` with the installed workspace parser.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote

from roosta.document_editor import edit_document
from roosta.workspace import EXCLUDED, metadata, navigation_text, strip_frontmatter, text_values

LINK_RE = re.compile(r"\[[^\]]*\]\((<[^>]+>|[^)\s]+)[^)]*\)")
ITEM_RE = re.compile(r"^(?:[-*+]|\d+\.)[ \t]+\[")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def glob_match(rel: str, pattern: str) -> bool:
    """Workspace-root glob where `*` stays inside one folder and `**/` spans any depth."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.fullmatch(out, rel) is not None


def title_of(path: Path, text: str) -> str:
    t = metadata(text).get("title")
    if isinstance(t, str) and t:
        return t
    m = re.search(r"^#\s+(.+)$", text, re.M)
    return m.group(1).strip() if m else path.stem.replace("-", " ").title()


def visible(root: Path, path: Path) -> bool:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    return (path.suffix.lower() == ".md" and path.is_file() and path.resolve() == path
            and all(p.lower() not in EXCLUDED and not p.startswith(".") for p in rel.parts))


def markdown_files(root: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in EXCLUDED and not d.startswith(".")]
        out.extend(Path(dirpath) / n for n in filenames if n.lower().endswith(".md"))
    return sorted(p for p in out if visible(root, p))


def link_target(index: Path, line: str) -> Path | None:
    m = LINK_RE.search(line)
    if not m:
        return None
    dest = unquote(m.group(1).strip("<>").split("#", 1)[0])
    if not dest or dest.startswith("/") or re.match(r"^[a-z][a-z0-9+.-]*:", dest, re.I):
        return None
    return Path(os.path.normpath(index.parent / dest))


def collections(root: Path) -> list[Path]:
    ws = root / "WORKSPACE.md"
    if not visible(root, ws):
        return []
    seen, out = set(), []
    for line in navigation_text(strip_frontmatter(ws.read_text(encoding="utf-8"))).splitlines():
        if ITEM_RE.match(line):
            target = link_target(ws, line)
            if target and target not in seen and visible(root, target):
                seen.add(target)
                out.append(target)
    return out


def sync(root: Path, index: Path, docs: list[Path], write: bool) -> dict | None:
    relative = index.relative_to(root).as_posix()
    text = index.read_text(encoding="utf-8")
    fm = metadata(text)
    if write:
        if not any(text_values(fm.get(key)) for key in ("collect_tag", "collect_path")):
            return None
        snapshot = edit_document(root, relative)
        text = snapshot["content"]
        fm = metadata(text)
    tags = text_values(fm.get("collect_tag"))
    globs = text_values(fm.get("collect_path"))
    if not tags and not globs:
        return None
    order = fm.get("collect_order") if isinstance(fm.get("collect_order"), str) else ""
    excluded = {Path(os.path.normpath(index.parent / e)) for e in text_values(fm.get("exclude"))}
    lines = text.splitlines()
    linked, rows, missing = set(), [], []
    body = strip_frontmatter(text)
    first_line = text.count("\n", 0, len(text) - len(body))
    for i, line in enumerate(navigation_text(body).splitlines(), start=first_line):
        if not ITEM_RE.match(line):
            continue
        rows.append(i)
        target = link_target(index, line)
        if target:
            linked.add(target)
            if not target.exists():
                missing.append(line.strip())

    def wanted(doc: Path) -> bool:
        rel = doc.relative_to(root).as_posix()
        if any(glob_match(rel, g) for g in globs):
            return True
        texts = doc.read_text(encoding="utf-8", errors="replace")
        return bool(set(tags) & set(text_values(metadata(texts).get("tags"))))

    new = [d for d in docs if d != index and d not in linked and d not in excluded and wanted(d)]
    added = []
    for doc in new:
        title = title_of(doc, doc.read_text(encoding="utf-8", errors="replace"))
        rel = os.path.relpath(doc, index.parent).replace(os.sep, "/").replace(" ", "%20")
        entry = f"- [{title}]({rel})"
        added.append(entry)
        if not rows:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(entry)
            rows.append(len(lines) - 1)
            continue
        pos = rows[-1] + 1
        for r in rows:
            if order == "alphabetical":
                m = re.match(r"^(?:[-*+]|\d+\.)[ \t]+\[([^\]]*)\]", lines[r])
                if m and m.group(1).lower() > title.lower():
                    pos = r
                    break
            elif order == "newest-first":
                other = link_target(index, lines[r])
                if other and DATE_RE.match(other.name) and other.name < doc.name:
                    pos = r
                    break
        lines.insert(pos, entry)
        rows = sorted([r + 1 if r >= pos else r for r in rows] + [pos])
    if added and write:
        newline = "\r\n" if "\r\n" in text else "\n"
        edit_document(root, relative, snapshot["revision"], (newline.join(lines) + newline).encode())
    if not added and not missing:
        return None
    return {"index": index.relative_to(root).as_posix(), "added": added, "missing": missing}


def main(*, write: bool, as_json: bool) -> int:
    root = Path.cwd().resolve()
    docs = markdown_files(root)
    report = [r for i in collections(root) if (r := sync(root, i, docs, write))]
    if as_json:
        print(json.dumps({"written": write, "collections": report}, indent=2))
    elif not report:
        print("collections in sync")
    else:
        for r in report:
            print(r["index"])
            print("".join(f"  add: {a}\n" for a in r["added"]), end="")
            print("".join(f"  missing target: {m}\n" for m in r["missing"]), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(write="--write" in sys.argv[1:], as_json="--json" in sys.argv[1:]))
