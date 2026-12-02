"""Optional, separate QSARtuna environment. Never modifies docking/ADMET environments."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import shutil
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.install import (assert_local_environment, assert_install_destinations, command,
                            installed_pins_match, installed_source_matches, lock_pins, build_pins, TORCH_BUILDS)


def prepare_plan(root):
    """Read/validate the optional profile before any selected environment is changed."""
    root = Path(root)
    folder = root/'.venv-qsar'
    python = assert_local_environment(folder)
    profile_file = root/'settings/qsartuna_environment.json'
    profile = json.loads(profile_file.read_text(encoding='utf-8'))
    required = {'schema','python','backend','version','source','commit','requirements','cpu_torch_index'}
    if not isinstance(profile,dict) or not required <= set(profile) or profile['schema']!=1 or profile['python']!='3.12':
        raise ValueError('Invalid QSAR environment profile; expected schema 1 / Python 3.12')
    pins = profile['requirements']
    if not isinstance(pins,list) or not pins or any(not isinstance(p,str) or '==' not in p for p in pins) or not any(p.startswith('torch==') for p in pins):
        raise ValueError('QSAR profile requires exact package==version pins, including torch')
    lock_name = profile.get('constraints',{}).get(sys.platform)
    lock, lock_sha = None,None
    if lock_name:
        if not isinstance(lock_name,str) or Path(lock_name).name != lock_name: raise ValueError('Invalid constraints filename')
        lock = profile_file.parent/lock_name
        lock_sha = hashlib.sha256(lock.read_bytes()).hexdigest()
    return {'folder':folder,'python':python,'profile':profile,'pins':pins,'lock':lock,
            'profile_sha256':hashlib.sha256(profile_file.read_bytes()).hexdigest(),'constraints_sha256':lock_sha,
            'source':f"qsartuna @ git+{profile['source']}@{profile['commit']}"}


def install_prepared(plan, *, dry_run=False, update_existing=False, torch_build='cpu'):
    folder,python,profile = plan['folder'],plan['python'],plan['profile']
    pins,lock,source = build_pins(plan['pins'],torch_build),plan['lock'],plan['source']
    # Re-check immediately before touching this destination as well as in the shared plan.
    assert_local_environment(folder)
    print(f'QSARtuna {profile["version"]} ({profile["commit"]}); environment: {folder}',flush=True)
    if dry_run:
        print(source)
        print('\n'.join(pins))
        if lock: print(f'Locked dependency constraints: {lock}')
        print(f'PyTorch build {torch_build}; runtime device is independent. Upstream dependencies, pip check, and a full version snapshot. No changes made.')
        return 0
    marker = folder/'dockscreen-qsar.json'
    if folder.exists() and not update_existing:
        previous = json.loads(marker.read_text(encoding='utf-8')) if marker.is_file() else {}
        if previous.get('profile_sha256') == plan['profile_sha256'] and previous.get('constraints_sha256') == plan['constraints_sha256']:
            if not python.is_file() or not installed_pins_match(python,pins):
                raise ValueError('QSAR pins differ from the installed environment; inspect it before updating')
            if not installed_source_matches(python, 'qsartuna', profile['version'], profile['commit'], profile.get('source')):
                raise ValueError('QSAR backend/source differs from the pinned version and commit; inspect it before updating')
            if lock and not installed_pins_match(python, build_pins(lock_pins(lock), torch_build)):
                raise ValueError('QSAR locked dependencies differ from the installed environment; inspect it before updating')
            command([python,'-m','pip','check'])
            print('Existing QSAR environment matches; retained.')
            return 0
        raise ValueError('Existing local QSAR environment differs/incomplete; inspect it or explicitly use --update-existing')
    if not shutil.which('git'): raise ValueError('Git is required to install the pinned QSARtuna source. Install Git and retry.')
    if not folder.exists(): venv.EnvBuilder(with_pip=True).create(folder)
    assert_install_destinations(folder, python)
    command([python,'-m','pip','install','--upgrade','pip'])
    command([python,'-m','pip','install','--extra-index-url',f'https://download.pytorch.org/whl/{torch_build}',*(['--constraint',lock] if lock else []),source,*pins])
    command([python,'-m','pip','check'])
    if (not installed_pins_match(python,pins)
            or not installed_source_matches(python,'qsartuna',profile['version'],profile['commit'],profile.get('source'))
            or (lock and not installed_pins_match(python,build_pins(lock_pins(lock),torch_build)))):
        raise ValueError('Installed QSAR environment does not match the pinned backend/source and dependency lock')
    frozen = subprocess.check_output([str(python),'-m','pip','freeze','--all'],text=True,encoding='utf-8')
    marker.write_text(json.dumps({'profile_sha256':plan['profile_sha256'],'constraints_sha256':plan['constraints_sha256'],
                                 'profile':profile,'torch_build':torch_build,'freeze':frozen},indent=2)+'\n',encoding='utf-8')
    print('QSAR environment ready. Docking and ADMET environments retained.')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--update-existing', action='store_true')
    parser.add_argument('--torch-build', choices=TORCH_BUILDS, default='cpu')
    args = parser.parse_args(argv)
    try:
        if sys.version_info[:2] != (3,12): raise ValueError('Use Python 3.12 for this environment profile')
        return install_prepared(prepare_plan(ROOT),dry_run=args.dry_run,update_existing=args.update_existing,torch_build=args.torch_build)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'QSAR installation stopped: {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('QSAR installation interrupted; inspect .venv-qsar before retrying.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
