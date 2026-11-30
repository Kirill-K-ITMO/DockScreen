import io
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import zipfile

import pytest
from rich.console import Console

from src.core.calculation_cache import atomic_json
from src.qsar import workflow as q
from src.qsar.admet_filter import filter_library,rejection_reasons,validate_filters
from src.qsar.csv_stream import CSVInput,file_sha
from src.qsar.screening_results import distribution,docking_candidates,prepare_docking,load_distribution
from src.qsar import screening_menu


class Terminal:
    def __init__(self,answers):self.answers=iter(answers);self.prompts=[];self.messages=[]
    def input(self,prompt):self.prompts.append(prompt);return next(self.answers)
    def print(self,message,*args,**kwargs):self.messages.append(str(message))


@pytest.mark.parametrize('values,expected',[
    ({'Bioavailability_Ma':.3,'DILI':.85,'ClinTox':.85},[]),
    ({'Bioavailability_Ma':.299,'DILI':.85,'ClinTox':.85},['Bioavailability_Ma']),
    ({'Bioavailability_Ma':.3,'DILI':.851,'ClinTox':.85},['DILI']),
    ({'Bioavailability_Ma':.3,'DILI':None,'ClinTox':.85},['DILI']),
    ({'Bioavailability_Ma':float('nan'),'DILI':.1,'ClinTox':.85},['Bioavailability_Ma']),
])
def test_inclusive_admet_thresholds_and_missing_values(values,expected):
    reasons=rejection_reasons({'status':'success','values':values},{'Bioavailability_Ma':.3,'DILI':.85,'ClinTox':.85})
    assert len(reasons)==len(expected)
    assert all(any(key in reason for reason in reasons) for key in expected)


@pytest.mark.parametrize('filters',[{}, {'unknown':.5},{'DILI':True},{'DILI':float('inf')},{'DILI':-1},{'DILI':1.1}])
def test_bad_filters_rejected(filters):
    with pytest.raises(ValueError):validate_filters(filters)


@pytest.fixture
def admet_backend(tmp_path,monkeypatch):
    from src.admet import pipeline
    python=tmp_path/'python.exe';python.write_bytes(b'fake, never executed')
    calls=[]
    def invoke(python,request,timeout,work):
        calls.append(request['action'])
        provenance={'metadata':{'version':'test'},'endpoints':{key:{} for key in ('Bioavailability_Ma','DILI','ClinTox')}}
        if request['action']=='predict_file':
            with Path(request['input_file']).open(encoding='utf-8') as source,Path(request['output_file']).open('w',encoding='utf-8') as output:
                for line in source:
                    smiles=json.loads(line)['smiles']
                    values={'Bioavailability_Ma':.3,'DILI':.85,'ClinTox':.85}
                    if smiles=='CCN':values['DILI']=.9
                    output.write(json.dumps({'smiles':smiles,'status':'success','values':values})+'\n')
        return provenance
    monkeypatch.setattr(pipeline,'_invoke',invoke)
    return python,calls


def test_admet_streaming_cache_duplicate_ids_audit_and_export(tmp_path,admet_backend):
    from src.core.project import ProjectUtils
    python,calls=admet_backend
    source=tmp_path/'input.csv'
    source.write_text('name,smiles\n=HYPERLINK("bad"),CCO\nsame,CCO\nsame,CCN\nbad,broken\n',encoding='utf-8')
    original=file_sha(source)
    result=filter_library(tmp_path,source,{'Bioavailability_Ma':.3,'DILI':.85,'ClinTox':.85},python=python)
    assert result['selected_rows']==2 and result['filtered_rows']==1 and result['failed_rows']==1
    assert result['unique_structures']==2 and calls==['probe','predict_file']
    run=Path(result['directory'])
    with CSVInput(run/'qsar/admet_filter_audit.csv') as table:rows=list(table.records())
    assert [r['row_id'] for r in rows]==['1','2','3','4']
    assert rows[0]['name'].startswith('=HYPERLINK') and rows[2]['status']=='filtered' and rows[3]['status']=='failed'
    assert '\'=HYPERLINK' in (run/'qsar/admet_filter_audit.csv').read_text(encoding='utf-8')
    again=filter_library(tmp_path,source,{'DILI':.85},python=python)
    assert again['cache_hits']==2 and calls==['probe','predict_file','probe']
    assert file_sha(source)==original
    archive=ProjectUtils(tmp_path).export_results_to_zip(output_file=tmp_path/'results.zip',run_dir=run,include_docking_pdbqt=False)
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert 'run/qsar/admet_filter_audit.csv' in z.namelist()
        assert 'run/qsar/filter_settings.json' in z.namelist()


def test_missing_admet_does_not_start_or_change_source(tmp_path):
    source=tmp_path/'input.csv';source.write_text('name,smiles\na,CCO\n',encoding='utf-8')
    original=file_sha(source)
    with pytest.raises(RuntimeError,match='ADMET environment unavailable'):filter_library(tmp_path,source,{'DILI':.85})
    assert file_sha(source)==original and not (tmp_path/'output').exists()


def test_interrupted_admet_is_not_published(tmp_path,admet_backend,monkeypatch):
    from src.admet import pipeline
    python,_=admet_backend
    def stop(*args,**kwargs):raise KeyboardInterrupt()
    monkeypatch.setattr(pipeline,'_invoke',stop)
    source=tmp_path/'input.csv';source.write_text('name,smiles\na,CCO\n',encoding='utf-8')
    with pytest.raises(KeyboardInterrupt):filter_library(tmp_path,source,{'DILI':.85},python=python)
    assert not list((tmp_path/'output/runs').glob('qsar-prefilter-*'))
    stage,=(tmp_path/'output/runs').glob('.*.incomplete')
    assert q.load(stage/'qsar/status.json')['status']=='cancelled'


def test_score_distribution_boundaries_without_gaps():
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE rows(status TEXT,score REAL)')
        scores=[0,.1,.3,.7,.8,.9,.905,1]
        db.executemany('INSERT INTO rows VALUES (?,?)',[('success',v) for v in scores]+[('prediction_failed',None)])
        result=distribution(db,True)
    assert sum(b['count'] for b in result['bins'])==8
    assert result['bins'][9]['count']==3 and result['bins'][0]['count']==1
    assert sum(b['fraction'] for b in result['bins'])==pytest.approx(1)


@pytest.mark.parametrize('scores',[[],[7.0,7.0],[-10,0,5,10]])
def test_regression_distributions_count_every_success(scores):
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE rows(status TEXT,score REAL)')
        db.executemany('INSERT INTO rows VALUES (?,?)',[('success',v) for v in scores])
        result=distribution(db,False)
    assert sum(b['count'] for b in result['bins'])==len(scores)
    assert len(result['bins'])==(0 if not scores else 1 if len(set(scores))==1 else 10)


@pytest.fixture
def screen(tmp_path,monkeypatch):
    bundle=tmp_path/'model';bundle.mkdir()
    (bundle/'model.pkl').write_bytes(b'not deserialized')
    atomic_json(bundle/'metadata.json',{'schema':1,'kind':'dockscreen_qsar_model','task':'classification','endpoint':'MIF inhibition',
        'output_units':'classifier_score_0_1','classification':{'decision_threshold':.5}})
    atomic_json(bundle/'MANIFEST.json',{'schema':1,'files':{n:file_sha(bundle/n) for n in ('model.pkl','metadata.json')}})
    source=tmp_path/'library.csv';source.write_text('name,smiles\nsame,CCO\nsame,CCN\nc,CCC\nbad,broken\n',encoding='utf-8')
    calls=[]
    def invoke(root,directory,payload,**kwargs):
        calls.append(payload['action'])
        with Path(payload['output_file']).open('w',encoding='utf-8') as stream:
            for i,value in enumerate([.75,.8,.6],1):stream.write(json.dumps({'row_id':i,'status':'success','value':value})+'\n')
        return {'provenance':{}}
    monkeypatch.setattr(q,'invoke',invoke)
    result=q.screen(tmp_path,source,bundle,trusted_model=True,threshold=.7,threshold_direction='max')
    return tmp_path,Path(result['directory']),source,calls


def test_docking_selection_preserves_prior_selection_and_saved_labels(screen):
    root,run,source,calls=screen;original=file_sha(source)
    rows=q.load(run/'qsar/rows.json')
    assert rows[2]['predicted_class']=='active' and not rows[2]['selected']
    # A more permissive docking threshold must not silently reintroduce row 3.
    preview=docking_candidates(root,run,.5)
    assert preview['selected_rows']==2
    chosen=prepare_docking(root,run,.75,expected_sha=preview['source_sha256'])
    with CSVInput(chosen['library']) as table:rows=list(table.records())
    assert [r['row_id'] for r in rows]==['1','2'] and rows[0]['name']==rows[1]['name']
    assert calls==['predict_file'] and file_sha(source)==original
    assert (run/'qsar/score_distribution.csv.notes.json').is_file()
    assert load_distribution(root,run)['successful_rows']==3


def test_changed_preview_and_empty_selection_rejected(screen):
    root,run,_,_=screen
    with pytest.raises(ValueError,match='changed after preview'):prepare_docking(root,run,.75,expected_sha='bad-hash')
    with pytest.raises(ValueError,match='No molecules'):prepare_docking(root,run,1)
    with pytest.raises(ValueError):docking_candidates(root,run,.5,'min')
    assert not list((root/'output/runs').glob('qsar-docking-selection-*'))


def test_old_screenings_can_build_distribution_and_release_windows_database(screen):
    root,run,_,calls=screen
    summary=q.load(run/'summary.json');summary.pop('score_distribution');atomic_json(run/'summary.json',summary)
    before=file_sha(run/'qsar/predictions.csv')
    result=load_distribution(root,run)
    assert result['successful_rows']==3 and sum(b['count'] for b in result['bins'])==3
    assert not list((run/'qsar').glob('distribution-*'))
    assert file_sha(run/'qsar/predictions.csv')==before and calls==['predict_file']


def test_review_cancel_and_change_threshold_then_explicit_docking(screen):
    root,run,_,calls=screen;docking=[]
    terminal=Terminal(['1','','.99','','.75','n','','.8','y'])
    result=screening_menu.review(root,run,terminal,docking_callback=lambda path,meta:docking.append((path,meta)))
    assert result['selected_rows']==1 and len(docking)==1 and calls==['predict_file']
    assert sum('proceed to docking setup' in prompt for prompt in terminal.prompts)==2
    cancelled=Terminal(['0'])
    assert screening_menu.review(root,run,cancelled,docking_callback=lambda *a:pytest.fail('Unexpected docking')) is None


def test_admet_opt_out_does_not_invoke_backend(tmp_path,monkeypatch):
    monkeypatch.setattr('src.qsar.admet_filter.filter_library',lambda *a,**k:pytest.fail('Unexpected ADMET'))
    source=tmp_path/'input.csv';columns={'smiles_column':'smiles'}
    assert screening_menu.optional_admet(tmp_path,source,columns,Terminal(['n']))==(source,columns,None)
    assert screening_menu.optional_admet(tmp_path,source,columns,Terminal(['y','n','n','n']))==(source,columns,None)


def test_short_confirmations_and_numeric_retry():
    from src.ui.prompts import confirm
    terminal=Terminal(['invalid','yes','no','','nan','1.1','.3'])
    assert confirm(terminal,'Proceed?')
    assert not confirm(terminal,'Proceed?')
    assert confirm(terminal,'Proceed?',default=True)
    assert screening_menu.number(terminal,'Score',.5)==.3
    assert all('yes/no' not in prompt for prompt in terminal.prompts)


def test_optimized_cache_keys_are_identical_to_existing_admet_cache():
    from src.qsar.admet_filter import cache_key_function
    from src.core.calculation_cache import fingerprint
    policy={'x':'стерео'};provenance={'endpoints':{'DILI':{'type':'classification'}}}
    key=cache_key_function(policy,provenance)
    for identity in ('abc','different-identity'):
        assert key(identity)==fingerprint({'policy':policy,'provenance':provenance,'structure_id':identity})


def test_prefilter_original_source_ids_survive_qsar_and_docking(screen):
    root,run,source,calls=screen
    source.write_text('row_id,source_id,name,smiles\n17,user-A,same,CCO\n91,user-B,same,CCN\n100,user-C,c,CCC\n',encoding='utf-8')
    model=root/'model'
    result=q.screen(root,source,model,trusted_model=True,id_column='row_id')
    chosen=prepare_docking(root,result['directory'],.75)
    with CSVInput(chosen['library']) as reader:rows=list(reader.records())
    assert [r['source_id'] for r in rows]==['17','91']
    assert [r['original_source_id'] for r in rows]==['user-A','user-B']


def test_admet_file_worker_one_model_and_bounded_batches(tmp_path,monkeypatch):
    from src.admet import worker
    source=tmp_path/'input.jsonl';output=tmp_path/'output.jsonl'
    source.write_text(''.join(json.dumps({'smiles':'C'*i})+'\n' for i in range(1,18)),encoding='utf-8')
    loads=[];sizes=[]
    monkeypatch.setattr(worker,'load_model',lambda:loads.append(1) or 'model')
    def predict(request,provenance,progress_path=None,*,model=None):
        assert model=='model';sizes.append(len(request['smiles']))
        return {'predictions':{s:{'status':'success','values':{'DILI':.1}} for s in request['smiles']}}
    monkeypatch.setattr(worker,'predict',predict)
    result=worker.predict_file({'input_file':str(source),'output_file':str(output),'row_count':17,'batch_size':4},{})
    assert loads==[1] and max(sizes)==4 and sum(sizes)==17 and result['predicted_structures']==17


def test_docking_setup_uses_handoff_library_and_still_requires_confirmation(screen,monkeypatch):
    from src.ui.docking_menu import docking_menu
    from src.core import preflight
    root,run,_,_=screen
    chosen=prepare_docking(root,run,.75)
    (root/'data').mkdir();(root/'data/ligands.csv').write_text('name,smiles\nuntouched,CCC\n',encoding='utf-8')
    original=file_sha(root/'data/ligands.csv');seen=[]
    def check(*args,**kwargs):seen.append(kwargs['rows']);return SimpleNamespace(ready=True)
    monkeypatch.setattr(preflight,'check_run',check);monkeypatch.setattr(preflight,'display',lambda *a:None)
    docker=SimpleNamespace(get_targets=lambda:[{'id':'R'}],get_config=lambda _: {})
    terminal=Terminal(['1','','','1','n','n'])
    docking_menu(SimpleNamespace(project_root=root,docker=docker),terminal,library_path=chosen['library'],source_metadata=chosen)
    assert len(seen)==1 and len(seen[0])==2
    assert not any('SMILES: numbers' in prompt for prompt in terminal.prompts)
    assert any('Start docking?' in prompt for prompt in terminal.prompts)
    assert file_sha(root/'data/ligands.csv')==original


def test_saved_screening_menu_does_not_request_model_or_training(screen,monkeypatch):
    from src.qsar.interface import menu
    root,run,_,calls=screen
    terminal=Terminal(['7',str(run),'0'])
    menu(root,terminal,docking_callback=lambda *a:pytest.fail('Docking not chosen'))
    assert calls==['predict_file']
    assert not any('model bundle' in prompt.lower() for prompt in terminal.prompts)
