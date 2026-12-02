"""Device-policy plumbing; mocked controls do not establish GPU execution."""
import json
from pathlib import Path
import sys
from types import ModuleType,SimpleNamespace

import pytest

from src.qsar import fitting,runtime,worker


def fake_chemprop(monkeypatch):
    calls=[]
    class Train:
        @staticmethod
        def func(args):calls.append(('train',vars(args).copy()))
    class Predict:
        @staticmethod
        def func(args):calls.append(('predict',vars(args).copy()))
    cp=ModuleType('optunaz.algorithms.chem_prop')
    cp.TrainSubcommand=Train;cp.PredictSubcommand=Predict
    package=ModuleType('optunaz');algorithms=ModuleType('optunaz.algorithms')
    algorithms.chem_prop=cp;package.algorithms=algorithms
    for name,value in [('optunaz',package),('optunaz.algorithms',algorithms),('optunaz.algorithms.chem_prop',cp)]:
        monkeypatch.setitem(sys.modules,name,value)
    return cp,calls


@pytest.mark.parametrize('accelerator',['cpu','gpu'])
def test_scoped_training_and_prediction_use_same_explicit_lightning_device(monkeypatch,tmp_path,accelerator):
    cp,calls=fake_chemprop(monkeypatch)
    original_train,original_predict=cp.TrainSubcommand.func,cp.PredictSubcommand.func
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','3,1')
    device={'accelerator':accelerator}
    with fitting.chemprop_training_context(tmp_path/'fixed.json',device):
        cp.TrainSubcommand.func(SimpleNamespace(accelerator='auto',devices='auto',num_workers=8))
    with fitting.chemprop_prediction_context(device):
        cp.PredictSubcommand.func(SimpleNamespace(accelerator='auto',devices='auto',num_workers=8))
    assert [v['accelerator'] for _,v in calls]==[accelerator,accelerator]
    assert all(v['devices']==1 and v['num_workers']==0 for _,v in calls)
    assert calls[0][1]['splits_file']==tmp_path/'fixed.json'
    assert cp.TrainSubcommand.func is original_train and cp.PredictSubcommand.func is original_predict
    assert __import__('os').environ['CUDA_VISIBLE_DEVICES']=='3,1'


def test_prediction_context_restores_after_compute_failure(monkeypatch):
    cp,_=fake_chemprop(monkeypatch)
    original=cp.PredictSubcommand.func
    with pytest.raises(RuntimeError,match='CUDA out of memory'):
        with fitting.chemprop_prediction_context({'accelerator':'gpu'}):
            raise RuntimeError('CUDA out of memory')
    assert cp.PredictSubcommand.func is original


def test_runtime_persists_requested_and_actual_without_overriding_external_mask(tmp_path,monkeypatch):
    executable=tmp_path/'python.exe';executable.write_bytes(b'not executed')
    captured={}
    actual={'requested':'cpu','device':'cpu','accelerator':'cpu'}
    def launch(argv,**kwargs):
        captured.update(kwargs)
        Path(argv[-1]).write_text(json.dumps({'provenance':{'torch_device':actual}}),encoding='utf-8')
        return SimpleNamespace(pid=123,poll=lambda:0,wait=lambda:0,returncode=0)
    monkeypatch.setattr(runtime.subprocess,'Popen',launch)
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','2')
    result=runtime.invoke(tmp_path,tmp_path/'qsar',{'action':'probe','torch_device':'cpu'},python=executable)
    job,=(tmp_path/'qsar/runtime').iterdir()
    request=json.loads((job/'request.json').read_text())
    status=json.loads((job/'status.json').read_text())
    assert captured['env']['CUDA_VISIBLE_DEVICES']=='2'
    assert request['torch_device']==status['requested_torch_device']=='cpu'
    assert status['torch_device']==result['provenance']['torch_device']==actual


def test_classical_estimator_explicitly_reports_cpu_and_does_not_require_gpu(monkeypatch):
    from src.core import torch_device
    modes=[]
    def resolve(mode):
        modes.append(mode)
        return {'requested':mode,'device':'cpu','accelerator':'cpu'}
    monkeypatch.setattr(torch_device,'resolve_device',resolve)
    actual=worker.execution_device('gpu',neural=False)
    assert modes==['cpu']
    assert actual=={'requested':'gpu','device':'cpu','accelerator':'cpu','applies_to':'not_applicable_classical_model'}


@pytest.mark.parametrize('device,message',[('cpu','CUDA out of memory'),('cpu','CPU allocator out of memory'),('gpu','execution failed')])
def test_resource_or_gpu_failures_do_not_trigger_per_molecule_retries(device,message):
    class Model:
        calls=0
        def predict_from_smiles(self,*args,**kwargs):
            self.calls+=1
            raise RuntimeError(message)
    model=Model()
    with pytest.raises(RuntimeError,match=message):
        worker.predict({'smiles':['CCO','CCN']},lambda *args,**kwargs:None,
            loaded=(model,{'algorithm':'Ridge'},{'torch_device':{'accelerator':device}}))
    assert model.calls==1


def test_invalid_structure_cpu_failure_can_remain_local():
    class Model:
        def predict_from_smiles(self,batch,**kwargs):
            if len(batch)>1 or batch==['invalid']:raise ValueError('invalid structure')
            return [.5]
    result=worker.predict({'smiles':['CCO','invalid']},lambda *args,**kwargs:None,
        loaded=(Model(),{'algorithm':'Ridge'},{'torch_device':{'accelerator':'cpu'}}))
    assert [r['status'] for r in result['predictions']]==['success','prediction_failed']


@pytest.mark.parametrize('chemprop,torch_version,error',[
    ('2.2.1','2.15.0+cu132','Explicit trust'),
    ('2.3.1','2.15.0+cpu','chemprop'),
    ('2.2.1','2.16.0+cpu','torch')])
def test_neural_environment_guard_allows_build_suffix_only(tmp_path,monkeypatch,chemprop,torch_version,error):
    # Compatibility/trust checks must run without the optional deserializer.
    monkeypatch.setitem(sys.modules,'dill',None)
    versions={name:'same' for name in worker.CORE}
    versions.update(chemprop='2.2.1',torch='2.15.0+cpu')
    metadata={'kind':'dockscreen_qsar_model','schema':1,'algorithm':'ChemPropRegressor',
        'provenance':{'versions':versions,'method':worker.METHOD,'commit':worker.BACKEND_COMMIT}}
    (tmp_path/'metadata.json').write_text(json.dumps(metadata))
    (tmp_path/'model.pkl').write_bytes(b'never loaded')
    (tmp_path/'MANIFEST.json').write_text(json.dumps({'files':{
        name:worker.digest(tmp_path/name) for name in ('metadata.json','model.pkl')}}))
    monkeypatch.setattr(worker,'probe',lambda *a,**k:{'versions':{**versions,'chemprop':chemprop,'torch':torch_version}})
    with pytest.raises(ValueError,match=error):worker.load_model({'model_dir':str(tmp_path)})
