"""Audit Q1-Q4: saved text semantics, feasible rare classes and recovery guards."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
from filelock import FileLock, Timeout

from src.core.calculation_cache import atomic_json
from src.qsar import data, workflow as q
from src.reporting.csv_safety import notes_path, write_csv


@pytest.fixture
def prepared_run(tmp_path):
    settings = copy.deepcopy(data.DEFAULT)
    settings['data'].update(endpoint='IC50', units='nM', confirm_single_endpoint=True)
    atomic_json(tmp_path/'settings.json', settings)
    write_csv(tmp_path/'source.csv', ['name','smiles','activity'],
              [dict(name='same', smiles='C'*i, activity=i) for i in range(1,25)],
              text_columns=['name','smiles'])
    result = q.prepare_training(tmp_path,tmp_path/'source.csv',tmp_path/'settings.json')
    return tmp_path, Path(result['directory'])


@pytest.fixture
def backend(monkeypatch):
    calls = []
    def invoke(root, directory, request, **kwargs):
        calls.append(request)
        if request['action'] == 'train':
            records = []
            for model in ('Ridge','Lasso'):
                bundle = Path(request['output_dir'])/model/'model'
                bundle.mkdir(parents=True)
                (bundle/'model.pkl').write_bytes(b'placeholder, never loaded')
                atomic_json(bundle/'metadata.json', {'schema':1,'kind':'dockscreen_qsar_model',
                            'endpoint':'IC50','output_units':'nM'})
                atomic_json(bundle/'MANIFEST.json', {'schema':1,'files':{
                    name:q.sha(bundle/name) for name in ('model.pkl','metadata.json')}})
                records.append(dict(model_id=model,status='success',features='ECFP',oof_predictions=[]))
            return dict(models=records,recommended_model='Ridge',recommendation_rule='outer CV')
        return {'predictions':[{'status':'success','value':1.0} for _ in request['smiles']]}
    monkeypatch.setattr(q, 'invoke', invoke)
    return calls


def test_q1_training_snapshot_replays_decoded_names_and_class_labels(tmp_path):
    source = tmp_path/'source.csv'
    write_csv(source,['name','smiles','activity'],[
        dict(name='=compound',smiles='CCO',activity='+active'),
        dict(name="'compound",smiles='CCN',activity='-inactive')],
        text_columns=['name','smiles','activity'])
    settings = {'task':'classification','data':{'endpoint':'synthetic labels','units':'class_label',
        'confirm_single_endpoint':True},'classification':{'active_label':'+active','inactive_label':'-inactive'}}
    atomic_json(tmp_path/'settings.json',settings)
    first = Path(q.prepare_training(tmp_path,source,tmp_path/'settings.json')['directory'])/'qsar'
    replay = Path(q.prepare_training(tmp_path,first/'input.csv',first/'settings.input.json')['directory'])/'qsar'
    assert q.load(replay/'samples.json') == q.load(first/'samples.json')
    assert q.load(replay/'rows.json') == q.load(first/'rows.json')
    assert (first/'input.csv').read_bytes() == source.read_bytes()
    assert notes_path(first/'input.csv').read_bytes() == notes_path(source).read_bytes()
    assert q.load(first/'preparation_manifest.json')['input.csv.notes.json'] == q.sha(notes_path(first/'input.csv'))


def test_q1_sidecar_tampering_blocks_training(prepared_run,backend):
    root, run = prepared_run
    notes_path(run/'qsar/input.csv').write_text('{}',encoding='utf-8')
    with pytest.raises(ValueError,match='snapshot changed'):
        q.train_models(root,run)
    assert not backend


def assert_partition(samples, split):
    by_id = {s['sample_id']:s for s in samples}
    train, test = set(split['train_ids']), set(split['test_ids'])
    assert train.isdisjoint(test) and train|test == set(by_id)
    assert {by_id[i]['group_id'] for i in train}.isdisjoint(by_id[i]['group_id'] for i in test)
    assert {by_id[i]['target'] for i in test} == {0,1}
    for mapping in (split['outer_folds'],split['final_inner_folds'],*split['inner_folds'].values()):
        assert not set(map(int,mapping)) & test
        groups = {}
        for key, fold in mapping.items(): groups.setdefault(by_id[int(key)]['group_id'],set()).add(fold)
        assert all(len(values)==1 for values in groups.values())
        for fold in set(mapping.values()):
            part = [by_id[int(key)] for key,value in mapping.items() if value==fold]
            assert {s['target'] for s in part} == {0,1}
            assert len({s['group_id'] for s in part}) >= 2


@pytest.mark.parametrize('seed',[7,42])
def test_q2_constructively_feasible_rare_class_nested_partition(seed):
    # Independent witness: test IDs 0/4/5/6; outer folds each contain one of
    # positive IDs 1/2/3 and eleven negatives; inner halves get one positive.
    samples = [dict(sample_id=i,group_id=f'g{i}',target=int(i<4)) for i in range(40)]
    validation = dict(seed=seed,test_fraction=.1,outer_folds=3,inner_folds=2)
    split = data.partitions(samples,validation,'classification')
    assert_partition(samples,split)
    assert split == data.partitions(samples,validation,'classification')


def test_q2_impossible_class_and_group_constraints_fail():
    samples = [dict(sample_id=i,group_id=f'g{i}',target=int(i<2)) for i in range(40)]
    with pytest.raises(ValueError):
        data.partitions(samples,dict(seed=42,test_fraction=.1,outer_folds=3,inner_folds=2),'classification')
    samples = [dict(sample_id=i,group_id='positive' if i<4 else f'g{i}',target=int(i<4)) for i in range(40)]
    with pytest.raises(ValueError):
        data.partitions(samples,dict(seed=42,test_fraction=.1,outer_folds=3,inner_folds=2),'classification')


@pytest.mark.parametrize('resume',[False,True])
def test_q3_free_lock_recovers_stale_preworker_training(prepared_run,backend,monkeypatch,resume):
    root, run = prepared_run
    atomic_json(run/'qsar/state.json',{'status':'training'})
    if resume:
        from src.qsar import recovery
        checkpoint = run/'qsar/models-completed'
        checkpoint.mkdir()
        atomic_json(checkpoint/'comparison.json',{})
        monkeypatch.setattr(recovery,'find_checkpoint',lambda *args: checkpoint)
    assert q.train_models(root,run,resume=resume)['recommended_model'] == 'Ridge'
    assert len(backend) == 1
    assert bool(backend[0].get('resume_from')) == resume


def test_q3_hard_stopped_coordinator_releases_real_lock(prepared_run,backend):
    root, run = prepared_run
    marker = root/'inside-training'
    script = ('import sys,time;from pathlib import Path;from src.qsar import workflow as q;'
        'def_placeholder=0\n'
        'def pause(*args,**kwargs):\n Path(sys.argv[3]).touch();time.sleep(30)\n'
        'q.invoke=pause\nq.train_models(sys.argv[1],sys.argv[2])\n')
    with (root/'stopped-coordinator.log').open('wb') as stream:
        process = subprocess.Popen([sys.executable,'-B','-c',script,str(root),str(run),str(marker)],
                                   stdout=stream,stderr=subprocess.STDOUT)
        try:
            end = time.monotonic()+15
            while not marker.exists() and process.poll() is None and time.monotonic()<end:
                time.sleep(.025)
            assert marker.exists(), (root/'stopped-coordinator.log').read_text(encoding='utf-8')
            with pytest.raises(Timeout): q.train_models(root,run)
        finally:
            if process.poll() is None: process.kill()
            process.wait(timeout=10)
    assert q.load(run/'qsar/state.json')['status'] == 'training'
    # Windows may finish handle teardown just after the process wait returns.
    with FileLock(str(run/'qsar/.operation.lock'),timeout=5):
        pass
    assert q.train_models(root,run)['recommended_model'] == 'Ridge'


def runtime_attempt(run, **status):
    job = run/'qsar/runtime/interrupted'
    job.mkdir(parents=True)
    atomic_json(job/'status.json',dict(status='running',**status))
    atomic_json(job/'request.json',dict(action='train'))
    return job


def test_q3_surviving_worker_blocks_training_with_free_coordinator_lock(prepared_run,backend):
    root, run = prepared_run
    atomic_json(run/'qsar/state.json',{'status':'training'})
    worker = subprocess.Popen([sys.executable,'-B','-c','import time;time.sleep(30)'])
    try:
        job = runtime_attempt(run,worker_pid=worker.pid,process_start_pending=False)
        with pytest.raises(ValueError,match='still running'):
            q.train_models(root,run)
        assert not backend and q.load(job/'status.json')['status']=='running'
    finally:
        worker.kill();worker.wait(timeout=10)
    assert q.train_models(root,run)['recommended_model']=='Ridge'
    assert q.load(job/'status.json')['status']=='interrupted'


@pytest.mark.parametrize('status',[{},dict(process_start_pending=True,worker_pid=None)])
def test_q3_ambiguous_legacy_worker_fails_safely(prepared_run,backend,status):
    root,run = prepared_run
    atomic_json(run/'qsar/state.json',{'status':'training'})
    runtime_attempt(run,**status)
    with pytest.raises(ValueError,match='cannot safely restart'):
        q.train_models(root,run)
    assert not backend


def test_q3_hard_exit_at_popen_is_recoverable(prepared_run,backend):
    root,run = prepared_run
    # The original audit stops exactly before the OS starts a worker; no model
    # training is needed to reproduce the permanently stuck state.
    script = ('import os,sys;from pathlib import Path;from src.qsar import workflow as q\n'
        'def stop(event,args):\n'
        ' if event=="subprocess.Popen" and "worker.py" in str(args[1]): os._exit(73)\n'
        'sys.addaudithook(stop)\n'
        'q.train_models(sys.argv[1],sys.argv[2],python=Path(sys.executable))\n')
    child = subprocess.run([sys.executable,'-B','-c',script,str(root),str(run)],timeout=15)
    assert child.returncode == 73
    with FileLock(str(run/'qsar/.operation.lock'),timeout=5): pass
    assert q.load(run/'qsar/state.json')['status'] == 'training'
    assert q.train_models(root,run)['recommended_model'] == 'Ridge'
    job = next((run/'qsar/runtime').iterdir())
    assert q.load(job/'status.json')['status'] == 'interrupted'
    assert q.load(job/'startup.json') == {'protocol':1,'authorized':False}


def test_q3_live_execution_lease_blocks_recovery_and_revoked_start_never_fits(prepared_run,backend):
    root,run = prepared_run
    atomic_json(run/'qsar/state.json',{'status':'training'})
    job = runtime_attempt(run,worker_lock_protocol=1,worker_pid=None,process_start_pending=True)
    atomic_json(job/'startup.json',{'protocol':1,'authorized':True})
    marker = root/'fitting'
    # Execute the real lease wrapper with only the scientific fitting body
    # replaced by a sleeper. This exercises the cross-process OS lock.
    script = ('import sys,time;from pathlib import Path;from src.qsar import runtime_worker as w\n'
        'def fit(*args,**kwargs):\n Path(sys.argv[3]).touch();time.sleep(30)\n'
        'w.runpy.run_path=fit\nw.main()\n')
    args = [sys.executable,'-B','-c',script,str(job/'request.json'),str(job/'response.json'),str(marker)]
    with (root/'lease.log').open('wb') as stream:
        worker = subprocess.Popen(args,stdout=stream,stderr=subprocess.STDOUT)
        try:
            end=time.monotonic()+15
            while not marker.exists() and worker.poll() is None and time.monotonic()<end: time.sleep(.025)
            assert marker.exists(),(root/'lease.log').read_text(encoding='utf-8')
            with pytest.raises(ValueError,match='still running'): q.train_models(root,run)
            assert not backend
        finally:
            if worker.poll() is None: worker.kill()
            worker.wait(timeout=10)
    with FileLock(str(run/'qsar/.worker.lock'),timeout=5): pass
    assert q.train_models(root,run)['recommended_model']=='Ridge'
    assert q.load(job/'startup.json')['authorized'] is False
    marker.unlink()
    late = subprocess.run(args,capture_output=True,timeout=15)
    assert late.returncode != 0 and not marker.exists()
    assert b'revoked' in late.stderr


@pytest.mark.parametrize('damage',['receipt','state-and-receipt','incomplete-receipt'])
def test_q4_surviving_test_evidence_prevents_another_evaluation(prepared_run,backend,damage):
    root, run = prepared_run
    q.train_models(root,run)
    q.select_model(root,run,'Lasso')
    table = (run/'qsar/test_predictions.csv').read_bytes()
    receipt = run/'qsar/selection.json'
    if damage=='incomplete-receipt':
        document=q.load(receipt);document['status']='selected';atomic_json(receipt,document)
    else:
        receipt.unlink()
    if damage=='state-and-receipt':
        state=q.load(run/'qsar/state.json');state['status']='trained';atomic_json(run/'qsar/state.json',state)
    with pytest.raises(ValueError,match='locked'):
        q.select_model(root,run,'Lasso' if damage=='incomplete-receipt' else 'Ridge')
    assert len(backend)==2 and (run/'qsar/test_predictions.csv').read_bytes()==table


def test_q4_missing_receipt_after_choice_before_predictions_stays_locked(prepared_run,backend):
    root, run = prepared_run
    q.train_models(root,run)
    state=q.load(run/'qsar/state.json');state['status']='selected';atomic_json(run/'qsar/state.json',state)
    with pytest.raises(ValueError,match='locked'):
        q.select_model(root,run,'Ridge')
    assert len(backend)==1


@pytest.mark.parametrize('evidence',['csv-notes','runtime-request'])
def test_q4_incomplete_receipt_cannot_repeat_test_with_partial_evidence(prepared_run,backend,evidence):
    root,run=prepared_run
    q.train_models(root,run)
    q.select_model(root,run,'Ridge')
    receipt=run/'qsar/selection.json'
    document=q.load(receipt);document['status']='selected';atomic_json(receipt,document)
    (run/'qsar/test_predictions.csv').unlink()
    if evidence=='runtime-request':
        (run/'qsar/test_predictions.csv.notes.json').unlink()
        job=run/'qsar/runtime/attempted-test';job.mkdir(parents=True)
        atomic_json(job/'request.json',{'action':'predict'})
    with pytest.raises(ValueError,match='locked'):
        q.select_model(root,run,'Ridge')
    assert len(backend)==2 and not (run/'qsar/test_predictions.csv').exists()
