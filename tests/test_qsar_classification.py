import copy
import io
import json

import pytest
from rich.console import Console

from src.qsar.data import DEFAULT, MODEL_POOLS, config, prepare, partitions, stratified_groups
from src.qsar.worker import metrics, search_parameters
from src.qsar.interface import choose_models, show_comparison
from src.qsar import workflow as q
from pathlib import Path


def settings():
    value=copy.deepcopy(DEFAULT)
    value['task']='classification'
    value['data'].update(endpoint='JAK1 inhibition',units='class_label',confirm_single_endpoint=True)
    value['classification'].update(active_label='active',inactive_label='inactive')
    value['search']['models']=['RandomForestClassifier','LogisticRegression']
    return value


def samples(n=40):
    return [{'sample_id':i,'group_id':f'g{i}','target':i%2} for i in range(n)]


def test_stratified_holdout_and_every_nested_fold_keep_classes_and_groups():
    data=samples()
    validation=DEFAULT['validation']
    split=partitions(data,validation,'classification')
    reversed_split=partitions(list(reversed(data)),validation,'classification')
    assert set(split['test_ids'])==set(reversed_split['test_ids'])
    assert split['outer_folds']==reversed_split['outer_folds']
    assert split==partitions(data,validation,'classification')
    for name,expected in [('prepared',40),('train',32),('test',8)]:
        counts=split['class_distributions'][name]
        assert counts['samples']==expected
        assert counts['active']==counts['inactive']
        assert counts['active_fraction']==0.5
    assert not set(split['train_ids'])&set(split['test_ids'])
    for distributions in split['class_distributions']['folds'].values():
        for counts in distributions.values():
            assert counts['active']>0 and counts['inactive']>0
            assert abs(counts['active']-counts['inactive'])<=1


def test_grouped_stratification_keeps_mixed_label_stereoisomers_together():
    data=samples(48)
    for i in range(0,12,2):
        data[i+1]['group_id']=data[i]['group_id']
    split=partitions(data,DEFAULT['validation'],'classification')
    train_ids=set(split['train_ids'])
    for i in range(0,12,2): assert (i in train_ids)==(i+1 in train_ids)
    for mapping in (split['outer_folds'],split['final_inner_folds'],*split['inner_folds'].values()):
        for i in range(0,12,2):
            if str(i) in mapping: assert mapping[str(i)]==mapping[str(i+1)]


def test_stratification_preserves_proportions_without_forcing_artificial_balance():
    data=[{**s,'target':int(s['sample_id']%4==0)} for s in samples(80)]
    split=partitions(data,DEFAULT['validation'],'classification')
    assert all(split['class_distributions'][name]['active_fraction']==0.25 for name in ('prepared','train','test'))
    assert len(split['train_ids'])+len(split['test_ids'])==80


@pytest.mark.parametrize('data',[samples(12)[:1],[{**s,'target':0} for s in samples()],
    [{**s,'group_id':'all-active' if s['target'] else s['group_id']} for s in samples()]])
def test_impossible_stratification_fails_instead_of_leaking_or_single_class_fold(data):
    with pytest.raises(ValueError): partitions(data,DEFAULT['validation'],'classification')


def test_labels_conflicts_and_automatic_ids_without_id_column(tmp_path):
    file=tmp_path/'training.csv'
    file.write_text('name,smiles,activity\na,CCO,active\na,OCC,inactive\nb,CCN,active\nc,CCC,inactive\nd,CCF,100\n',encoding='utf-8')
    _,rows,prepared,_=prepare(file,settings())
    assert [r['row_id'] for r in rows]==[1,2,3,4,5]
    assert all(r['status']=='excluded' for r in (rows[0],rows[1],rows[4]))
    assert [s['target'] for s in prepared]==[1,0]
    assert all(r['reasons'] for r in (rows[0],rows[1],rows[4]))


@pytest.mark.parametrize('change',[{'data':{'units':'nM'}},{'data':{'duplicate_policy':'mean'}},
    {'search':{'models':['Ridge']}},{'classification':{'active_label':'inactive'}},
    {'classification':{'decision_threshold':0}},{'classification':{'decision_threshold':float('nan')}}])
def test_classification_configuration_rejects_ambiguous_policies(change):
    value=settings()
    for section,update in change.items(): value[section].update(update)
    with pytest.raises(ValueError): config(value)


def test_classifier_metrics_have_known_confusion_counts_and_symmetric_score_ties():
    y=[0,0,1,1]; p=[0.1,0.8,0.7,0.9]
    result=metrics(y,p,'classification')
    assert (result['tn'],result['fp'],result['fn'],result['tp'])==(1,1,0,2)
    assert result['balanced_accuracy']==0.75 and result['roc_auc']==0.75
    assert result['precision']==pytest.approx(2/3)
    tied=metrics(y,[0.5]*4,'classification')
    assert tied['roc_auc']==0.5 and tied['average_precision']==0.5
    assert tied==metrics(y[::-1],[0.5]*4,'classification')


def test_model_selection_accepts_explicit_subset_all_and_rejects_wrong_task():
    for answer,expected in [('1,3',['RandomForestClassifier','KNeighborsClassifier']),('all',list(MODEL_POOLS['classification']))]:
        cfg=settings(); terminal=Console(file=io.StringIO()); terminal.input=lambda _:answer
        choose_models(cfg,terminal)
        assert cfg['search']['models']==expected
    cfg=settings(); terminal.input=lambda _:'Ridge'
    with pytest.raises(ValueError): choose_models(cfg,terminal)
    assert search_parameters('KNeighborsClassifier',2)['n_neighbors']['high']==2


def test_classification_screen_preserves_all_rows_unless_filter_is_explicit(tmp_path,monkeypatch):
    bundle=tmp_path/'model'; bundle.mkdir()
    (bundle/'model.pkl').write_bytes(b'never loaded in this test')
    from src.core.calculation_cache import atomic_json
    atomic_json(bundle/'metadata.json',{'schema':1,'kind':'dockscreen_qsar_model','task':'classification',
        'endpoint':'JAK1 inhibition','output_units':'classifier_score_0_1','classification':{'decision_threshold':0.5}})
    atomic_json(bundle/'MANIFEST.json',{'schema':1,'files':{n:q.sha(bundle/n) for n in ('model.pkl','metadata.json')}})
    source=tmp_path/'library.csv'; source.write_text('name,smiles\na,CCO\nb,CCN\nc,broken\n',encoding='utf-8')
    calls=[]
    def predict(*args,**kwargs):
        calls.append(args[2])
        payload=args[2]
        with Path(payload['output_file']).open('w',encoding='utf-8') as stream:
            for row_id,value in enumerate([0.5,0.2],1):stream.write(json.dumps({'row_id':row_id,'status':'success','value':value})+'\n')
        return {'row_count':2,'provenance':{}}
    monkeypatch.setattr(q,'invoke',predict)
    output=q.screen(tmp_path,source,bundle,trusted_model=True)
    rows=q.load(Path(output['directory'])/'qsar/rows.json')
    assert output['selected_rows']==2 and output['failed_rows']==1
    assert [r.get('predicted_class') for r in rows]==['active','inactive',None]
    filtered=q.screen(tmp_path,source,bundle,trusted_model=True,threshold=0.5,threshold_direction='max')
    assert filtered['selected_rows']==1
    assert all(c['action']=='predict_file' for c in calls)
    with pytest.raises(ValueError): q.screen(tmp_path,source,bundle,trusted_model=True,top_n=2,rank_direction='min')


def test_classification_template_cli_does_not_need_backend(tmp_path,monkeypatch):
    import main,sys
    monkeypatch.setattr(sys,'argv',['main.py','--project',str(tmp_path),'--qsar-template','classification.json','--qsar-task','classification'])
    assert main.main()==0
    template=json.loads((tmp_path/'classification.json').read_text(encoding='utf-8'))
    assert template['task']=='classification' and template['data']['units']=='class_label'
    assert set(template['search']['models']) <= set(MODEL_POOLS['classification'])


def test_classification_wizard_accepts_three_columns_and_explicit_model_subset(tmp_path):
    from src.qsar.interface import menu
    source=tmp_path/'labels.csv'
    source.write_text('name,smiles,activity\na,CCO,1\nb,CCN,0\n',encoding='utf-8')
    answers=iter(['6',str(source),'classification','','','','','JAK1 inhibition',
                  '','','','','y','','','','1,3','',''])
    terminal=Console(file=io.StringIO(),markup=False)
    terminal.input=lambda _:next(answers)
    menu(tmp_path,terminal)
    generated,=(tmp_path/'settings').glob('QSAR_TRAINING_*.json')
    cfg=json.loads(generated.read_text(encoding='utf-8'))
    assert cfg['task']=='classification' and cfg['data']['id_column'] is None
    assert cfg['search']['models']==['RandomForestClassifier','KNeighborsClassifier']
    run,=(tmp_path/'output/runs').glob('qsar-training-*')
    summary=q.load(run/'summary.json')
    assert not summary['ready_to_train'] and summary['prepared_samples']==2
    assert q.load(run/'qsar/state.json')['status']=='prepared'
