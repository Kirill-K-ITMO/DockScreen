"""Device plumbing controls. Fake CUDA here does not exercise GPU computation."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from src.admet import pipeline, worker
from src.core.calculation_cache import atomic_json
from src.qsar.admet_filter import filter_library


def make_run(root):
    run = root / 'output/runs/screening-device'
    run.mkdir(parents=True)
    atomic_json(run / 'preparation.json', [dict(row_id=1, label='row_1', name='same', smiles='CCO')])
    atomic_json(run / 'results.json', {'row_1': {}})
    atomic_json(run / 'summary.json', {})
    return run


def device(mode, actual='cpu'):
    return {'requested': mode, 'device': actual, 'accelerator': 'gpu' if actual.startswith('cuda') else 'cpu',
            'torch_version': 'fake-control', 'cuda_version': None, 'gpu_name': None, 'cuda_visible_devices': None}


@pytest.mark.parametrize('actual,accelerator', [('cpu', 'cpu'), ('cuda:0', 'cuda')])
def test_cpu_checkpoint_staging_and_lightning_accelerator_are_explicit(monkeypatch, actual, accelerator):
    def prohibited(*args):
        raise AssertionError('Do not eagerly place the full ensemble on the GPU')
    model = SimpleNamespace(model_lists=[[SimpleNamespace(to=prohibited)]])
    constructor = []
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(set_num_threads=lambda count: None, device=lambda d: d))
    monkeypatch.setitem(sys.modules, 'admet_ai', SimpleNamespace(ADMETModel=lambda **kw: constructor.append(kw) or model))
    result = worker.load_model(device('cpu' if actual == 'cpu' else 'gpu', actual))
    assert result.device == accelerator
    assert constructor == [{'drugbank_path': None, 'num_workers': 0}]


def test_probe_resolves_gpu_before_loading_model_packages(monkeypatch):
    modes = []
    def reject(mode):
        modes.append(mode)
        raise ValueError('GPU mode requires a CUDA-enabled PyTorch build; CPU fallback is disabled')
    monkeypatch.setattr(worker, 'resolve_device', reject)
    with pytest.raises(ValueError, match='CPU fallback is disabled'):
        worker.probe('gpu')
    assert modes == ['gpu']


def test_pipeline_device_changes_cache_identity_without_touching_sources(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    original = {p.name: p.read_bytes() for p in run.iterdir()}
    calls = []
    def invoke(python, request, timeout, work_dir):
        calls.append((request['action'], request['torch_device']))
        record = {'metadata': {'torch_device': device(request['torch_device']), 'version': 'control'},
                  'endpoints': {'DILI': {}}}
        if request['action'] == 'predict':
            record['predictions'] = {s: {'status': 'success', 'values': {'DILI': .2}} for s in request['smiles']}
        return record
    monkeypatch.setattr(pipeline, '_invoke', invoke)
    assert pipeline.enrich_run(tmp_path, run, torch_device='auto')['new_predictions'] == 1
    assert pipeline.enrich_run(tmp_path, run, torch_device='auto')['cache_hits'] == 1
    assert pipeline.enrich_run(tmp_path, run, torch_device='cpu')['new_predictions'] == 1
    assert calls == [('probe', 'auto'), ('predict', 'auto'), ('probe', 'auto'), ('probe', 'cpu'), ('predict', 'cpu')]
    assert len(list((tmp_path / '.calculation_cache/admet-v1').glob('*.json'))) == 2
    assert json.loads((run / 'admet.json').read_text())['metadata']['torch_device'] == device('cpu')
    assert all((run / name).read_bytes() == value for name, value in original.items())


def test_unavailable_gpu_is_recorded_and_never_retried_on_cpu(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    calls = []
    def unavailable(python, request, timeout, work_dir):
        calls.append(request['torch_device'])
        raise RuntimeError('GPU unavailable; CPU fallback is disabled')
    monkeypatch.setattr(pipeline, '_invoke', unavailable)
    result = pipeline.enrich_run(tmp_path, run, torch_device='gpu')
    assert result['failed'] == 1 and 'GPU unavailable' in result['error']
    document = json.loads((run / 'admet.json').read_text())
    assert document['metadata']['torch_device'] == {'requested': 'gpu', 'device': None}
    assert calls == ['gpu']


def test_filter_records_actual_device_and_carries_mode_to_each_worker(tmp_path, monkeypatch):
    source = tmp_path / 'library.csv'
    source.write_text('name,smiles\nsame,CCO\n', encoding='utf-8')
    python = tmp_path / 'python.exe'
    python.write_bytes(b'fake, not executed')
    calls = []
    def invoke(python, request, timeout, work_dir):
        calls.append((request['action'], request['torch_device']))
        provenance = {'metadata': {'torch_device': device('cpu'), 'version': 'control'}, 'endpoints': {'DILI': {}}}
        if request['action'] == 'predict_file':
            Path(request['output_file']).write_text(json.dumps({'smiles': 'CCO', 'status': 'success', 'values': {'DILI': .2}}) + '\n')
        return provenance
    monkeypatch.setattr(pipeline, '_invoke', invoke)
    result = filter_library(tmp_path, source, {'DILI': .5}, python=python, torch_device='cpu')
    assert result['selected_rows'] == 1 and result['torch_device'] == device('cpu')
    assert calls == [('probe', 'cpu'), ('predict_file', 'cpu')]


def test_cuda_mask_reaches_subprocess_unchanged(tmp_path, monkeypatch):
    script = tmp_path / 'worker.py'
    script.write_text('import os,json,sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_text(json.dumps({"mask":os.environ.get("CUDA_VISIBLE_DEVICES"),"request":json.loads(Path(sys.argv[1]).read_text())}))\n')
    monkeypatch.setattr(pipeline, '__file__', str(tmp_path / 'pipeline.py'))
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '2,5')
    result = pipeline._invoke(sys.executable, {'action': 'probe', 'torch_device': 'auto'}, 10, tmp_path)
    assert result['mask'] == '2,5' and os.environ['CUDA_VISIBLE_DEVICES'] == '2,5'
    assert result['request']['torch_device'] == 'auto'


def test_compute_error_is_explained_without_cpu_retry():
    calls = []
    class Broken:
        def predict(self, smiles):
            calls.append(smiles)
            raise RuntimeError('CUDA out of memory: synthetic error control')
    with pytest.raises(RuntimeError, match='failed on cuda:0: CUDA out of memory'):
        worker.predict({'smiles': ['CCO'], 'batch_size': 16}, {'metadata': {'torch_device': device('gpu', 'cuda:0')}}, model=Broken())
    assert len(calls) == 1
