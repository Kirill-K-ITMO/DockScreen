"""Training process lease; the scientific worker and its provenance stay intact."""
import json
from pathlib import Path
import runpy
import sys

from filelock import FileLock


def main():
    request = Path(sys.argv[1]).resolve()
    # q/runtime/job/request.json: one execution lock covers all attempts in q.
    with FileLock(str(request.parents[2]/'.worker.lock'), timeout=0):
        gate = json.loads((request.parent/'startup.json').read_text(encoding='utf-8'))
        if gate != {'protocol':1, 'authorized':True}:
            raise RuntimeError('QSAR training startup was revoked during recovery; no fitting was performed')
        # Consume the one-start authorization while holding the execution lock.
        # Even a delayed duplicate launcher must not fit the same attempt twice.
        (request.parent/'startup.json').write_text(
            json.dumps({'protocol':1, 'authorized':False}), encoding='utf-8')
        runpy.run_path(str(Path(__file__).with_name('worker.py')), run_name='__main__')


if __name__ == '__main__':
    main()
