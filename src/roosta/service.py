"""Interactive user-service lifecycle. Never activate a service from the running dashboard."""

import http.client
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time
import webbrowser

from roosta import cli


def run(*argv, **variables):
    result = subprocess.run(argv, capture_output=True, encoding='utf-8', errors='replace', timeout=30,
                            env={**os.environ, 'PATH': os.defpath, **variables})
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f'{argv[0]} exited with {result.returncode}')
    return result.stdout.strip()


# Scope both the task name and logon trigger to the current user. Pass paths as data, not script.
PS = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$user = [Security.Principal.WindowsIdentity]::GetCurrent()
$name = 'Roosta-' + $user.User.Value
$task = @{TaskName=$name; TaskPath='\'}
'''
TASK = {
    'status': r'''
$t = Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $name
if ($t) { @{active=($t.State -eq 'Running'); config=$t.Description} | ConvertTo-Json -Compress }
''',
    'install': '''
$action = New-ScheduledTaskAction -Execute $env:RUNNER_EXE -Argument $env:RUNNER_ARGS
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user.Name
$principal = New-ScheduledTaskPrincipal -UserId $user.Name -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask @task -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description $env:RUNNER_CONFIG -Force | Out-Null
''',
    'start': 'Start-ScheduledTask @task',
    'stop': 'Stop-ScheduledTask @task',
    'uninstall': 'Unregister-ScheduledTask @task -Confirm:$false',
}


def windows(action, **variables):
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    return run(str(shell), '-NoProfile', '-NonInteractive', '-Command', PS + TASK[action], **variables)


def status():
    if platform.system() != 'Windows':
        return cli.service_status(Path.cwd())
    raw = windows('status')
    if not raw:
        return {'supported': True, 'installed': False}
    task = json.loads(raw)
    config = json.loads(task['config'])
    return dict(supported=True, installed=True, active=task['active'], workspace=config['workspace'], port=config['port'])


def stop(info):
    if not info['active']:
        return
    system = platform.system()
    if system == 'Darwin':
        run('launchctl', 'bootout', f'gui/{os.getuid()}/{cli.LAUNCHD_LABEL}')
    elif system == 'Linux':
        run('systemctl', '--user', 'stop', 'roosta.service')
    else:
        windows('stop')


def remove(info):
    if platform.system() == 'Windows':
        windows('uninstall')
        return
    if platform.system() == 'Linux':
        run('systemctl', '--user', 'disable', 'roosta.service')
    Path(info['path']).unlink()
    if platform.system() == 'Linux':
        run('systemctl', '--user', 'daemon-reload')


def activate(workspace, port, install):
    system = platform.system()
    if system == 'Windows':
        if install:
            windows('install', RUNNER_EXE=str(Path(sys.executable).with_name('pythonw.exe')),
                    RUNNER_ARGS=subprocess.list2cmdline(['-I', '-m', 'roosta.service', str(workspace), str(port)]),
                    RUNNER_CONFIG=json.dumps({'workspace': str(workspace), 'port': port}))
        windows('start')
        return
    if install and cli.service_install(workspace, port):
        raise RuntimeError('Could not write the service definition.')
    if system == 'Darwin':
        domain = f'gui/{os.getuid()}'
        run('launchctl', 'enable', f'{domain}/{cli.LAUNCHD_LABEL}')
        run('launchctl', 'bootstrap', domain, str(cli.launchd_path()))
    else:
        run('systemctl', '--user', 'daemon-reload')
        run('systemctl', '--user', 'enable', '--now', 'roosta.service')


def ready(workspace, port):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        connection.request('GET', '/api/runner/identity')
        response = connection.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(16384))
        return isinstance(data, dict) and data.get('service') == 'roosta' and data.get('workspace') == str(workspace)
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def busy(port):
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(('127.0.0.1', port)) == 0


def wait_for(predicate, seconds):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


def logs(workspace):
    if platform.system() == 'Linux':
        return 'journalctl --user -u roosta.service'
    return str(workspace / '.office/state/runner.log')


def suggested_workspace(explicit):
    if explicit:
        return Path(explicit).expanduser().resolve()
    saved = cli.read_config().get('workspace')
    home = Path.home().resolve()
    for path in (Path.cwd(), Path(saved).expanduser() if saved else None):
        if path and path.resolve() != home and (path / '.office').is_dir():
            return path.resolve()
    return home / 'Roosta'


def choose_workspace(explicit, port):
    path = suggested_workspace(explicit)
    print('Install Roosta to run now and at login.')
    print('You can also run roosta install from inside an existing workspace.')
    while True:
        path = path.resolve()
        print(f'\n  Workspace: {path}\n  Port:      {port}')
        if path == Path.home().resolve() or path == path.parent:
            print('Choose a dedicated folder, not your home directory or a drive root.')
        elif path.exists() and not path.is_dir():
            print('That path is a file. Choose a folder instead.')
        elif (path / '.office').is_symlink() or ((path / '.office').exists() and not (path / '.office').is_dir()):
            print('The .office path must be a real directory.')
        else:
            if (path / '.office').is_dir():
                action = 'use'
                message = 'Use this existing workspace'
            elif path.exists() and any(path.iterdir()):
                action = 'adopt'
                print('This folder contains files. Setup adds Roosta files and updates .gitignore.\n'
                      'It keeps your documents and does not commit them.')
                message = 'Adopt this folder as a workspace'
            else:
                action = 'create'
                message = 'Create a new workspace here'
            answer = input(f'{message} and install? [y]es / [c]hange folder / [N]o: ').strip().lower()
            if answer in ('yes', 'y'):
                return path, action
            if answer not in ('c', 'change'):
                return None
        raw = input('Folder path (Enter to cancel): ').strip()
        if not raw:
            return None
        path = Path(raw).expanduser()


def manage(args):
    action = args.command
    info = status()
    if not info['supported']:
        raise RuntimeError('Background services are not supported on this platform.')
    if not info['installed'] and action != 'install':
        print('Background service not installed. Run roosta install to set it up.')
        return int(action == 'restart')
    if action == 'status':
        state = {True: 'active', False: 'stopped', None: 'unknown'}[info['active']]
        print(f"Background service: {state}\nWorkspace: {info['workspace']}\nPort: {info['port']}")
        if info['workspace']:
            print(f"Logs: {logs(Path(info['workspace']))}")
        return 0
    if info['installed'] and info['active'] is None:
        raise RuntimeError('Cannot check the user service manager.')
    if action in ('stop', 'uninstall'):
        stop(info)
        if action == 'uninstall':
            remove(info)
            print('Service removed. Your workspace is unchanged.')
        else:
            print('Service stopped until next login or roosta restart.')
        return 0

    install = action == 'install'
    if install:
        port = cli.default_port() if args.port is None else args.port
        if not 1 <= port <= 65535:
            raise RuntimeError('Choose a port between 1 and 65535.')
        selection = choose_workspace(args.workspace, port)
        if not selection:
            print('Cancelled.')
            return 1
        workspace, setup = selection
    else:
        if not info['workspace'] or not info['port']:
            raise RuntimeError('Invalid service definition. Run roosta install.')
        workspace, port = Path(info['workspace']), info['port']
        if not (workspace / '.office').is_dir() or not 1 <= port <= 65535:
            raise RuntimeError('Invalid workspace or port. Run roosta install.')
    if install and platform.system() == 'Windows' and not Path(sys.executable).with_name('pythonw.exe').is_file():
        raise RuntimeError('The background service requires pythonw.exe alongside Python.')
    replacing = info.get('active') and info['port'] == port
    conflict = f'Port {port} is in use. Stop the foreground runner (Ctrl+C) or choose another port.'
    if not replacing and busy(port):
        raise RuntimeError(conflict)
    if install and setup != 'use':
        if cli.init(workspace, adopt=setup == 'adopt', standalone=False):
            return 1
    if info['installed']:
        stop(info)
    if replacing and not wait_for(lambda: not busy(port), 8):
        raise RuntimeError(conflict)
    activate(workspace, port, install)
    if not wait_for(lambda: ready(workspace, port), 30):
        raise RuntimeError(f'Could not verify the runner for {workspace}. Check roosta status and {logs(workspace)}.')
    url = f'http://127.0.0.1:{port}/assistant'
    print(f'Roosta is running at {url}\nWorkspace: {workspace}')
    if install:
        cli.remember_workspace(workspace)
        try:
            webbrowser.open(url)
        except (OSError, webbrowser.Error):
            print('Open the dashboard using the link above.')
    return 0


def command(args):
    try:
        return manage(args)
    except (EOFError, KeyboardInterrupt):
        print('Cancelled.')
        return 1
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f'Roosta: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    # Task Scheduler uses pythonw so login never opens a console window.
    root = Path(sys.argv[1])
    log = root / '.office/state/runner.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout = sys.stderr = log.open('a', encoding='utf-8', buffering=1)
    sys.exit(cli.start(root, int(sys.argv[2])))
