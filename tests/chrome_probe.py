"""Read the final measurement appended by a static Chrome layout probe."""
import html
import json
import re
import subprocess
import warnings


def _invalid_constant(value):
    raise ValueError(f'Invalid JSON constant {value}')


def run_probe(chrome, page, width, height, probe_id, *, virtual_time_ms=0):
    command = [
        chrome, '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-background-networking',
        '--no-first-run', '--no-default-browser-check', '--allow-file-access-from-files',
        f'--user-data-dir={page.parent / "browser"}', f'--window-size={width},{height}',
        *([f'--virtual-time-budget={virtual_time_ms}'] if virtual_time_ms else []),
        '--dump-dom', page.as_uri(),
    ]
    pattern = rf'<pre id="{re.escape(probe_id)}">([^<]*)</pre>'
    try:
        rendered = subprocess.run(command, capture_output=True, text=True, check=True, timeout=120)
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as failure:
        reason = 'timed out'
        if isinstance(failure, subprocess.CalledProcessError):
            diagnostic = 'Teardown watchdog expired; recording dump and terminating.'
            if failure.returncode != 2 or diagnostic not in (failure.stderr or '').splitlines():
                raise
            reason = 'exited 2 (teardown watchdog expired)'
        stdout = failure.stdout or ''
        try:
            if isinstance(stdout, bytes):
                stdout = stdout.decode('utf-8')
            match = re.search(pattern + r'\s*</body>\s*</html>\s*\Z', stdout)
            if not match:
                raise
            result = json.loads(html.unescape(match[1]), parse_constant=_invalid_constant)
        except ValueError as invalid:
            raise failure from invalid
        warnings.warn(f'Chrome {reason} after emitting the complete {probe_id} probe', RuntimeWarning, stacklevel=2)
        return result

    match = re.search(pattern, rendered.stdout)
    assert match, rendered.stderr[-2000:]
    return json.loads(html.unescape(match[1]), parse_constant=_invalid_constant)
