"""Schedule unique graphs, commit on completion and restore input order."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import threading

from src.core.cpu_budget import positive, project_budget
from src.preparation.worker import Worker


def unwrap(result):
    if isinstance(result, Exception):
        raise result
    return result


def prepare_batch(converter, smiles, progress, force=False):
    from src.preparation.ligands import LigandConverter
    values = list(smiles)
    groups = {}
    results = [None] * len(values)
    real = isinstance(converter, LigandConverter)
    budget = project_budget(converter.project_root, preparation=True) if real else None
    slots = min(positive(converter.preparation_workers, "workers"), budget.total) if real else 1
    stop = threading.Event()
    workers = []
    counts = dict(new=0, cached=0, skipped=0, errors=0, timeouts=0, duplicates=0)

    def task(value):
        try:
            if not real:
                return converter.prepare_cached(value)
            state = converter._preparation_local
            if not hasattr(state, "worker"):
                state.worker = Worker(stop)
                workers.append(state.worker)
            return converter.prepare_cached(value, force=force)
        except Exception as error:
            return error

    def complete(indices, result):
        for offset, index in enumerate(indices):
            if isinstance(result, Exception):
                if not offset and getattr(result, "skipped", False):
                    counts["skipped"] += 1
                elif not offset:
                    counts["errors"] += 1
                    if getattr(result, "details", {}).get("category") == "timeout":
                        counts["timeouts"] += 1
            else:
                if offset:
                    result = dict(result, cache_hit=True, duplicate=True)
                if not offset:
                    counts["cached" if result.get("cache_hit") else "new"] += 1
            if offset:
                counts["duplicates"] += 1
            results[index] = result
            progress.advance()

    for index, value in enumerate(values):
        try:
            if real:
                from src.core.calculation_cache import molecule_identity
                converter._validated_molecule(value)
                key = molecule_identity(value)[1]
            else:
                key = index
            groups.setdefault(key, []).append(index)
        except ValueError:
            groups.setdefault(("invalid", str(value)), []).append(index)
        except Exception as error:
            complete([index], error)

    todo = iter(groups.values())
    pool = ThreadPoolExecutor(max_workers=slots)
    pending = {}
    try:
        while True:
            while len(pending) < slots:
                indices = next(todo, None)
                if indices is None:
                    break
                pending[pool.submit(task, values[indices[0]])] = indices
            if hasattr(progress, "preparation"):
                progress.preparation(counts, sum(w.active for w in workers))
            if not pending:
                break
            done, _ = wait(pending, timeout=.2, return_when=FIRST_COMPLETED)
            for future in done:
                complete(pending.pop(future), future.result())
    finally:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
        for worker in workers:
            worker.close()
    return results
