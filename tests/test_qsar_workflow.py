import copy
import csv
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import zipfile

import pytest
from rich.console import Console

from src.qsar import workflow as q
from src.qsar.data import DEFAULT
from src.core.calculation_cache import atomic_json


@pytest.fixture
def prepared(tmp_path):
    dataset=tmp_path/'training.csv'
    with dataset.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.writer(stream);writer.writerow(['name','smiles','activity'])
        writer.writerows(('same','C'*i,i+1) for i in range(1,25))
    settings=copy.deepcopy(DEFAULT)
    settings['data'].update(endpoint='IC50',units='nM',confirm_single_endpoint=True)
    config=tmp_path/'settings.json'
    config.write_text(json.dumps(settings),encoding='utf-8')
    result=q.prepare_training(tmp_path,dataset,config)
    assert result['ready_to_train']
    return tmp_path,Path(result['directory']),dataset


def model_bundle(path):
    path.mkdir(parents=True)
    (path/'model.pkl').write_bytes(b'unit-test-placeholder: never deserialized')
    meta={'schema':1,'kind':'dockscreen_qsar_model','endpoint':'IC50','output_units':'nM'}
    atomic_json(path/'metadata.json',meta)
    atomic_json(path/'MANIFEST.json',{'schema':1,'files':{n:q.sha(path/n) for n in ('model.pkl','metadata.json')}})
    return path


@pytest.fixture
def backend(monkeypatch):
    calls=[]
    def fake(root,directory,payload,**kwargs):
        calls.append(payload)
        if payload['action']=='train':
            assert not {s['sample_id'] for s in payload['samples']} & set(payload['splits']['test_ids'])
            out=Path(payload['output_dir'])
            models=[]
            for position,name in enumerate(('Ridge','RandomForestRegressor'),1):
                model_bundle(out/name/'model')
                models.append({'model_id':name,'status':'success','features':'ECFP','pooled_outer_cv':{'rmse':position},
                    'rmse_mean':position,'rmse_std':.1,'mae_mean':position*.9,'mae_std':.2,'r2_mean':.1,'r2_std':.1,
                    'seconds':1.5,'oof_predictions':[{'sample_id':payload['samples'][0]['sample_id'],'outer_fold':0,'actual':2,'predicted':3}]})
            return {'models':models,'recommended_model':'Ridge','recommendation_rule':'lowest nested CV RMSE','provenance':{}}
        if (directory/'selection.json').exists():
            assert q.load(directory/'selection.json')['status']=='selected'
        if payload['action']=='predict_file':
            with Path(payload['input_file']).open(encoding='utf-8') as source,Path(payload['output_file']).open('w',encoding='utf-8') as target:
                for line in source:
                    row=json.loads(line)
                    target.write(json.dumps({'row_id':row['row_id'],'status':'success','value':float(len(row['smiles']))})+'\n')
            return {'row_count':payload['row_count'],'provenance':{}}
        return {'predictions':[{'status':'success','value':float(len(s))} for s in payload['smiles']]}
    monkeypatch.setattr(q,'invoke',fake)
    return calls


def test_selection_can_override_before_test_but_not_after(prepared, backend):
    root,run,source=prepared
    original=source.read_bytes()
    result=q.train_models(root,run)
    assert result['recommended_model']=='Ridge' and len(backend)==1
    selected=q.select_model(root,run,'RandomForestRegressor')
    assert selected['override'] and selected['held_out_test']['n']>0
    assert len(backend)==2
    assert q.select_model(root,run,'RandomForestRegressor')==selected
    with pytest.raises(ValueError,match='locked'):
        q.select_model(root,run,'Ridge')
    assert source.read_bytes()==original and len(backend)==2


def test_prepared_snapshot_tampering_rejected_before_worker(prepared, backend):
    root,run,_=prepared
    path=run/'qsar/samples.json'
    samples=q.load(path);samples[0]['target']=999
    atomic_json(path,samples)
    with pytest.raises(ValueError,match='snapshot changed'):
        q.train_models(root,run)
    assert not backend


def test_screen_retains_invalid_rows_ids_duplicates_and_safe_csv(prepared, backend):
    root,run,_=prepared
    q.train_models(root,run)
    model=q.select_model(root,run)['model_bundle']
    file=root/'library.csv'
    file.write_text('row_id,name,smiles\n40,=formula,CCO\n41,same,invalid\n42,same,CCN\n43,same,CCCCC\n44,same,CCO\n',encoding='utf-8')
    original=file.read_bytes()
    result=q.screen(root,file,model,trusted_model=True,threshold=3,threshold_direction='max',top_n=2,rank_direction='max')
    output=Path(result['directory'])/'qsar'
    rows=q.load(output/'rows.json')
    assert len(rows)==5 and result['failed_rows']==1 and result['selected_rows']==2
    assert rows[1]['status']=='excluded' and rows[1]['reasons']
    assert [r['source_id'] for r in rows]==['40','41','42','43','44']
    assert [r['row_id'] for r in rows if r['selected']]==[1,4]
    assert rows[0]['predicted_activity']==rows[-1]['predicted_activity']
    assert "'=formula" in (output/'predictions.csv').read_text(encoding='utf-8')
    assert file.read_bytes()==original
    assert all(c['action'] in ('train','predict','predict_file') for c in backend)


@pytest.mark.parametrize('options',[{'threshold':float('nan'),'threshold_direction':'max'}, {'threshold':3},
    {'top_n':2},{'top_n':0,'rank_direction':'min'},{'rank_direction':'max'}])
def test_screen_settings_errors_are_explicit(tmp_path, options):
    bundle=model_bundle(tmp_path/'bundle')
    with pytest.raises(ValueError): q.screen(tmp_path,tmp_path/'missing.csv',bundle,trusted_model=True,**options)


def test_untrusted_or_tampered_bundle_never_loaded(tmp_path):
    with pytest.raises(ValueError,match='execute code'):
        q.screen(tmp_path,'unused','unused')
    bundle=model_bundle(tmp_path/'bundle')
    (bundle/'model.pkl').write_bytes(b'changed')
    with pytest.raises(ValueError,match='hash mismatch'):
        q.screen(tmp_path,'unused',bundle,trusted_model=True)
    atomic_json(bundle/'MANIFEST.json',{'schema':1,'files':{'../secret':'abc'}})
    with pytest.raises(ValueError,match='manifest'): q.check_bundle(bundle)


def test_existing_zip_export_contains_model_settings_and_safe_tables(prepared, backend):
    from src.core.project import ProjectUtils
    root,run,_=prepared
    q.train_models(root,run);q.select_model(root,run)
    archive=ProjectUtils(root).export_results_to_zip(output_file=root/'results.zip',run_dir=run,include_docking_pdbqt=False)
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        names=z.namelist()
        assert any(n.endswith('model.pkl') for n in names)
        assert 'run/qsar/selection.json' in names and 'run/qsar/splits.json' in names
        assert not any('.venv' in n or '.operation.lock' in n for n in names)


def test_missing_backend_does_not_run_anything(tmp_path):
    from src.qsar.runtime import invoke
    with pytest.raises(RuntimeError,match='unavailable'):
        invoke(tmp_path,tmp_path,{'action':'probe'},python=tmp_path/'missing-python')
    assert not (tmp_path/'runtime').exists()


def test_menu_template_and_main_cli_do_not_need_qsartuna(tmp_path, monkeypatch):
    from src.qsar.interface import menu
    answers=iter(['1',''])
    output=io.StringIO()
    terminal=Console(file=output,force_terminal=False,color_system=None)
    terminal.input=lambda *a:next(answers)
    menu(tmp_path,terminal)
    assert (tmp_path/'settings/QSAR_TRAINING.json').exists()
    import main
    monkeypatch.setattr(sys,'argv',['main.py','--project',str(tmp_path),'--qsar-template','settings/other.json'])
    assert main.main()==0
    assert not (tmp_path/'.venv-qsar').exists()


def test_main_menu_contains_qsar(tmp_path, monkeypatch):
    from src.ui import application
    output=io.StringIO()
    monkeypatch.setattr(application,'console',Console(file=output,force_terminal=False,color_system=None))
    app=application.DockScreenApp.__new__(application.DockScreenApp)
    app.project_root=tmp_path
    app.show_menu()
    assert 'QSARtuna' in output.getvalue() and '18' in output.getvalue()


def test_prepared_regression_run_before_task_field_remains_trainable(prepared,backend):
    root,run,_=prepared
    settings=q.load(run/'qsar/settings.json')
    settings.pop('task'); settings.pop('classification')
    atomic_json(run/'qsar/settings.json',settings)
    manifest=q.load(run/'qsar/preparation_manifest.json')
    manifest['settings.json']=q.sha(run/'qsar/settings.json')
    atomic_json(run/'qsar/preparation_manifest.json',manifest)
    result=q.train_models(root,run)
    assert result['recommended_model']=='Ridge'
    assert q.load(run/'qsar/state.json')['status']=='trained'
