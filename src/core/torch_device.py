"""One PyTorch device policy; importing this module never imports PyTorch."""
import json
import os
from pathlib import Path

MODES = ('auto', 'gpu', 'cpu')


def validate_mode(mode):
    if mode not in MODES:
        raise ValueError('PyTorch device must be auto, gpu or cpu')
    return mode


def requested_device(root, explicit=None):
    from src.core.settings_paths import read_settings_path
    if explicit is not None:
        return validate_mode(explicit)
    transient = os.environ.get('DOCKSCREEN_TORCH_DEVICE')
    if transient is not None:
        return validate_mode(transient)
    path = read_settings_path(root, 'app_settings.json')
    document = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    return validate_mode(document.get('torch_device', 'auto'))


def resolve_device(mode='auto'):
    """Use one visible NVIDIA CUDA GPU or CPU; never change external masks.

    Selection does not retry failed computations. CPU wheels cannot use CUDA.
    ROCm and MPS are deliberately outside this integration's supported backends.
    """
    validate_mode(mode)
    import torch
    cuda_version = torch.version.cuda
    cuda_build = bool(cuda_version) and not getattr(torch.version, 'hip', None)
    available = cuda_build and mode != 'cpu' and torch.cuda.is_available()
    if mode == 'gpu' and not available:
        raise ValueError('GPU mode requires a CUDA-enabled PyTorch build and an available supported NVIDIA GPU. '
                         'Check the PyTorch build, driver and CUDA_VISIBLE_DEVICES; CPU fallback is disabled.')
    device = 'cuda:0' if available else 'cpu'
    return {'requested': mode, 'device': device, 'accelerator': 'gpu' if available else 'cpu',
            'torch_version': str(torch.__version__), 'cuda_version': cuda_version,
            'gpu_name': torch.cuda.get_device_name(0) if available else None,
            'cuda_visible_devices': os.environ.get('CUDA_VISIBLE_DEVICES')}


def save_device(root, mode):
    from src.core.calculation_cache import atomic_json
    from src.core.settings_paths import read_settings_path, settings_path
    validate_mode(mode)
    source = read_settings_path(root, 'app_settings.json')
    document = json.loads(source.read_text(encoding='utf-8')) if source.is_file() else {}
    document['torch_device'] = mode
    atomic_json(settings_path(root, 'app_settings.json'), document)
