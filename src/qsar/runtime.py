"""Persistent, isolated QSAR worker invocations using the existing process cleanup."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
from filelock import FileLock, Timeout

from src.core.calculation_cache import atomic_json
from src.admet.pipeline import _terminate_worker
from src.version import __version__
from src.qsar.data import MODELS
from src.qsar.catalogue import planned_trials, FEATURE_SETS
from src.core.torch_device import requested_device


def process_alive(pid):
    """Conservative process check: a reused PID also blocks recovery safely."""
    if type(pid) is not int or pid <= 0:
        raise ValueError('Invalid saved QSAR worker PID; cannot establish whether training stopped')
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
        if not handle:
            if ctypes.get_last_error() == 87: return False  # no such PID
            raise ValueError('Cannot establish whether the saved QSAR worker stopped; training remains blocked')
        try:
            result = kernel.WaitForSingleObject(handle, 0)
            if result == 0: return False
            if result == 258: return True
            raise ValueError('Cannot establish whether the saved QSAR worker stopped; training remains blocked')
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError as error:
        raise ValueError('Cannot establish whether the saved QSAR worker stopped; training remains blocked') from error
    return True


def recover_interrupted_workers(directory):
    """Called under .operation.lock before restarting an interrupted training."""
    # The worker holds this OS lock throughout fitting. Startup authorization
    # is also inspected/revoked under it, so a delayed orphan cannot start
    # fitting after recovery has authorized a replacement coordinator.
    try:
        with FileLock(str(Path(directory)/'.worker.lock'), timeout=0):
            _recover_interrupted_workers(directory)
    except Timeout as error:
        raise ValueError('QSAR training worker is still running; wait for it to stop before retrying or resuming') from error


def _recover_interrupted_workers(directory):
    interrupted = []
    for path in (Path(directory)/'runtime').glob('*/status.json'):
        status = json.loads(path.read_text(encoding='utf-8'))
        if status.get('status') != 'running': continue
        request = json.loads((path.parent/'request.json').read_text(encoding='utf-8'))
        if request.get('action') != 'train': continue
        if status.get('worker_lock_protocol') == 1:
            atomic_json(path.parent/'startup.json', {'protocol':1, 'authorized':False})
            interrupted.append((path, status))
            continue
        if status.get('process_start_pending') or 'worker_pid' not in status:
            raise ValueError('Interrupted QSAR worker has no confirmed process identity; cannot safely restart. Verify the old process has stopped before restoring this run.')
        if status['worker_pid'] is not None and process_alive(status['worker_pid']):
            raise ValueError('QSAR training worker is still running; wait for it to stop before retrying or resuming')
        interrupted.append((path, status))
    for path, status in interrupted:
        status.update(status='interrupted', finished_utc=datetime.now(timezone.utc).isoformat(),
                      error='Coordinator/worker stopped before completing the attempt; detected during recovery')
        atomic_json(path, status)


def invoke(root, directory, payload, *, python=None, timeout=0, progress=None):
    root, directory = Path(root), Path(directory)
    python = Path(python) if python else root/'.venv-qsar'/('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_absolute(): python = root/python
    if not python.is_file():
        raise RuntimeError('QSARtuna environment is unavailable. Run py -3.12 scripts/install.py --qsar; docking/ADMET remain available.')
    if type(timeout) not in (int, float) or not 0 <= timeout <= 86400:
        raise ValueError('QSAR timeout must be 0 (disabled) or up to 86400 seconds')
    payload = dict(payload)
    payload['torch_device'] = requested_device(root, payload.get('torch_device'))
    payload['dockscreen_version'] = __version__
    payload['runtime_options']={'timeout_seconds':timeout,'automatic_timeout':bool(timeout)}
    profile = root/'settings/qsartuna_environment.json'
    if not profile.is_file(): profile = Path(__file__).resolve().parents[2]/'settings/qsartuna_environment.json'
    payload['environment_profile'] = json.loads(profile.read_text(encoding='utf-8'))
    job = directory/'runtime'/uuid.uuid4().hex
    job.mkdir(parents=True)
    request, response = job/'request.json', job/'response.json'
    atomic_json(request, payload)
    status = {'status': 'running', 'started_utc': datetime.now(timezone.utc).isoformat(),'timeout_seconds':timeout,
              'worker_pid':None, 'process_start_pending':False,'requested_torch_device':payload['torch_device']}
    if payload.get('action') == 'train':
        atomic_json(job/'startup.json', {'protocol':1, 'authorized':True})
        status['worker_lock_protocol'] = 1
    atomic_json(job/'status.json', status)
    threads = payload.get('settings', {}).get('search', {}).get('threads', 1)
    env = dict(os.environ, OMP_NUM_THREADS=str(threads), MKL_NUM_THREADS=str(threads),
               OPENBLAS_NUM_THREADS=str(threads), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1',
               MPLCONFIGDIR=str(job/'matplotlib'), TOKENIZERS_PARALLELISM='false', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
               LOKY_MAX_CPU_COUNT=str(threads))
    worker = Path(__file__).with_name('runtime_worker.py' if payload.get('action') == 'train' else 'worker.py')
    last = None
    try:
        with (job/'worker.log').open('wb') as stream:
            status['process_start_pending'] = True
            atomic_json(job/'status.json', status)
            process = subprocess.Popen([str(python), '-B', str(worker), str(request), str(response)],
                stdout=stream, stderr=subprocess.STDOUT, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            try:
                status.update(worker_pid=getattr(process,'pid',None), process_start_pending=False)
                atomic_json(job/'status.json', status)
                started = time.monotonic()
                while process.poll() is None:
                    path = job/'progress.json'
                    try:
                        event=json.loads(path.read_text(encoding='utf-8')) if path.stat().st_size<=1024 else None
                    except (OSError,ValueError):event=None
                    if event is not None:
                        if (isinstance(event, dict) and event.get('phase') in ('loading','training','resuming','predicting')
                                and event != last):
                            safe = {k: event[k] for k in ('phase','model','feature','fold','completed','total') if k in event}
                            counts = [safe[k] for k in ('completed','total') if k in safe]
                            expected = planned_trials(payload['settings']) if payload['action']=='train' else payload.get('row_count',len(payload.get('smiles',[])))
                            measurable = safe['phase'] != 'loading'
                            valid_counts = (not measurable or (safe.get('total') == expected
                                            and type(safe.get('completed')) is int and 0 <= safe['completed'] <= expected))
                            valid_model = ('model' not in safe or safe['model'] in MODELS) and ('feature' not in safe or safe['feature'] in (*FEATURE_SETS,'Graph'))
                            if valid_counts and valid_model and all(type(n) is int and 0 <= n for n in counts):
                                if progress: progress(safe)
                                last = event
                    if timeout and time.monotonic()-started > timeout: raise TimeoutError(f'QSAR worker timed out after {timeout:g} seconds')
                    time.sleep(.1)
                process.wait()
            except BaseException:
                _terminate_worker(process)
                raise
        if response.is_file():
            if response.stat().st_size > 64*1024*1024: raise ValueError('QSAR response exceeds 64 MiB')
            result = json.loads(response.read_text(encoding='utf-8'))
        else: result = {}
        if isinstance(result,dict):
            device=result.get('provenance',{}).get('torch_device') or result.get('torch_device')
            if device is not None:status['torch_device']=device
        if process.returncode != 0 or 'error' in result or not result:
            detail = result.get('error', '')
            if not detail:
                with (job/'worker.log').open('rb') as stream:
                    stream.seek(max(0, (job/'worker.log').stat().st_size-4000))
                    detail = stream.read().decode('utf-8', errors='replace')
            raise RuntimeError(f'QSARtuna worker failed: {detail}. Log: {job / "worker.log"}')
        status.update(status='complete', finished_utc=datetime.now(timezone.utc).isoformat())
        atomic_json(job/'status.json', status)
        return result
    except BaseException as error:
        status.update(status='cancelled' if isinstance(error, KeyboardInterrupt) else 'failed', error=str(error))
        atomic_json(job/'status.json', status)
        raise
