"""E1/E6 regression contracts; fixtures never install packages or use a GPU."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest
from scripts import install, install_qsar


@pytest.mark.parametrize('case',['missing_backend','wrong_commit','wrong_version','leaf_drift','missing_leaf'])
def test_existing_qsar_requires_backend_source_and_full_lock(tmp_path,monkeypatch,case):
    plan,commands=retention_fixture(tmp_path,monkeypatch,case)
    with pytest.raises(ValueError,match='QSAR'):
        install_qsar.install_prepared(plan)
    assert commands==[]


@pytest.mark.parametrize('build',['cpu','cu132'])
def test_correct_environment_is_retained_without_package_operations(tmp_path,monkeypatch,build):
    plan,commands=retention_fixture(tmp_path,monkeypatch,'healthy',build)
    assert install_qsar.install_prepared(plan,torch_build=build)==0
    assert len(commands)==1 and commands[0][-2:]==['pip','check']


def retention_fixture(tmp_path,monkeypatch,case,build='cpu'):
    metadata=tmp_path/'metadata';metadata.mkdir()
    packages={'qsartuna':'4.0.1','torch':'2.15.0+'+build,'rootpkg':'1.0','leafpkg':'1.0'}
    if case=='missing_backend':packages.pop('qsartuna')
    if case=='missing_leaf':packages.pop('leafpkg')
    if case=='wrong_version':packages['qsartuna']='4.0.2'
    if case=='leaf_drift':packages['leafpkg']='2.0'
    for name,version in packages.items():
        path=metadata/f'{name}-{version}.dist-info';path.mkdir()
        (path/'METADATA').write_text(f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n')
        if name=='qsartuna':
            (path/'direct_url.json').write_text(json.dumps({'url':'https://example.invalid/repo',
                'vcs_info':{'vcs':'git','commit_id':'wrong' if case=='wrong_commit' else 'abc'}}))
    folder=tmp_path/'.venv-qsar';python=folder/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    python.parent.mkdir(parents=True);python.touch()
    lock=tmp_path/'lock.txt';lock.write_text('torch==2.15.0\nrootpkg==1.0\nleafpkg==1.0\nqsartuna @ git+https://example.invalid/repo@abc\n')
    plan={'folder':folder,'python':python,'profile':{'version':'4.0.1','commit':'abc','source':'https://example.invalid/repo'},
        'pins':['torch==2.15.0','rootpkg==1.0'],'lock':lock,'source':'unused',
        'profile_sha256':'p','constraints_sha256':'c'}
    (folder/'dockscreen-qsar.json').write_text('{"profile_sha256":"p","constraints_sha256":"c"}')
    original=subprocess.run
    prefix='import sys;sys.path[:]=[p for p in sys.path if "site-packages" not in p];sys.path.insert(0,'+repr(str(metadata))+');'
    def run(argv,**kwargs):
        return original([sys.executable,'-B','-c',prefix+argv[3],*argv[4:]],**kwargs)
    monkeypatch.setattr(install.subprocess,'run',run)
    commands=[]
    monkeypatch.setattr(install_qsar,'command',lambda argv:commands.append(argv))
    return plan,commands


@pytest.mark.skipif(os.name!='nt',reason='Native Windows junction regression')
def test_real_site_packages_junction_rejected_before_interpreter_or_pip(tmp_path,monkeypatch):
    env=tmp_path/'.venv';(env/'Lib').mkdir(parents=True);(env/'Scripts').mkdir()
    (env/'Scripts/python.exe').touch()
    shared=tmp_path/'shared';shared.mkdir();(shared/'keep.txt').write_bytes(b'unchanged')
    link=env/'Lib/site-packages'
    # All paths are freshly generated inside this exact tmp_path.
    subprocess.run(['cmd','/c','mklink','/J',str(link),str(shared)],check=True,capture_output=True)
    assert link.is_junction()
    def prohibited(*args,**kwargs):raise AssertionError('Linked destination reached package operation')
    monkeypatch.setattr(install,'command',prohibited)
    monkeypatch.setattr(install,'installed_pins_match',prohibited)
    with pytest.raises(ValueError,match='linked'):
        install.install_environment(env,['numpy==1.26.4'],update_existing=True)
    assert (shared/'keep.txt').read_bytes()==b'unchanged'


def test_outside_pip_scheme_rejected_before_install(tmp_path,monkeypatch):
    if not hasattr(install,'assert_install_destinations'):pytest.skip('new safety mechanism')
    env=tmp_path/'.venv';env.mkdir()
    scheme={'prefix':str(env),'base_prefix':str(tmp_path),'paths':[str(tmp_path/'shared')]}
    monkeypatch.setattr(install.subprocess,'check_output',lambda *a,**k:json.dumps(scheme))
    with pytest.raises(ValueError,match='escapes'):
        install.assert_install_destinations(env,env/'python')


def test_posix_python_symlink_remains_supported(tmp_path,monkeypatch):
    if not hasattr(install,'assert_install_destinations'):pytest.skip('new safety mechanism')
    env=tmp_path/'.venv';(env/'bin').mkdir(parents=True)
    base=tmp_path/'base';base.mkdir();real=base/'python3.12';real.touch()
    launch=env/'bin/python'
    try:launch.symlink_to(real)
    except OSError:pytest.skip('Creating symlinks unavailable')
    # Host-independent policy control, no POSIX execution is claimed.
    monkeypatch.setattr(install,'IS_WINDOWS',False)
    monkeypatch.setattr(install.subprocess,'check_output',lambda *a,**k:json.dumps(
        {'prefix':str(env),'base_prefix':str(base),'paths':[str(env/'lib/python3.12/site-packages'),str(env/'bin'),str(env)]}))
    install.assert_install_destinations(env,launch)


@pytest.mark.parametrize('target',['lib','external'])
def test_posix_platlib_scheme_alias_policy_without_host_symlink_privileges(tmp_path,monkeypatch,target):
    # Host-independent destination policy control; no Linux execution claimed.
    env=tmp_path/'env';(env/'bin').mkdir(parents=True);(env/'lib').mkdir();(env/'lib64').mkdir()
    python=env/'bin/python';python.touch()
    external=tmp_path/'shared';external.mkdir()
    alias=env/'lib64'
    real_lstat,real_resolve=Path.lstat,Path.resolve
    def lstat(path,*args,**kwargs):
        if path==alias:return SimpleNamespace(st_mode=stat.S_IFLNK,st_file_attributes=0)
        return real_lstat(path,*args,**kwargs)
    def resolve(path,*args,**kwargs):
        if path==alias:return env/'lib' if target=='lib' else external
        return real_resolve(path,*args,**kwargs)
    monkeypatch.setattr(install,'IS_WINDOWS',False)
    monkeypatch.setattr(Path,'lstat',lstat);monkeypatch.setattr(Path,'resolve',resolve)
    monkeypatch.setattr(install.subprocess,'check_output',lambda *a,**k:json.dumps({
        'prefix':str(env),'base_prefix':str(tmp_path),'paths':[str(alias/'python3.12/site-packages'),str(env/'bin'),str(env)]}))
    if target=='lib':install.assert_install_destinations(env,python)
    else:
        with pytest.raises(ValueError,match='linked'):install.assert_install_destinations(env,python)
