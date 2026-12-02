"""Installer coordination: no network and no package installation in these tests."""
import importlib.util
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def dependency_lock_fixture(tmp_path):
    (tmp_path/'settings').mkdir(exist_ok=True)
    (tmp_path/'settings/docking-admet-lock-windows-py312.txt').write_text('# test fixture\n')


def installer():
    spec=importlib.util.spec_from_file_location('unified_installer_test',ROOT/'scripts/install.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('flags,admet,qsar',[([],False,False),(['--qsar'],False,True),
    (['--admet'],True,False),(['--all'],True,True),(['--all','--test','--update-existing'],True,True)])
def test_unified_plan_selects_components_and_passes_options(tmp_path,monkeypatch,flags,admet,qsar):
    install=installer()
    from scripts import install_qsar
    monkeypatch.setattr(install,'ROOT',tmp_path)
    monkeypatch.setattr(install,'dependency_groups',lambda:{'docking':['rdkit==1'],'admet':['torch==2'],'test':['pytest==3']})
    calls=[]
    monkeypatch.setattr(install,'install_environment',lambda folder,pins,**kwargs:calls.append((folder.name,pins,kwargs)))
    monkeypatch.setattr(install_qsar,'prepare_plan',lambda root:{'folder':root/'.venv-qsar'})
    monkeypatch.setattr(install_qsar,'install_prepared',lambda plan,**kwargs:calls.append((plan['folder'].name,None,kwargs)))
    assert install.main([*flags,'--dry-run'])==0
    assert [c[0] for c in calls]==['.venv']+(['.venv-qsar'] if qsar else [])
    assert ('torch==2' in calls[0][1]) == admet
    assert all(c[2]['dry_run'] for c in calls)
    assert all(c[2]['update_existing']==('--update-existing' in flags) for c in calls)
    assert ('pytest==3' in calls[0][1])==('--test' in flags)


def test_interactive_install_asks_for_both_optional_components(tmp_path,monkeypatch):
    install=installer()
    from scripts import install_qsar
    monkeypatch.setattr(install,'ROOT',tmp_path)
    answers=iter(['n','y']);questions=[];calls=[]
    def answer(question): questions.append(question);return next(answers)
    monkeypatch.setattr('builtins.input',answer)
    monkeypatch.setattr(install,'install_environment',lambda folder,*args,**kwargs:calls.append(folder.name))
    monkeypatch.setattr(install_qsar,'prepare_plan',lambda root:{'folder':root/'.venv-qsar'})
    monkeypatch.setattr(install_qsar,'install_prepared',lambda plan,**kwargs:calls.append(plan['folder'].name))
    assert install.main(['--interactive'])==0
    assert len(questions)==2 and 'ADMET' in questions[0] and 'QSARtuna' in questions[1]
    assert calls==['.venv','.venv-qsar']


def test_shared_qsar_destination_rejects_whole_plan_before_any_install(tmp_path,monkeypatch):
    install=installer();original=Path.lstat
    monkeypatch.setattr(install,'ROOT',tmp_path)
    def reparse(path,*args,**kwargs):
        if path==tmp_path/'.venv-qsar': return SimpleNamespace(st_mode=stat.S_IFDIR,st_file_attributes=0x400)
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'lstat',reparse)
    def prohibited(*args,**kwargs): raise AssertionError('A destination changed before the shared QSAR path was rejected')
    monkeypatch.setattr(install,'install_environment',prohibited)
    assert install.main(['--all'])==1
    assert not (tmp_path/'.venv').exists()


def test_qsar_profile_failure_stops_before_base_install(tmp_path,monkeypatch):
    install=installer();monkeypatch.setattr(install,'ROOT',tmp_path)
    def prohibited(*args,**kwargs): raise AssertionError('Base install ran before the missing profile was detected')
    monkeypatch.setattr(install,'install_environment',prohibited)
    assert install.main(['--qsar'])==1
    assert not (tmp_path/'.venv').exists()


def test_complete_dry_run_does_not_execute_commands_create_envs_or_prompt(monkeypatch):
    install=installer()
    from scripts import install_qsar
    def prohibited(*args,**kwargs): raise AssertionError('Dry run performed work')
    monkeypatch.setattr(install,'command',prohibited)
    monkeypatch.setattr(install_qsar,'command',prohibited)
    monkeypatch.setattr(install.venv,'EnvBuilder',prohibited)
    monkeypatch.setattr(install.subprocess,'run',prohibited)
    monkeypatch.setattr(install.subprocess,'check_output',prohibited)
    monkeypatch.setattr('builtins.input',prohibited)
    assert install.main(['--all','--interactive','--dry-run'])==0
