"""Reusable preparation failures are a conservative subset of the attempt journal."""
import json
import subprocess

LEGACY = {
    "3D embedding failed after two ETKDGv3 attempts": "embedding",
    "UFF did not converge within the permitted optimization attempts": "optimization",
    "UFF parameters are unavailable for this ligand": "optimization",
}
MODES = ("skip", "timeouts", "all")
FINAL = {"embedding", "optimization", "backend", "invalid", "timeout"}


class PreparationFailure(RuntimeError):
    def __init__(self, details, skipped=False):
        self.details = details
        self.skipped = skipped
        message = details["error"]
        super().__init__(f"Skipped previous {details['category']}: {message}" if skipped else message)


class InvalidStructure(PreparationFailure, ValueError):
    pass


def check_previous(row, mode, timeout):
    if not row or mode == "all" or row[0] != "failed":
        return
    error = row[1]
    if error in LEGACY:
        details = dict(category=LEGACY[error], error=error, legacy=True)
    else:
        try:
            details = json.loads(error)["preparation_v1"]
        except (ValueError, KeyError, TypeError):
            return
        if not isinstance(details, dict) or not isinstance(details.get("error"), str):
            return
    category = details.get("category")
    if not isinstance(category, str) or category not in FINAL:
        return
    if category == "timeout":
        old = details.get("timeout")
        if mode == "timeouts" or type(old) not in (int, float) or timeout > old or details.get("stage") == "startup":
            return
    failure = InvalidStructure if category == "invalid" else PreparationFailure
    raise failure(details, skipped=True)


def classify(error, stage):
    if isinstance(error, subprocess.TimeoutExpired):
        return "timeout"
    if isinstance(error, subprocess.CalledProcessError):
        return "backend" if 0 < error.returncode < 128 else "crash"
    if isinstance(error, (OSError, MemoryError, ImportError)):
        return "temporary"
    if stage.startswith("embedding") and isinstance(error, ValueError):
        return "embedding"
    if stage.startswith("optimization") and isinstance(error, ValueError):
        return "optimization"
    if stage == "validation" and isinstance(error, ValueError):
        return "invalid"
    if stage in ("meeko", "pdbqt", "obabel") and isinstance(error, ValueError):
        return "backend"
    return "temporary"
