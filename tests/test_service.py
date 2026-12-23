"""Service manager commands must never reach the real login session."""
import json
import os
from pathlib import Path
import platform
import sys

import pytest

from roosta import cli, service


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / 'My workspace'
    (root / '.office').mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(service.webbrowser, 'open', lambda url: True)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(cli, 'CONFIG_FILE', tmp_path / 'config.json')
    cli.CONFIG_FILE.write_text(json.dumps({'workspace': str(root), 'port': 8372}))
    monkeypatch.setattr(platform, 'system', lambda: 'Darwin')
    monkeypatch.setattr(os, 'getuid', lambda: 500, raising=False)
    monkeypatch.setattr(cli, '_probe', lambda argv: False)
    monkeypatch.setattr(service, 'run', lambda *a, **kw: pytest.fail(str(a)))
    monkeypatch.setattr(service, 'busy', lambda port: False)
    monkeypatch.setattr(service, 'ready', lambda path, port: True)
    monkeypatch.setattr('builtins.input', lambda prompt: 'yes')
    return root


@pytest.mark.parametrize('answer', ['', 'n', 'other', None])
def test_confirmation_before_changes(home, monkeypatch, capsys, answer):
    def respond(prompt):
        if answer is None:
            raise EOFError
        return answer
    monkeypatch.setattr('builtins.input', respond)
    assert cli.main(['install']) == 1
    output = capsys.readouterr().out
    assert str(home) in output and '8372' in output
    assert not cli.launchd_path().exists()


def answers(monkeypatch, *responses):
    replies = iter(responses)
    monkeypatch.setattr('builtins.input', lambda prompt: next(replies))


@pytest.mark.parametrize('existing', [False, True])
def test_first_install_creates_workspace_and_opens_dashboard(home, monkeypatch, existing):
    cli.CONFIG_FILE.unlink()
    target = Path.home() / 'Roosta'
    if existing:
        target.mkdir()
    opened = []
    monkeypatch.setattr(service.webbrowser, 'open', opened.append)
    monkeypatch.setattr(service, 'run', lambda *cmd: None)
    assert cli.main(['install']) == 0
    assert (target / '.office/tasks.yaml').is_file()
    assert cli.default_workspace() == service.status()['workspace'] == str(target)
    assert opened == ['http://127.0.0.1:7667/assistant']


def test_change_folder_and_adopt(home, monkeypatch, capsys):
    target = home.parent / 'Old notes'
    target.mkdir()
    (target / 'AGENTS.md').write_text('keep me')
    answers(monkeypatch, 'c', 'Old notes', 'yes')
    monkeypatch.setattr(service, 'run', lambda *cmd: None)
    assert cli.main(['install']) == 0
    assert 'contains files' in capsys.readouterr().out
    assert (target / 'AGENTS.md').read_text() == 'keep me'
    assert (target / '.office/tasks.yaml').is_file()
    assert cli.default_workspace() == str(target)
    assert not cli.subprocess.check_output(['git', 'ls-files'], cwd=target)


def test_suggestion_priority(home, monkeypatch):
    other = home.parent / 'Other'
    (other / '.office').mkdir(parents=True)
    assert service.suggested_workspace(None) == home
    monkeypatch.chdir(other)
    assert service.suggested_workspace(None) == other
    assert service.suggested_workspace(str(home)) == home


def test_declining_adoption_keeps_folder_untouched(home, monkeypatch):
    other = home.parent / 'Other'
    other.mkdir()
    note = other / 'note.md'
    note.touch()
    answers(monkeypatch, 'n')
    assert cli.main(['install', '--workspace', str(other)]) == 1
    assert list(other.iterdir()) == [note]
    assert cli.default_workspace() == str(home)


def test_home_root_and_file_require_another_choice(home, monkeypatch):
    answers(monkeypatch, str(home.anchor), str(cli.CONFIG_FILE), '')
    assert cli.main(['install', '--workspace', '~']) == 1
    assert not (Path.home() / '.office').exists()


def test_failed_activation_preserves_saved_workspace(home, monkeypatch):
    other = home.parent / 'New'
    monkeypatch.setattr(service, 'run', lambda *cmd: None)
    monkeypatch.setattr(service, 'wait_for', lambda *args: False)
    monkeypatch.setattr(service.webbrowser, 'open', lambda url: pytest.fail(url))
    assert cli.main(['install', '--workspace', str(other)]) == 1
    assert cli.default_workspace() == str(home)


def test_conflict_does_not_write_or_kill_foreground(home, monkeypatch):
    monkeypatch.setattr(service, 'busy', lambda port: True)
    assert cli.main(['install']) == 1
    assert not cli.launchd_path().exists()


def test_mac_lifecycle(home, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(service, 'run', lambda *cmd: calls.append(cmd))
    assert cli.main(['install']) == 0
    path = cli.launchd_path()
    label = 'gui/500/dev.roosta.runner'
    assert calls == [('launchctl', 'enable', label), ('launchctl', 'bootstrap', 'gui/500', str(path))]
    monkeypatch.setattr(cli, '_probe', lambda argv: True)
    assert cli.main(['status']) == 0
    assert str(home / '.office/state/runner.log') in capsys.readouterr().out
    assert cli.main(['stop']) == 0
    assert calls[-1] == ('launchctl', 'bootout', label) and path.exists()
    monkeypatch.setattr(cli, '_probe', lambda argv: False)
    assert cli.main(['restart']) == 0
    assert calls[-1][1] == 'bootstrap'
    monkeypatch.setattr(cli, '_probe', lambda argv: True)
    assert cli.main(['install', '--port', '9999']) == 0
    assert calls[-3][1] == 'bootout'
    assert service.status()['port'] == 9999 and cli.default_port() == 8372
    assert cli.main(['uninstall']) == 0
    assert not path.exists() and (home / '.office').exists()


def test_linux_overrides_and_removal(home, monkeypatch):
    other = home.parent / 'alternate'
    (other / '.office').mkdir(parents=True)
    calls = []
    monkeypatch.setattr(platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(service, 'run', lambda *cmd: calls.append(cmd))
    assert cli.main(['install', '--workspace', str(other)]) == 0
    assert service.status()['workspace'] == str(other)
    assert calls[-1] == ('systemctl', '--user', 'enable', '--now', 'roosta.service')
    monkeypatch.setattr(cli, '_probe', lambda argv: True)
    assert cli.main(['uninstall']) == 0
    assert [cmd[2] for cmd in calls] == ['daemon-reload', 'enable', 'stop', 'disable', 'daemon-reload']
    assert not cli.systemd_path().exists()


def test_windows_logon_task(home, monkeypatch):
    monkeypatch.setattr(platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(sys, 'executable', str(home / 'python.exe'))
    (home / 'pythonw.exe').touch()
    actions = []
    def windows(action, **variables):
        if action == 'status':
            return json.dumps({'active': True, 'config': actions[0][1]['RUNNER_CONFIG']}) if actions else ''
        actions.append((action, variables))
    monkeypatch.setattr(service, 'windows', windows)
    assert cli.main(['install']) == 0
    assert actions[0][1]['RUNNER_EXE'].endswith('pythonw.exe')
    assert f'"{home}"' in actions[0][1]['RUNNER_ARGS']
    assert cli.main(['restart']) == 0
    assert cli.main(['uninstall']) == 0
    assert [a for a, _ in actions] == ['install', 'start', 'stop', 'start', 'stop', 'uninstall']


def test_ready_checks_the_actual_workspace(tmp_path, monkeypatch):
    from unittest.mock import Mock
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps({'service': 'roosta', 'workspace': str(tmp_path)}).encode()
    monkeypatch.setattr(service.http.client, 'HTTPConnection', lambda *a, **kw: connection)
    assert not service.ready(tmp_path / 'other', 8372)
    assert service.ready(tmp_path, 8372)
    connection.request.assert_called_with('GET', '/api/runner/identity')
    assert connection.close.call_count == 2


def test_manager_failure_is_not_reported_as_success(home, monkeypatch, capsys):
    def failed(*args):
        raise RuntimeError('manager unavailable')
    monkeypatch.setattr(service, 'run', failed)
    assert cli.main(['install']) == 1
    output = capsys.readouterr()
    assert 'manager unavailable' in output.err and 'is running' not in output.out


def test_verification_failure(home, monkeypatch, capsys):
    monkeypatch.setattr(service, 'run', lambda *cmd: None)
    monkeypatch.setattr(service, 'wait_for', lambda predicate, seconds: False)
    assert cli.main(['install']) == 1
    assert 'Could not verify' in capsys.readouterr().err
