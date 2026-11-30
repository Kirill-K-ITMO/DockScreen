import copy
import io
import json
from pathlib import Path

import pytest
from rich.console import Console

from src.qsar.data import DEFAULT,config
from src.qsar.catalogue import MODEL_POOLS,FEATURE_SETS,planned_trials,trials_for
from src.qsar.csv_stream import CSVInput,CSVOutput,file_sha
from src.qsar.worker import search_parameters,predict_file
from src.ui.qsar_progress import QsarProgress


def test_catalogue_and_guaranteed_feature_coverage_budget():
    settings=copy.deepcopy(DEFAULT)
    assert set(('CatBoostClassifier','XGBClassifier','SVC','ChemPropClassifier'))<=set(MODEL_POOLS['classification'])
    settings['search']['models']=['Ridge','ChemPropRegressor'];settings['search']['trials']=1
    assert trials_for(settings,'Ridge')==len(FEATURE_SETS)
    assert trials_for(settings,'ChemPropRegressor')==1
    assert planned_trials(settings)==24
    assert search_parameters('RandomForestClassifier',10,settings)['n_estimators']['high']==2000


@pytest.mark.parametrize('update',[{'feature_sets':[]},{'feature_sets':['ECFP','ECFP']},
    {'feature_sets':['unimplemented']},{'random_forest_max_trees':2001},{'chemprop_epochs':0}])
def test_invalid_expanded_search_settings_fail_before_computation(update):
    settings=copy.deepcopy(DEFAULT)
    settings['data'].update(endpoint='IC50',units='nM',confirm_single_endpoint=True)
    settings['search'].update(update)
    with pytest.raises(ValueError):config(settings)


def test_streaming_csv_safety_roundtrip_and_checksum_validation(tmp_path):
    path=tmp_path/'safe.csv'
    with CSVOutput(path,['name','smiles'],['name','smiles'],{}) as output:
        output.row({'name':'=formula','smiles':'CCO'})
        output.row({'name':"'original",'smiles':'CCN'})
    with CSVInput(path) as source:assert list(source.records())==[{'name':'=formula','smiles':'CCO'},{'name':"'original",'smiles':'CCN'}]
    with path.open('a',encoding='utf-8') as stream:stream.write('changed,CCC\n')
    with pytest.raises(ValueError,match='checksum'):CSVInput(path)


def test_progress_one_status_line_under_rotating_ascii_and_no_log_list():
    stream=io.StringIO();console=Console(file=stream,width=90)
    with QsarProgress(console) as panel:
        for i in range(80):panel.update({'phase':'training','model':'Ridge','feature':'ECFP','completed':i+1,'total':80})
        capture=io.StringIO();other=Console(file=capture,width=90)
        other.print(panel.frame())
        rendered=capture.getvalue()
        assert '80/80' in rendered and 'Ridge' in rendered and 'C' in rendered and 'N' in rendered
        assert '79/80' not in rendered
    assert stream.getvalue().count('QSAR:')==1


def test_molecule_projection_changes_while_status_remains_single(monkeypatch):
    from src.ui import qsar_progress
    clock=iter([0,1,4]);monkeypatch.setattr(qsar_progress.time,'monotonic',lambda:next(clock))
    console=Console(file=io.StringIO(),width=90)
    panel=QsarProgress(console);panel.message='Training · Ridge · ECFP · 1/5'
    rendered=[]
    for _ in range(2):
        output=io.StringIO();Console(file=output,width=90).print(panel.frame());rendered.append(output.getvalue())
    assert rendered[0]!=rendered[1]
    assert all(text.count('Training')==1 for text in rendered)


def test_file_prediction_loads_once_and_never_batches_entire_library(tmp_path,monkeypatch):
    from src.qsar import worker
    source=tmp_path/'candidates.jsonl';output=tmp_path/'predictions.jsonl'
    source.write_text(''.join(json.dumps({'row_id':i,'smiles':'CCO'})+'\n' for i in range(1,101)),encoding='utf-8')
    loads=[];sizes=[]
    def load(request):loads.append(request);return ('model',{}, {})
    def batch(request,progress,loaded=None):
        assert loaded[0]=='model';sizes.append(len(request['smiles']))
        return {'predictions':[{'status':'success','value':.7} for s in request['smiles']]}
    monkeypatch.setattr(worker,'load_model',load);monkeypatch.setattr(worker,'predict',batch)
    events=[]
    result=predict_file({'input_file':str(source),'output_file':str(output),'row_count':100,'batch_size':16},lambda phase,**values:events.append(values))
    assert len(loads)==1 and max(sizes)<=16 and sum(sizes)==100
    assert result['row_count']==100 and events[-1]['completed']==100
    assert len(output.read_text(encoding='utf-8').splitlines())==100


def test_streaming_interrupt_does_not_publish_successful_run(tmp_path,monkeypatch):
    from src.qsar import workflow as q
    from src.core.calculation_cache import atomic_json
    bundle=tmp_path/'bundle';bundle.mkdir()
    (bundle/'model.pkl').write_bytes(b'never loaded')
    atomic_json(bundle/'metadata.json',{'schema':1,'kind':'dockscreen_qsar_model','endpoint':'IC50','output_units':'nM'})
    atomic_json(bundle/'MANIFEST.json',{'schema':1,'files':{n:file_sha(bundle/n) for n in ('model.pkl','metadata.json')}})
    source=tmp_path/'library.csv';source.write_text('name,smiles\na,CCO\n',encoding='utf-8')
    def stop(*args,**kwargs):raise KeyboardInterrupt()
    monkeypatch.setattr(q,'invoke',stop)
    with pytest.raises(KeyboardInterrupt):q.screen(tmp_path,source,bundle,trusted_model=True)
    assert not list((tmp_path/'output/runs').glob('qsar-screen-*'))
    stage,=(tmp_path/'output/runs').glob('.qsar-screen-*.incomplete')
    assert json.loads((stage/'qsar/status.json').read_text(encoding='utf-8'))['status']=='cancelled'
    assert source.read_text(encoding='utf-8')=='name,smiles\na,CCO\n'
