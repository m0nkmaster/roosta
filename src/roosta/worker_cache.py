"""Worker cache operations relative to a pinned, symlink-free directory."""
from contextlib import ExitStack, contextmanager, suppress
import json
import os
from pathlib import Path
import stat
import uuid


@contextmanager
def directory(path, parent=None):
    if parent is not None:
        yield parent
        return
    path = path.absolute()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = os.open(path.anchor, flags)
        stack.callback(os.close, parent)
        for part in path.parts[1:]:
            if part == "..":
                raise ValueError("Invalid worker cache directory")
            try:
                child = os.open(part, flags, dir_fd=parent)
            except FileNotFoundError:
                with suppress(FileExistsError):
                    os.mkdir(part, dir_fd=parent)
                child = os.open(part, flags, dir_fd=parent)
            stack.callback(os.close, child)
            parent = child
        yield parent


def filename(task_id, suffix):
    name = task_id + suffix
    if Path(name).name != name or "\0" in name:
        raise ValueError("Invalid worker cache filename")
    return name


def check_depth(value, depth=0):
    # Some JSON decoders accept deeper trees than asdict and the indented encoder can traverse.
    if isinstance(value, (dict, list)):
        if depth >= 128:
            raise ValueError("Worker cache JSON is too deeply nested")
        for child in value.values() if isinstance(value, dict) else value:
            check_depth(child, depth + 1)


def read(parent, task_id):
    name = filename(task_id, ".json")
    if not stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
        raise ValueError("Invalid worker cache file")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Invalid worker cache file")
        with os.fdopen(fd, encoding="utf-8", closefd=False) as stream:
            data = json.load(stream)
    except RecursionError as exc:
        raise ValueError("Worker cache JSON is too deeply nested") from exc
    finally:
        os.close(fd)
    check_depth(data)
    offer = data.get("unblock", {}) if isinstance(data, dict) else None
    if (not isinstance(offer, dict) or not isinstance(offer.get("granted", False), bool)
            or not isinstance(data.get("command_needs_manual_run", False), bool)):
        raise ValueError("Invalid worker command cache")
    return data


def write(parent, name, text):
    temporary = f".{uuid.uuid4().hex}.tmp"
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=parent)
        raise


def has_marker(parent, task_id):
    try:
        os.stat(filename(task_id, ".revoke"), dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def mark(parent, task_id):
    if not has_marker(parent, task_id):
        write(parent, filename(task_id, ".revoke"), "")


def clear_marker(parent, task_id):
    with suppress(FileNotFoundError):
        os.unlink(filename(task_id, ".revoke"), dir_fd=parent)


def revoke(parent, task_id, data):
    offer = data.get("unblock", {})
    if offer and not offer.get("granted"):
        data.update(unblock={}, command_result="")
        write(parent, filename(task_id, ".json"), json.dumps(data, indent=2))
    clear_marker(parent, task_id)
