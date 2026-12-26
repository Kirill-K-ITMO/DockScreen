import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.preparation.failures import InvalidStructure, PreparationFailure, LEGACY
from src.preparation.ligands import LigandConverter
from src.preparation.worker import Worker


def attempts(c):
    with sqlite3.connect(c.calculation_cache.database) as db:
        assert db.execute('pragma integrity_check').fetchone() == ('ok',)
        return db.execute('select status,error from attempts order by id').fetchall()


def test_timeout_modes_and_scientific_identity(tmp_path, monkeypatch):
    c = LigandConverter(tmp_path)
    calls = []

    def fail(self, spec, path, timeout):
        calls.append(timeout)
        return dict(status="failed", category="timeout", stage="embedding_1",
                    elapsed=timeout, timeout=timeout, error="embedding timeout")

    monkeypatch.setattr(Worker, 'run', fail)
    for mode, seconds, skipped in [('skip', 20, False), ('skip', 10, True),
                                    ('skip', 30, False), ('timeouts', 30, False),
                                    ('all', 30, False)]:
        c.retry_mode, c.preparation_timeout = mode, seconds
        with pytest.raises(PreparationFailure) as exc:
            c.prepare_cached('CCO')
        assert exc.value.skipped == skipped
    c.retry_mode = 'skip'
    c.preparation_seed += 1
    with pytest.raises(PreparationFailure):
        c.prepare_cached('OCC')
    assert calls == [20, 30, 30, 30, 30]
    assert len(attempts(c)) == 5


@pytest.mark.parametrize('message', LEGACY)
def test_legacy_journal_exact_only(tmp_path, message, monkeypatch):
    c = LigandConverter(tmp_path)
    cache = c.calculation_cache
    key = cache.key_for('preparation', c.preparation_spec('CCO'))
    with sqlite3.connect(cache.database) as db:
        db.execute("insert into attempts(key,kind,status,error) values (?,'preparation','failed',?)", (key,message))
    c.retry_mode = 'timeouts'
    with pytest.raises(PreparationFailure, match="Skipped previous"):
        c.prepare_cached('OCC')
    assert len(attempts(c)) == 1
    c.retry_mode = 'all'
    def unavailable(*args):
        raise OSError('disk unavailable')
    monkeypatch.setattr(Worker, 'run', unavailable)
    for mode in ('all','skip'):
        c.retry_mode = mode
        with pytest.raises(OSError):
            c.prepare_cached('CCO')
    assert len(attempts(c)) == 3


def test_invalid_and_clear(tmp_path):
    c = LigandConverter(tmp_path)
    for skip in [False, True]:
        with pytest.raises(InvalidStructure) as exc:
            c.prepare_cached('CC.CC')
        assert exc.value.skipped == skip
    c.calculation_cache.clear("preparation")
    with pytest.raises(InvalidStructure) as exc:
        c.prepare_cached('CC.CC')
    assert not exc.value.skipped


def test_interruption_crash_and_resume(tmp_path, monkeypatch):
    c = LigandConverter(tmp_path)
    with monkeypatch.context() as patch:
        for error in (KeyboardInterrupt(), ChildProcessError("worker died")):
            def stop(*args):
                raise error
            patch.setattr(Worker, 'run', stop)
            with pytest.raises(type(error)):
                c.prepare_cached("CCO")
    assert c.prepare_cached("CCO")["cache_hit"] is False
    c.preparation_timeout = 1
    assert c.prepare_cached("OCC")["cache_hit"]
    journal = attempts(c)
    assert [s for s,_ in journal] == ['interrupted','failed','success']
    assert json.loads(journal[1][1])['preparation_v1']['category'] == 'crash'


def test_shared_database_and_worker_cleanup(tmp_path):
    a, b = LigandConverter(tmp_path), LigandConverter(tmp_path)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(c.prepare_cached, s) for c,s in [(a,'CCO'),(b,'OCC')]]
        records = [f.result() for f in futures]
    assert records[0]['artifact_sha'] == records[1]['artifact_sha']
    assert sum(r['cache_hit'] for r in records) == 1
    assert attempts(a) == [('success',None)]
    stop = threading.Event()
    worker = Worker(stop)
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(worker.run, a.preparation_spec('CCN'), tmp_path/'unused', 60)
        until = time.monotonic() + 10
        while worker.process is None and time.monotonic() < until:
            time.sleep(.005)
        process = worker.process
        stop.set()
        with pytest.raises(InterruptedError):
            job.result(timeout=10)
        assert process.poll() is not None
