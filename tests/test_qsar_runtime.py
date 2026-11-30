"""Worker lifecycle and optional installer checks without importing QSARtuna."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.qsar import runtime

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('interruption,expected', [('timeout','failed'), ('cancel','cancelled')])
def test_worker_interrupt_terminates_process_and_preserves_audit(tmp_path, monkeypatch, interruption, expected):
    interpreter = tmp_path/'python.exe'
    interpreter.write_bytes(b'not executed')
    terminated = []
    process = SimpleNamespace(poll=lambda: None)
    captured = {}
    def launch(*args, **kwargs):
        captured.update(kwargs)
        return process
    monkeypatch.setattr(runtime.subprocess,'Popen',launch)
    monkeypatch.setattr(runtime,'_terminate_worker',lambda p: terminated.append(p))
    ticks = iter([0,2])
    monkeypatch.setattr(runtime.time,'monotonic',lambda: next(ticks))
    if interruption == 'cancel':
        def cancel(): raise KeyboardInterrupt()
        monkeypatch.setattr(runtime.time,'monotonic',cancel)
    with pytest.raises(TimeoutError if interruption=='timeout' else KeyboardInterrupt):
        runtime.invoke(tmp_path,tmp_path/'qsar',{'action':'predict','smiles':['CCO']},python=interpreter,timeout=1)
    job, = (tmp_path/'qsar/runtime').iterdir()
    assert json.loads((job/'status.json').read_text(encoding='utf-8'))['status'] == expected
    assert (job/'request.json').exists() and (job/'worker.log').exists()
    assert terminated == [process]
    assert captured['env']['LOKY_MAX_CPU_COUNT'] == '1'
    assert captured['env']['HF_HUB_OFFLINE'] == '1'


def installer():
    spec = importlib.util.spec_from_file_location('qsar_installer_test', ROOT/'scripts/install_qsar.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_qsar_install_dry_run_never_installs_or_creates_environment(monkeypatch):
    install = installer()
    def prohibited(*args, **kwargs): raise AssertionError('dry run performed a mutation')
    monkeypatch.setattr(install,'command',prohibited)
    monkeypatch.setattr(install.subprocess,'check_output',prohibited)
    monkeypatch.setattr(install.venv,'EnvBuilder',prohibited)
    assert install.main(['--dry-run']) == 0


def test_qsar_install_rejects_shared_environment_before_commands(monkeypatch):
    install = installer()
    def shared(*args): raise ValueError('shared environment')
    def prohibited(*args, **kwargs): raise AssertionError('shared environment touched')
    monkeypatch.setattr(install,'assert_local_environment',shared)
    monkeypatch.setattr(install,'command',prohibited)
    assert install.main([]) == 1
