import subprocess
from unittest.mock import Mock

import pytest

from chrome_probe import run_probe


DOM = '<html><body><pre id="layout-result">{"label":"café &amp; tea"}</pre>\n</body></html>\n'
EXPECTED = {'label': 'café & tea'}
WATCHDOG = 'Teardown watchdog expired; recording dump and terminating.'
DISPLAY_ERROR = 'CVDisplayLinkCreateWithCGDisplay failed CVReturn -6670'


def test_normal_completion(tmp_path, monkeypatch):
    run = Mock(return_value=subprocess.CompletedProcess([], 0, DOM, ''))
    monkeypatch.setattr(subprocess, 'run', run)
    assert run_probe('chrome', tmp_path / 'page.html', 650, 400, 'layout-result') == EXPECTED


def test_timeout_after_complete_dump(tmp_path, monkeypatch):
    timeout = subprocess.TimeoutExpired('chrome', 120, output=DOM.encode())
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=timeout))
    with pytest.warns(RuntimeWarning, match='complete layout-result'):
        assert run_probe('chrome', tmp_path / 'page.html', 650, 400, 'layout-result') == EXPECTED


@pytest.mark.parametrize('output', [
    DOM.split('</body>')[0],
    DOM + 'trailing bytes',
    DOM.replace('layout-result', 'layout-result-extra'),
    DOM.replace('{"label":', '{"label"'),
    DOM.replace('"café &amp; tea"', 'NaN'),
])
def test_timeout_without_valid_dump(tmp_path, monkeypatch, output):
    timeout = subprocess.TimeoutExpired('chrome', 120, output=output.encode())
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=timeout))
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        run_probe('chrome', tmp_path / 'page.html', 650, 400, 'layout-result')
    assert raised.value is timeout


def test_watchdog_after_complete_dump(tmp_path, monkeypatch):
    output = DOM.replace('<body>', '<body><pre id="layout-result">null</pre>')
    error = subprocess.CalledProcessError(2, 'chrome', output=output, stderr=f'{DISPLAY_ERROR}\n{WATCHDOG}\n')
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=error))
    with pytest.warns(RuntimeWarning, match=r'exited 2 \(teardown watchdog expired\).*complete layout-result'):
        assert run_probe('chrome', tmp_path / 'page.html', 650, 400, 'layout-result') == EXPECTED


@pytest.mark.parametrize(('returncode', 'stderr'), [
    (1, WATCHDOG), (2, DISPLAY_ERROR), (2, 'prefix ' + WATCHDOG),
])
def test_other_failures_with_complete_dump(tmp_path, monkeypatch, returncode, stderr):
    error = subprocess.CalledProcessError(returncode, 'chrome', output=DOM, stderr=stderr)
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=error))
    with pytest.raises(subprocess.CalledProcessError) as raised:
        run_probe('chrome', tmp_path / 'page.html', 650, 400, 'layout-result')
    assert raised.value is error


def test_watchdog_without_valid_final_result(tmp_path, monkeypatch):
    output = DOM + 'trailing data'
    error = subprocess.CalledProcessError(2, 'chrome', output=output, stderr=WATCHDOG)
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=error))
    with pytest.raises(subprocess.CalledProcessError) as raised:
        run_probe('chrome', tmp_path / 'page.html', 650, 400, 'layout-result')
    assert raised.value is error
