from contextlib import nullcontext
import io
import json
import shlex
from unittest.mock import AsyncMock, Mock

import pytest

from roosta import worker_terminal


@pytest.mark.parametrize("argv", [
    ["sh", "-c", "npm install yaml"], ["pip", "install", "../private"],
    ["pip", "install", "--index-url"], ["npm", "install", "x; date"],
    ["npm", "install", "https://example.org/x"], {"command": "npm install yaml"},
])
def test_untrusted_package_proposal(argv):
    assert not worker_terminal.package_command(argv)


@pytest.mark.parametrize("answer,grant,expected", [
    ("", b"", b"cancel\n"), ("yes", b"", b"approve\n"),
    ("yes", b"run\n", b"approve\n7\n"),
])
def test_private_terminal_requires_both_approvals(tmp_path, monkeypatch, capsys, answer, grant, expected):
    request = dict(argv=["gh", "auth", "login"], purpose="Sign in for the issue reader", cwd=str(tmp_path))
    incoming = io.BytesIO(json.dumps(request).encode() + b"\n" + grant)
    outgoing = io.BytesIO()
    stream = Mock(readline=incoming.readline, write=outgoing.write)
    channel = Mock()
    channel.makefile.return_value = nullcontext(stream)
    def decide(_prompt):
        preview = capsys.readouterr().out
        assert request["purpose"] in preview and "gh auth login" in preview
        assert "Directory: " + request["cwd"] in preview
        return answer

    monkeypatch.setattr("builtins.input", decide)
    monkeypatch.chdir(tmp_path)
    run = Mock(return_value=Mock(returncode=7, stdout="login secret"))
    monkeypatch.setattr(worker_terminal.subprocess, "run", run)
    worker_terminal.terminal_session(channel, "ticket")
    assert outgoing.getvalue() == b"ticket\n" + expected
    if grant:
        run.assert_called_once_with(request["argv"])
    else:
        run.assert_not_called()


def test_terminal_round_trip_rechecks_the_proposal_at_approval(tmp_path, monkeypatch):
    import asyncio
    import socket

    monkeypatch.chdir(tmp_path)
    argv = ["msteams", "login"]
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(worker_terminal.subprocess, "run", run)
    monkeypatch.setattr("builtins.input", lambda prompt: "yes")

    async def review(current):
        runner, terminal = socket.socketpair()
        with terminal:
            result, _ = await asyncio.gather(
                worker_terminal.exchange(runner, "ticket", argv, "Connect Teams", tmp_path, AsyncMock(return_value=current)),
                asyncio.to_thread(worker_terminal.terminal_session, terminal, "ticket"),
            )
            return result

    assert asyncio.run(review(False)) is None
    run.assert_not_called()
    assert asyncio.run(review(True)) == 0
    run.assert_called_once_with(argv)


@pytest.mark.parametrize("retarget", [False, True])
def test_terminal_rechecks_directory_and_package_at_execution(tmp_path, monkeypatch, retarget):
    directory = tmp_path / "worker"
    directory.mkdir()
    if retarget:
        directory.rmdir()
        directory.symlink_to(tmp_path)
    else:
        (directory / "yaml").mkdir()
    request = dict(argv=["pip", "install", "yaml"], purpose="Read YAML", cwd=str(directory))
    stream = Mock(readline=io.BytesIO(json.dumps(request).encode() + b"\nrun\n").readline)
    channel = Mock()
    channel.makefile.return_value = nullcontext(stream)
    monkeypatch.setattr("builtins.input", lambda prompt: "yes")
    monkeypatch.chdir(tmp_path)
    run = Mock()
    monkeypatch.setattr(worker_terminal.subprocess, "run", run)
    worker_terminal.terminal_session(channel, "ticket")
    run.assert_not_called()
    stream.write.assert_called_with(b"127\n")


def test_mac_terminal_only_launches_the_quoted_helper(monkeypatch):
    import asyncio
    import shlex
    from unittest.mock import AsyncMock
    launch = AsyncMock()
    monkeypatch.setattr(worker_terminal.asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(worker_terminal.sys, "platform", "darwin")
    monkeypatch.setattr(worker_terminal.sys, "executable", "/Applications/Roosta App/roosta")
    monkeypatch.setattr(worker_terminal.sys, "frozen", True, raising=False)
    asyncio.run(worker_terminal.open_terminal("/tmp/roosta/review", "ticket"))
    args = launch.await_args.args
    assert args[:2] == ("/usr/bin/osascript", "-e")
    assert shlex.split(args[-1]) == [worker_terminal.sys.executable, "--worker-terminal", "/tmp/roosta/review", "ticket"]


@pytest.mark.parametrize("purpose", [None, " ", "two\nlines", "a" * 501])
def test_model_package_proposal_needs_explicit_printable_purpose(purpose):
    from roosta.scheduler import valid_purpose

    assert not valid_purpose(purpose)
    assert valid_purpose("Install the parser to read the report")


def test_python_module_install_requires_isolated_imports():
    assert worker_terminal.package_command(["python3", "-I", "-m", "pip", "install", "yaml"])
    assert not worker_terminal.package_command(["python3", "-m", "pip", "install", "yaml"])

def test_npm_preview_and_install_pin_the_nested_worker_directory(tmp_path, monkeypatch, capsys):
    (tmp_path / "package.json").write_text('{"name":"parent"}')
    directory = tmp_path / "nested worker"
    directory.mkdir()
    expected = ["npm", "--prefix", str(directory), "install", "yaml"]
    request = dict(argv=["npm", "install", "yaml"], purpose="Read YAML", cwd=str(directory))
    stream = Mock(readline=io.BytesIO(json.dumps(request).encode() + b"\nrun\n").readline)
    channel = Mock()
    channel.makefile.return_value = nullcontext(stream)

    def approve(prompt):
        assert shlex.split(capsys.readouterr().out.splitlines()[-1]) == expected
        return "yes"

    monkeypatch.setattr("builtins.input", approve)
    monkeypatch.chdir(tmp_path)
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(worker_terminal.subprocess, "run", run)
    worker_terminal.terminal_session(channel, "ticket")
    run.assert_called_once_with(expected)
