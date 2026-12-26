"""One serial chemistry interpreter per occupied batch slot. No database access."""
import ctypes
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time

from src.core.cpu_budget import child_environment


def windows_job(process):
    """Parent owns the sole handle. Closing it kills the entire worker tree."""
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    job = w.HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, BasicLimitInformation.LimitFlags
    info = ctypes.create_string_buffer(144 if ctypes.sizeof(w.HANDLE) == 8 else 112)
    w.DWORD.from_buffer(info, 16).value = 0x2000  # KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(job, 9, info, ctypes.sizeof(info))
            and kernel.AssignProcessToJobObject(job, w.HANDLE(process._handle))):
        error = ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle(job)
        raise error
    return lambda: kernel.CloseHandle(job)


def write_requests(stream, requests, messages):
    # A full stdin pipe (large graph or stalled child) must never block the timer.
    try:
        for request in iter(requests.get, None):
            stream.write(request)
            stream.flush()
    except (OSError, ValueError):
        messages.put(None)


def read_messages(stream, messages):
    try:
        for line in stream:
            if line.startswith("@dock "):
                messages.put(json.loads(line[6:]))
    finally:
        messages.put(None)


def stage_seconds(stage, complexity, remaining):
    """Reserve up to 12% for later work. Unused time rolls forward."""
    reserve = {"embedding_1": .12, "embedding_2": .08, "optimization_1": .06,
               "optimization_2": .03}.get(stage, 0)
    return remaining * (1 - reserve / (1 + complexity / 60))


class Worker:
    def __init__(self, stop):
        self.stop = stop
        self.process = None
        self.release = None
        self.active = False

    def start(self):
        self.messages = queue.Queue()
        self.requests = queue.Queue()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "src.preparation.worker", str(os.getpid())],
            cwd=Path(__file__).resolve().parents[2], env=child_environment(1),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", start_new_session=os.name != "nt",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if os.name == "nt":
            self.release = windows_job(self.process)
        threading.Thread(target=write_requests, args=(self.process.stdin, self.requests, self.messages),
                         daemon=True).start()
        threading.Thread(target=read_messages, args=(self.process.stdout, self.messages),
                         daemon=True).start()

    def close(self):
        proc, self.process = self.process, None
        if proc is None:
            return
        self.requests.put(None)
        if self.release:
            self.release()
            self.release = None
        elif os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        proc.wait()
        proc.stdin.close()
        proc.stdout.close()

    def run(self, spec, path, timeout):
        self.active = True
        started = time.monotonic()
        limit = deadline = started + timeout
        stage = "startup"
        history = []
        try:
            if self.stop.is_set():
                raise InterruptedError("Preparation cancelled")
            if self.process is None:
                self.start()
            self.requests.put(json.dumps([spec, str(path), timeout]) + "\n")
            while not self.stop.is_set():
                try:
                    left = limit - time.monotonic()
                    if left <= 0:
                        self.close()
                        elapsed = time.monotonic() - started
                        return dict(status="failed", stage=stage, elapsed=elapsed,
                                    category="timeout", stages=history, timeout=timeout,
                                    error=f"Preparation timeout at {stage} after {elapsed:.3f}s (limit {timeout}s)")
                    result = self.messages.get(timeout=min(.1, left))
                except queue.Empty:
                    continue
                if result is None:
                    raise ChildProcessError(f"Preparation worker exited ({self.process.poll()})")
                now = time.monotonic()
                if now >= limit:
                    continue
                if "begin" in result:
                    stage = result["begin"]
                    seconds = stage_seconds(stage, result["complexity"], deadline - now)
                    limit = min(deadline, now + seconds)
                    history.append(dict(stage=stage, offset=now-started, budget=seconds))
                    continue
                result.update(stage=stage, elapsed=now-started, stages=history, timeout=timeout)
                return result
            raise InterruptedError("Preparation cancelled")
        except BaseException:
            self.close()
            raise
        finally:
            self.active = False


def send(details):
    print("@dock " + json.dumps(details), flush=True)


def serve(parent):
    if sys.platform.startswith("linux"):
        # PR_SET_PDEATHSIG. Check for parent exit during interpreter startup.
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent:
            return
    from src.preparation.ligands import LigandConverter
    converter = LigandConverter.chemistry_only()
    def report(stage, size=0):
        converter.last_preparation_details["stage"] = stage
        send(dict(begin=stage, complexity=size))
    converter.report_stage = report
    for line in sys.stdin.buffer:
        spec, path, timeout = json.loads(line)
        converter.preparation_seed = spec["seed"]
        converter.optimization_iters = spec["max_iters"]
        converter.preparation_timeout = timeout
        method = (converter.smiles_to_pdbqt_meeko if spec["backend"] == "meeko"
                  else converter.smiles_to_pdbqt_obabel)
        method(spec["canonical_smiles"], spec["molecule_id"], Path(path))
        send(converter.last_preparation_details)


if __name__ == "__main__":
    serve(int(sys.argv[1]))
