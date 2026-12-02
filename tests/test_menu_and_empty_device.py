"""E4/E5 contracts: preserve interpreter options and non-execution provenance."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import pytest
from src.core.calculation_cache import atomic_json
from src.core.torch_device import save_device
from src.qsar import workflow as q, interface, screening_menu

def bundle(path):
    path.mkdir()
    (path/'model.pkl').write_bytes(b'Not deserialized')
    atomic_json(path/'metadata.json',{'schema':1,'kind':'dockscreen_qsar_model','endpoint':'IC50','output_units':'nM'})
    atomic_json(path/'MANIFEST.json',{'schema':1,'files':{n:q.sha(path/n) for n in ('metadata.json','model.pkl')}})
    return path

@pytest.mark.parametrize('content',['name,smiles\n','name,smiles\nbad,not_a_smiles\n'])
@pytest.mark.parametrize('mode',['cpu','auto','gpu'])
def test_nonexecuted_screen_records_policy_without_loading_backend(tmp_path,monkeypatch,content,mode):
    source=tmp_path/'input.csv';source.write_text(content)
    model=bundle(tmp_path/'model')
    save_device(tmp_path,mode)
    monkeypatch.setattr(q,'invoke',lambda *a,**k:pytest.fail('No valid rows; backend must not run'))
    expected={'requested':mode,'device':None,'execution':'not_executed'}
    if content=='name,smiles\n':
        # Empty CSVs retain the established rejection contract, with an audit.
        with pytest.raises(ValueError,match='CSV has no data rows'):
            q.screen(tmp_path,source,model,trusted_model=True)
        status=next((tmp_path/'output/runs').glob('*/qsar/status.json'))
        assert q.load(status)['status']=='failed' and q.load(status)['torch_device']==expected
        return
    result=q.screen(tmp_path,source,model,trusted_model=True)
    assert result['torch_device']==expected and result['prediction_provenance'] is None
    assert q.load(Path(result['directory'])/'qsar/status.json')['torch_device']==expected

def test_cli_menu_preserves_relative_interpreters_and_timeout(tmp_path,monkeypatch):
    import main
    captured={}
    monkeypatch.setattr(interface,'menu',lambda root,console,**kw:captured.update(kw))
    monkeypatch.setattr('src.core.preflight.check_dependencies',lambda:SimpleNamespace(ready=True))
    monkeypatch.setattr(sys,'argv',['main.py','--project',str(tmp_path),'--qsar-menu',
        '--qsar-python','old-qsar/python.exe','--admet-python','old-admet/python.exe','--qsar-timeout','123'])
    assert main.main()==0
    assert captured['qsar_python']==tmp_path/'old-qsar/python.exe'
    assert captured['admet_python']==tmp_path/'old-admet/python.exe'
    assert captured['qsar_timeout']==123

def test_admet_menu_option_reaches_actual_filter(tmp_path,monkeypatch):
    answers=iter(['y','y','','n','n','y'])
    console=SimpleNamespace(input=lambda *a:next(answers),print=lambda *a,**k:None)
    chosen=tmp_path/'legacy/python.exe';seen={}
    def filter_call(*args,**kwargs):
        seen.update(kwargs)
        return {'selected_rows':1,'filtered_rows':0,'failed_rows':0,'directory':str(tmp_path),'library':str(tmp_path/'selected.csv')}
    monkeypatch.setattr('src.qsar.admet_filter.filter_library',filter_call)
    monkeypatch.setattr(interface,'monitored',lambda fn,*a,**k:fn(*a,**{n:v for n,v in k.items() if n!='console'}))
    screening_menu.optional_admet(tmp_path,tmp_path/'input.csv',{'smiles_column':'smiles'},console,python=chosen)
    assert seen['python']==chosen
