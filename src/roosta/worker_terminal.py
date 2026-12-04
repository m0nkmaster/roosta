"""One private conversation between the runner and a user's interactive terminal."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile


def package_command(argv):
    """Only registry package names, never model-selected flags, paths, URLs or scripts."""
    if not isinstance(argv, list) or not argv or not all(isinstance(s, str) for s in argv):
        return False
    if len(argv[-1]) > 214:
        return False
    if argv[:-1] == ["npm", "install"]:
        return bool(re.fullmatch(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", argv[-1]))
    return (argv[:-1] in (["pip", "install"], ["python3", "-I", "-m", "pip", "install"])
            and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", argv[-1])))


def terminal_session(channel, ticket):
    """Only the human at the terminal can approve. The runner receives no CLI output."""
    with channel.makefile("rwb", buffering=0) as stream:
        stream.write(ticket.encode() + b"\n")
        request = json.loads(stream.readline())
        proposed = request["argv"]
        argv = (["npm", "--prefix", request["cwd"], *proposed[1:]]
                if proposed[:2] == ["npm", "install"] else proposed)
        print(request["purpose"], "Directory: " + request["cwd"], shlex.join(argv), sep="\n")
        if input("Run this command? Type yes to approve, or press Enter to cancel: ") != "yes":
            stream.write(b"cancel\n")
            return
        stream.write(b"approve\n")
        if stream.readline() != b"run\n":
            print("This proposal is no longer current.")
            return
        try:
            os.chdir(request["cwd"])
            if str(Path.cwd()) != request["cwd"]:
                raise OSError("Working directory changed")
            if package_command(proposed) and os.path.lexists(argv[-1]):
                raise OSError("A local path shadows the registry package")
            code = subprocess.run(argv).returncode
        except OSError:
            print("Could not start the command.")
            code = 127
        stream.write(f"{code}\n".encode())
        print(f"Command finished with exit code {code}.")


async def open_terminal(address, ticket):
    helper = ([sys.executable, "--worker-terminal"] if getattr(sys, "frozen", False)
              else [sys.executable, "-I", str(Path(__file__).resolve())])
    helper.extend([address, ticket])
    if sys.platform == "darwin":
        script = ('on run argv\ntell application "Terminal"\nactivate\n'
                  'do script (item 1 of argv)\nend tell\nend run')
        command = ["/usr/bin/osascript", "-e", script, shlex.join(helper)]
    elif shutil.which("x-terminal-emulator"):
        command = ["x-terminal-emulator", "-e", *helper]
    else:
        raise OSError("No supported terminal")
    return await asyncio.create_subprocess_exec(*command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def exchange(peer, ticket, argv, purpose, cwd, current):
    reader, writer = await asyncio.open_connection(sock=peer)
    try:
        greeting = await asyncio.wait_for(reader.readline(), 5)
        if not secrets.compare_digest(greeting, ticket.encode() + b"\n"):
            raise OSError("Unrecognised terminal review")
        writer.write(json.dumps(dict(argv=argv, purpose=purpose, cwd=str(cwd))).encode() + b"\n")
        decision = await reader.readline()
        if decision == b"cancel\n":
            return None
        if decision != b"approve\n":
            raise OSError("Terminal disconnected")
        if not await current():
            return None
        writer.write(b"run\n")
        result = await reader.readline()
        if not re.fullmatch(rb"-?[0-9]{1,3}\n", result):
            raise OSError("No command result")
        return int(result)
    finally:
        writer.close()
        await writer.wait_closed()


class TerminalUnavailable(OSError):
    """The terminal helper never connected to receive the proposal."""


async def review(argv, purpose, cwd, current):
    # A private directory keeps other local users off the socket and the short path fits macOS.
    with tempfile.TemporaryDirectory(prefix="roosta-", dir="/tmp") as directory, socket.socket(socket.AF_UNIX) as server:
        address = str(Path(directory) / "review")
        server.bind(address)
        server.listen(1)
        server.setblocking(False)
        ticket = secrets.token_urlsafe(32)
        proc = None
        try:
            try:
                proc = await open_terminal(address, ticket)
                peer, _ = await asyncio.wait_for(asyncio.get_running_loop().sock_accept(server), 30)
            except OSError as exc:
                raise TerminalUnavailable from exc
            return await exchange(peer, ticket, argv, purpose, cwd, current)
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
            if proc is not None:
                await proc.wait()


def main(address, ticket):
    if not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
        return 1
    try:
        with socket.socket(socket.AF_UNIX) as channel:
            channel.connect(address)
            terminal_session(channel, ticket)
    except (OSError, EOFError, KeyboardInterrupt, ValueError):
        print("Terminal review ended.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
