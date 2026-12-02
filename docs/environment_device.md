# Environments and PyTorch devices (0.5.2)

This describes version 0.5.2. Published 0.5.1 archives retain their original installer.

## Why two environments

The full proposed Python 3.12 environment was attempted with normal pip dependency resolution. It is impossible for these exact upstream releases: [QSARtuna 4.0.1 at commit 664f73e3](https://github.com/MolecularAI/QSARtuna/blob/664f73e3a9f68aaf788ee6a92a4889778ddeaf84/pyproject.toml) requires Jazzy 0.1.4; [Jazzy 0.1.4](https://pypi.org/pypi/jazzy/0.1.4/json) requires RDKit 2024.3.1, whereas [ADMET-AI 2.0.1](https://pypi.org/pypi/admet-ai/2.0.1/json) requires RDKit >=2025.9.5. Removing a local RDKit pin cannot solve that conflict. Dependencies were not disabled or patched.

The minimum supported separation is `.venv` for docking plus optional ADMET, and `.venv-qsar` for optional QSARtuna. Docking and ADMET share RDKit 2026.3.6, NumPy 1.26.4 and SciPy 1.16.0. ADMET uses pandas 2.3.0, scikit-learn 1.6.1, Chemprop 2.3.1, cuik-molmaker-pin 2026.3.6 and Torch 2.15.0. Meeko remains 0.8.0. The cuik version is significant: its binary interface pins the exact RDKit version. QSAR retains RDKit 2024.3.1 and Chemprop 2.2.1, with the original pinned QSARtuna commit and full dependency profile.

## Install build versus run device

On Python 3.12, `py -3.12 scripts/install.py --all --torch-build cpu` installs both environments, with ADMET in the main environment. `--admet`, `--qsar` and `--test` select components; docking is always included. `--dry-run` prints the plan. `--torch-build cu132` selects the official CUDA 13.2 wheel channel for Torch 2.15.0. CPU is the installation default; runtime `auto` cannot add CUDA support to a CPU wheel. See the [official PyTorch installation guide](https://pytorch.org/get-started/locally/) for driver/build requirements.

Windows x64 / Python 3.12 is the tested platform. CPU and cu132 Windows wheel availability was checked; a CUDA wheel is not evidence that a specific GPU/driver can run it. Linux/macOS wheels for core dependencies were inspected in official package metadata, but complete installation and native runs on those platforms were not performed. Windows constraints are not a portable Linux/macOS lock. ROCm and MPS are not supported by this integration.

## Choose execution device

Use `--torch-device auto`, `--torch-device cpu` or `--torch-device gpu` with normal DockScreen commands. The option applies to ADMET and PyTorch neural QSAR models. Ordinary Vina and classical estimators continue on CPU.

- `auto`: use one NVIDIA CUDA GPU visible to the installed PyTorch, otherwise CPU.
- `cpu`: explicitly execute on CPU, even with a CUDA wheel installed.
- `gpu`: require CUDA; unavailable GPU/build produces an error without a CPU retry.

Menu **19** saves the mode in `settings/app_settings.json` as `"torch_device": "auto"` (or `cpu`/`gpu`), preserving other settings. Old settings without this field use `auto`. The command-line option overrides the saved value for that process; `DOCKSCREEN_TORCH_DEVICE` is also available for batch execution. Explicit API arguments take precedence. External `CUDA_VISIBLE_DEVICES` restrictions are retained; logical device zero means the first visible GPU, not physical GPU zero.

The requested mode, actual accelerator, Torch/CUDA versions, GPU name and external mask are recorded in new provenance. ADMET cache identities include that record; existing cache entries from a different device/environment are not silently reused. Checkpoints stage tensors on CPU and Lightning transfers model/batches to the explicit accelerator. Resource/compute failures report their cause; no automatic CPU retry conceals GPU errors. Real GPU execution has not been validated on this machine.

## Existing installations and models

The QSAR wizard preserves `--admet-python PATH`, `--qsar-python PATH` and the selected QSAR timeout; supplied interpreter paths are displayed. These overrides also apply to optional ADMET filtering before library screening.

Retention checks verify the installed QSAR backend, version, source commit and complete platform lock; a previous marker alone is insufficient. Before package updates the installer checks actual installation destinations, including nested directory links. A shared package directory is refused without removing links or changing permissions. Standard local POSIX Python/lib64 aliases remain allowed; this policy was simulated on Windows, not validated by a native Linux installation.

QSAR screening summaries and status records include the requested mode even when no molecule can be evaluated. `execution=not_executed` with `device=null` means no backend was called; an empty CSV retains its validation error. Computation failures and cancellations retain their own operation context rather than a preceding model's device. Resource failures stop row recovery; ordinary invalid-molecule failures can remain local.

Keep the old installation intact. Use a fresh project copy and run the installer there; verify `CHECK.cmd` and a small calculation before switching. The installer refuses linked environments and does not change mismatching local environments without `--update-existing`. That flag is an intentional in-place update, not the recommended way to preserve a working installation.

Old ADMET environments remain usable through `--admet-python PATH`; old QSAR environments through `--qsar-python PATH`. No user model or old result is rewritten. Old QSAR v1-v3 bundles remain readable in their matching original environment; strict library checks remain, and neural loading also checks Chemprop and the base Torch version (CPU/CUDA suffix may differ). Copying an old QSAR model into the docking/ADMET environment is not supported. New fitting/device semantics are recorded as method v4; previous in-progress checkpoints fail safe method/code checks rather than mixing protocols. Start a new preparation for a new v4 comparison, without using the held-out test to choose it.

Windows x64 / Python 3.12 / CPU workflows were tested, including fresh installation, small docking/ADMET calculations and representative classical/neural QSAR fit/save/load/predict paths. CUDA device/error controls used simulations; genuine GPU execution and full native Linux/macOS installation remain unverified. Synthetic training and small technical predictions do not establish scientific accuracy.
