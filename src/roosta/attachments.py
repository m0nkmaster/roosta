"""Chat upload storage: sanitised names, size limits and validated lookups."""

from __future__ import annotations
import errno
import hashlib
import os
import re
import shutil
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

from roosta import paths

_upload_lock = Lock()

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_CHAT_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_MESSAGE_UPLOADS = 8
MAX_ITEM_ID = 520
UPLOAD_ID = re.compile(r"[0-9a-f]{12}")


def upload_dir(root: Path, item_id: str) -> Path:
    return Path(root) / hashlib.sha256(item_id.encode()).hexdigest()[:24]


def safe_name(raw) -> str:
    if not isinstance(raw, str) or not raw:
        return "file"
    name = re.split(r"[/\\]", raw)[-1]
    name = "".join(ch for ch in name if ch.isprintable())
    name = re.sub(r"[^A-Za-z0-9._ ()-]", "_", name).lstrip(".").strip()
    if len(name) > 100:
        suffix = Path(name).suffix[:20]
        name = name[:100 - len(suffix)] + suffix if suffix != name else name[:100]
    return name.strip() or "file"


def image_type(head: bytes) -> str:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return ""


@contextmanager
def pinned_upload_directory(directory, *, create=False):
    try:
        with paths.pinned_directory(directory, create=create) as fd:
            yield fd
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError("Invalid attachment directory.") from exc
        raise


def save(root: Path, item_id: str, name, data: bytes) -> dict:
    if not isinstance(item_id, str) or not item_id or len(item_id) > MAX_ITEM_ID:
        raise ValueError("Need a valid chat id.")
    if not data:
        raise ValueError("File is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("File exceeds the 20 MB upload limit.")
    directory = upload_dir(root, item_id)
    upload_id = uuid.uuid4().hex[:12]
    clean = safe_name(name)
    filename = f"{upload_id}-{clean}"
    with _upload_lock, pinned_upload_directory(directory, create=True) as parent:
        used = 0
        for entry in os.listdir(parent):
            info = os.stat(entry, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                used += info.st_size
        if used + len(data) > MAX_CHAT_UPLOAD_BYTES:
            raise ValueError("This chat has reached its 200 MB upload limit.")
        fd = os.open(filename, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
        except BaseException:
            os.unlink(filename, dir_fd=parent)
            raise
    return {"id": upload_id, "name": clean, "size": len(data), "image": bool(image_type(data[:16]))}


@contextmanager
def open_upload(root: Path, item_id: str, upload_id):
    if not isinstance(upload_id, str) or not UPLOAD_ID.fullmatch(upload_id):
        raise ValueError("Invalid attachment id.")
    directory = upload_dir(root, item_id)
    with pinned_upload_directory(directory) as parent:
        for name in os.listdir(parent):
            if not name.startswith(upload_id + "-"):
                continue
            if not stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                raise ValueError("Invalid attachment.")
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_UPLOAD_BYTES:
                    raise ValueError("Invalid attachment.")
                yield directory / name, stream, info
            return
    raise FileNotFoundError(upload_id)


def download(root, item_id, upload_id):
    with open_upload(root, item_id, upload_id) as (path, stream, _):
        data = stream.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise ValueError("Invalid attachment.")
        return path.name[len(upload_id) + 1:], data


def describe(root: Path, item_id: str, upload_ids) -> list[dict]:
    if not isinstance(upload_ids, list) or len(upload_ids) > MAX_MESSAGE_UPLOADS:
        raise ValueError(f"Attach up to {MAX_MESSAGE_UPLOADS} files per message.")
    files = []
    seen = []
    for upload_id in upload_ids:
        if upload_id in seen:
            continue
        seen.append(upload_id)
        with open_upload(root, item_id, upload_id) as (path, stream, info):
            files.append({"id": upload_id, "name": path.name[len(upload_id) + 1:], "size": info.st_size,
                          "image": bool(image_type(stream.read(16))), "path": str(path)})
    return files


def remove(root: Path, item_id: str) -> None:
    try:
        with pinned_upload_directory(root) as parent:
            shutil.rmtree(upload_dir(root, item_id).name, dir_fd=parent, ignore_errors=True)
    except (ValueError, FileNotFoundError):
        return
