"""E2/E3: resource failures stop work and carry operation-local device context.

CUDA devices and failures are simulated here, not real GPU validation.
"""
import json
import sys

import pytest

from src.qsar import worker


@pytest.mark.parametrize('error', [MemoryError('injected allocation failure'),
    RuntimeError('CPU allocator out of memory'), RuntimeError('CUDA out of memory')])
def test_resource_failure_in_row_recovery_stops_before_next_molecule(error):
    calls=[]
    class Model:
        def predict_from_smiles(self,values,**kwargs):
            calls.append(values[:])
            if len(values)>1:raise ValueError('bad structure: isolate rows')
            if values==['bad']:raise error
            return [.5]
    with pytest.raises(type(error),match=str(error)):
        worker.predict({'smiles':['bad','valid']},lambda *args,**kwargs:None,
            loaded=(Model(),{'algorithm':'Ridge'},{'torch_device':{'accelerator':'cpu','device':'cpu'}}))
    assert calls==[['bad','valid'],['bad']]


def test_nonresource_recovery_still_retains_good_rows():
    class Model:
        def predict_from_smiles(self,values,**kwargs):
            if len(values)>1 or values==['bad']:raise ValueError('invalid structure')
            return [.5]
    result=worker.predict({'smiles':['bad','valid']},lambda *args,**kwargs:None,
        loaded=(Model(),{'algorithm':'Ridge'},{'torch_device':{'accelerator':'cpu'}}))
    assert result['predictions']==[
        {'status':'prediction_failed','error':'invalid structure','batch_error':'invalid structure'},
        {'status':'success','value':.5}]


def test_worker_response_uses_operation_context_not_later_metadata(tmp_path,monkeypatch):
    def resolve(mode):
        return {'requested':mode,'device':'cpu' if mode=='cpu' else 'cuda:0',
            'accelerator':'cpu' if mode=='cpu' else 'gpu'}
    monkeypatch.setattr('src.core.torch_device.resolve_device',resolve)
    request=tmp_path/'request.json';response=tmp_path/'response.json'
    request.write_text(json.dumps({'action':'predict','torch_device':'gpu'}))
    actual=worker.execution_device('gpu',neural=True)
    class Model:
        def predict_from_smiles(self,values,**kwargs):
            # A pure metadata query must not replace the device of this operation.
            worker.execution_device('gpu',neural=False)
            raise RuntimeError('injected neural compute error')
    monkeypatch.setattr(worker,'load_model',lambda request:(Model(),{'algorithm':'Ridge'},{'torch_device':actual}))
    request.write_text(json.dumps({'action':'predict','torch_device':'gpu','smiles':['CCO']}))
    monkeypatch.setattr(sys,'argv',['worker.py',str(request),str(response)])
    assert worker.main()==1
    result=json.loads(response.read_text())
    assert result['error']=='injected neural compute error'
    assert result['requested_torch_device']=='gpu'
    assert result['torch_device']==actual


def test_error_before_execution_does_not_inherit_previous_run_device(tmp_path,monkeypatch):
    monkeypatch.setattr('src.core.torch_device.resolve_device',lambda mode:{'requested':mode,'device':'cpu','accelerator':'cpu'})
    worker.execution_device('cpu')
    request=tmp_path/'request.json';response=tmp_path/'response.json'
    request.write_text(json.dumps({'action':'unknown','torch_device':'auto'}))
    monkeypatch.setattr(sys,'argv',['worker.py',str(request),str(response)])
    assert worker.main()==1
    result=json.loads(response.read_text())
    assert result['torch_device'] is None
    assert result['requested_torch_device']=='auto'


@pytest.mark.parametrize('cancel',[KeyboardInterrupt('injected cancel'),SystemExit('injected exit')])
@pytest.mark.parametrize('during_row_retry',[False,True])
def test_cancel_keeps_operation_context_and_does_not_continue(tmp_path,monkeypatch,cancel,during_row_retry):
    actual={'requested':'cpu','device':'cpu','accelerator':'cpu'}
    calls=[]
    class Model:
        def predict_from_smiles(self,values,**kwargs):
            calls.append(values[:])
            if during_row_retry and len(values)>1:raise ValueError('isolate bad row')
            raise cancel
    monkeypatch.setattr(worker,'load_model',lambda request:(Model(),{'algorithm':'Ridge'},{'torch_device':actual}))
    request=tmp_path/'request.json';response=tmp_path/'response.json'
    request.write_text(json.dumps({'action':'predict','torch_device':'cpu','smiles':['first','second']}))
    monkeypatch.setattr(sys,'argv',['worker.py',str(request),str(response)])
    assert worker.main()==(130 if isinstance(cancel,KeyboardInterrupt) else 1)
    result=json.loads(response.read_text())
    assert result['type']==type(cancel).__name__
    assert result['torch_device']==actual
    assert calls==([['first','second'],['first']] if during_row_retry else [['first','second']])
