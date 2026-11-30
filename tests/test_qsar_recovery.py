import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.qsar import worker,runtime,workflow as q
from src.qsar.data import DEFAULT
from src.qsar.recovery import inspect_checkpoint,find_checkpoint
from src.core.calculation_cache import atomic_json


@pytest.fixture
def checkpoint(tmp_path):
    source=tmp_path/'models-old';bundle=source/'Ridge/model';bundle.mkdir(parents=True)
    samples=[{'sample_id':i,'target':float(i+1),'group_id':str(i)} for i in range(6)]
    splits={'train_ids':list(range(6)),'outer_folds':{str(i):i%2 for i in range(6)}}
    settings=copy.deepcopy(DEFAULT);settings['search'].update(models=['Ridge'],feature_sets=['ECFP'])
    inputs={'input.csv':'fixed-input-hash'}
    versions={p:'pinned-version' for p in (*worker.CORE,'torch','chemprop','catboost','xgboost')}
    provenance={'method':worker.METHOD,'versions':versions}
    metadata={'schema':1,'kind':'dockscreen_qsar_model','algorithm':'Ridge','input_hashes':inputs,
              'training_sample_ids':list(range(6)),'provenance':provenance}
    (bundle/'model.pkl').write_bytes(b'test model: not deserialized')
    atomic_json(bundle/'metadata.json',metadata)
    atomic_json(bundle/'MANIFEST.json',{'schema':1,'files':{n:q.sha(bundle/n) for n in ('model.pkl','metadata.json')}})
    oof=[{'sample_id':i,'actual':float(i+1),'predicted':i+1.2,'outer_fold':i%2,'feature_set':'ECFP'} for i in range(6)]
    record={'model_id':'Ridge','status':'success','features':'ECFP','oof_predictions':oof,
            **worker.score_summary([worker.metrics([r['actual'] for r in oof if r['outer_fold']==fold],[r['predicted'] for r in oof if r['outer_fold']==fold]) for fold in (0,1)]),
            'pooled_outer_cv':worker.metrics([r['actual'] for r in oof],[r['predicted'] for r in oof])}
    atomic_json(source/'comparison.json',{'models':[record],'provenance':provenance})
    return source,inputs,settings,samples,splits,provenance


def test_completed_checkpoint_validates_without_modification(checkpoint):
    source,*args=checkpoint
    before={p:q.sha(p) for p in source.rglob('*') if p.is_file()}
    result=inspect_checkpoint(source,*args)
    assert result['Ridge']['reused'] and result['Ridge']['status']=='success'
    assert find_checkpoint(source.parent,*args[:-1])==source
    assert before=={p:q.sha(p) for p in before}


def test_changed_input_settings_cannot_reuse_old_checkpoint(checkpoint):
    source,inputs,*args=checkpoint
    assert inspect_checkpoint(source,{'input.csv':'different'},*args)=={}


@pytest.mark.parametrize('field,value',[('actual',999),('outer_fold',10),('predicted',float('inf'))])
def test_invalid_oof_or_split_cannot_be_reused(checkpoint,field,value):
    source,*args=checkpoint
    document=q.load(source/'comparison.json');document['models'][0]['oof_predictions'][0][field]=value
    # JSON infinity deliberately exercises strict validation of a damaged local checkpoint.
    (source/'comparison.json').write_text(json.dumps(document),encoding='utf-8')
    with pytest.raises(ValueError):inspect_checkpoint(source,*args)


def test_corrupt_model_and_changed_libraries_are_rejected(checkpoint):
    source,inputs,settings,samples,splits,provenance=checkpoint
    changed=copy.deepcopy(provenance);changed['versions']['scikit-learn']='different'
    with pytest.raises(ValueError,match='library version'):inspect_checkpoint(source,inputs,settings,samples,splits,changed)
    (source/'Ridge/model/model.pkl').write_bytes(b'changed')
    with pytest.raises(ValueError,match='hash mismatch'):inspect_checkpoint(source,inputs,settings,samples,splits,provenance)


def test_zero_timeout_does_not_stop_long_elapsed_worker(tmp_path,monkeypatch):
    interpreter=tmp_path/'python.exe';interpreter.write_bytes(b'not executed')
    polls=iter([None,None,0])
    process=SimpleNamespace(poll=lambda:next(polls),wait=lambda:0,returncode=0)
    def launch(argv,**kwargs):
        Path(argv[-1]).write_text('{"probe":"complete"}',encoding='utf-8')
        return process
    def forbidden(*args):raise AssertionError('Disabled timer terminated worker')
    tick=[0]
    def clock():tick[0]+=1000000;return tick[0]
    monkeypatch.setattr(runtime.subprocess,'Popen',launch)
    monkeypatch.setattr(runtime,'_terminate_worker',forbidden)
    monkeypatch.setattr(runtime.time,'monotonic',clock)
    monkeypatch.setattr(runtime.time,'sleep',lambda _:None)
    result=runtime.invoke(tmp_path,tmp_path/'qsar',{'action':'probe'},python=interpreter,timeout=0)
    assert result=={'probe':'complete'}
    job,=(tmp_path/'qsar/runtime').iterdir()
    assert q.load(job/'status.json')['timeout_seconds']==0
    assert q.load(job/'request.json')['runtime_options']['automatic_timeout'] is False
