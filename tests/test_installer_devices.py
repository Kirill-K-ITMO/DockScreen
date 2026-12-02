"""Build selection and resolver integrity, without changing any environment."""
from pathlib import Path
import sys

import pytest

from scripts import install, install_qsar


@pytest.mark.parametrize('build',['cpu','cu132'])
def test_build_selection_is_one_normal_resolver_transaction(tmp_path,monkeypatch,build):
    calls=[]
    class Builder:
        def __init__(self,**kwargs):pass
        def create(self,path): path.mkdir()
    monkeypatch.setattr(install.venv,'EnvBuilder',Builder)
    # This orchestration test has no interpreter; destination safety has its
    # own native-junction and scheme regression tests.
    monkeypatch.setattr(install,'assert_install_destinations',lambda *args:None)
    monkeypatch.setattr(install,'command',lambda args:calls.append([str(a) for a in args]))
    lock=tmp_path/'lock.txt';lock.write_text('torch==2.15.0\n')
    install.install_environment(tmp_path/'.venv',['torch==2.15.0','admet-ai==2.0.1'],constraints=lock,torch_build=build)
    assert len(calls)==2
    assert f'torch==2.15.0+{build}' in calls[0]
    assert '--constraint' in calls[0] and str(lock) in calls[0]
    assert '--no-deps' not in calls[0]
    assert calls[0][calls[0].index('--extra-index-url')+1] == f'https://download.pytorch.org/whl/{build}'
    assert calls[1][-2:]==['pip','check']


def test_installed_torch_local_build_must_match():
    import importlib.metadata as md
    if not any(d.metadata['Name'].lower()=='torch' for d in md.distributions()):pytest.skip('requires installed torch metadata')
    actual=md.version('torch')
    assert install.installed_pins_match(sys.executable,['torch=='+actual])
    assert not install.installed_pins_match(sys.executable,['torch=='+actual.split('+')[0]+'+incorrectbuild'])
    assert install.installed_pins_match(sys.executable,['absent-optional-package==1'],optional=True)
    assert not install.installed_pins_match(sys.executable,['absent-optional-package==1'])


def test_legacy_qsar_build_conflict_not_hidden_by_version_match(tmp_path,monkeypatch):
    python=tmp_path/'Scripts/python.exe';python.parent.mkdir();python.touch()
    plan={'folder':tmp_path,'python':python,'profile':{'version':'4.0.1','commit':'abc'},'pins':['torch==2.15.0'],
          'lock':None,'source':'qsartuna @ git+https://example.invalid/repo@abc','profile_sha256':'p','constraints_sha256':'c'}
    (tmp_path/'dockscreen-qsar.json').write_text('{"profile_sha256":"p","constraints_sha256":"c"}')
    seen=[]
    monkeypatch.setattr(install_qsar,'installed_pins_match',lambda python,pins:seen.extend(pins) or False)
    with pytest.raises(ValueError,match='pins differ'):
        install_qsar.install_prepared(plan,torch_build='cu132')
    assert seen==['torch==2.15.0+cu132']
