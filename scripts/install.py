"""Install DockScreen and optional ADMET/QSARtuna into project-local environments.

Docking and optional ADMET share .venv. QSARtuna requires its separately locked
RDKit profile. Build selection is independent of runtime device selection.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tomllib
import venv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
CPU_TORCH_INDEX = 'https://download.pytorch.org/whl/cpu'
TORCH_BUILDS = ('cpu', 'cu132')
IS_WINDOWS = os.name == 'nt'


def build_pins(pins, torch_build):
    if torch_build not in TORCH_BUILDS:
        raise ValueError('PyTorch build must be cpu or cu132')
    return [pin.split('+')[0]+'+'+torch_build if pin.lower().startswith('torch==') else pin for pin in pins]


def lock_pins(lock):
    return [line.strip() for line in Path(lock).read_text(encoding='utf-8').splitlines()
            if line.strip() and not line.startswith('#')]


def dependency_groups(project=ROOT):
    with (Path(project) / 'pyproject.toml').open('rb') as stream:
        document = tomllib.load(stream)
    groups = document['project']['optional-dependencies']
    if set(groups) != {'docking', 'admet', 'test'}:
        raise ValueError('pyproject.toml must define docking, admet and test dependency groups')
    for name, values in groups.items():
        if not isinstance(values, list) or not values:
            raise ValueError(f'Empty dependency group: {name}')
        packages = []
        for value in values:
            if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*==[0-9][A-Za-z0-9_.+!-]*', value):
                raise ValueError(f'Dependency must be an exact package==version pin: {value!r}')
            packages.append(value.split('==')[0].lower().replace('_', '-'))
        if len(set(packages)) != len(packages):
            raise ValueError(f'Duplicate package in dependency group: {name}')
    return groups


def assert_local_environment(folder):
    """Reject every existing link/reparse point before touching an environment."""
    folder = Path(folder)
    for part in [*reversed(folder.parents), folder]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError(
                f'Refusing to modify a shared/linked environment: {part}. '
                'If this copy already runs, keep using START.cmd. For a fresh '
                'installation use a clean project copy with local environments.')
    if folder.exists() and not folder.is_dir():
        raise ValueError(f'Environment path is not a directory: {folder}')
    executable = folder / ('Scripts/python.exe' if IS_WINDOWS else 'bin/python')
    # Check installation roots before executing the interpreter. In particular,
    # a real site-packages junction must not redirect an update to another env.
    for relative in ('Lib', 'Lib/site-packages', 'Scripts', 'bin', 'lib', 'lib64', 'include', 'Include', 'share', 'pyvenv.cfg'):
        part = folder / relative
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            if not IS_WINDOWS and part == folder/'lib64' and part.resolve() == (folder/'lib').resolve():
                continue  # Standard POSIX venv alias; no external destination.
            raise ValueError(f'Refusing to modify a shared/linked installation destination: {part}')
    # POSIX virtual environments normally use a Python executable symlink. Only
    # the environment directory/parents must be local; Windows reparse points
    # anywhere in the executable path are never an installer target.
    if IS_WINDOWS:
        for part in [executable.parent, executable]:
            try:
                info = part.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError(f'Refusing to modify a linked environment interpreter: {part}')
    return executable


def assert_install_destinations(folder, python):
    """Inspect pip's actual scheme before writes; never follow directory links.

    Only installers call this scan, immediately before a mutation. Package
    contents are not read and normal program startup does not scan environments.
    """
    folder = Path(folder).absolute()
    assert_local_environment(folder)
    script = ('import json,sys; from pip._internal.locations import get_scheme; '
              's=get_scheme("dockscreen-safety"); '
              'print(json.dumps({"prefix":sys.prefix,"base_prefix":sys.base_prefix,'
              '"paths":[s.purelib,s.platlib,s.scripts,s.headers,s.data]}))')
    scheme = json.loads(subprocess.check_output([str(python), '-B', '-c', script], text=True, encoding='utf-8'))
    if Path(scheme['prefix']).resolve() != folder.resolve():
        raise ValueError('Environment interpreter prefix differs from its installation directory')
    for value in scheme['paths']:
        path = Path(value).absolute()
        if not path.is_relative_to(folder) or not path.resolve().is_relative_to(folder.resolve()):
            raise ValueError(f'Installation destination escapes the environment: {path}')
        for part in (path, *path.parents):
            if part == folder: break
            try: info = part.lstat()
            except FileNotFoundError: continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                if not IS_WINDOWS and part == folder/'lib64' and part.resolve() == (folder/'lib').resolve():
                    continue  # The same standard alias is valid in platlib paths.
                raise ValueError(f'Refusing linked installation destination: {part}')
    pending = [folder]
    base = Path(scheme['base_prefix']).resolve()
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                linked = stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                if linked:
                    path = Path(entry.path)
                    # POSIX venv launchers normally symlink to base Python.
                    benign_python = (not IS_WINDOWS and path.parent == folder/'bin'
                        and re.fullmatch(r'python(?:3(?:\.\d+)?)?', path.name)
                        and path.resolve().is_relative_to(base) and path.resolve().is_file())
                    benign_lib64 = (not IS_WINDOWS and path == folder/'lib64'
                                    and path.resolve() == (folder/'lib').resolve())
                    if not (benign_python or benign_lib64):
                        raise ValueError(f'Refusing linked installation content: {path}')
                elif stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))


def command(arguments):
    print('  ' + subprocess.list2cmdline([str(a) for a in arguments]), flush=True)
    subprocess.run([str(a) for a in arguments], check=True)


def installed_pins_match(python, pins, *, optional=False):
    # Read distribution metadata without importing native scientific libraries.
    script = '''import importlib.metadata as m,json,sys,re
normalize=lambda name:re.sub(r"[-_.]+","-",name).lower()
actual={normalize(d.metadata["Name"]):d for d in m.distributions()}
def matches(pin):
    vcs=" @ git+" in pin
    name,expected=pin.split(" @ git+" if vcs else "==",1)
    dist=actual.get(normalize(name))
    if dist is None:return sys.argv[2]=="1"
    if vcs:
        source,commit=expected.rsplit("@",1)
        direct=json.loads(dist.read_text("direct_url.json") or "{}")
        return (direct.get("url","").rstrip("/")==source.rstrip("/")
                and direct.get("vcs_info",{}).get("vcs")=="git"
                and direct.get("vcs_info",{}).get("commit_id")==commit)
    return dist.version==expected if "+" in expected else dist.version.split("+")[0]==expected
try:ok=all(matches(pin) for pin in json.loads(sys.argv[1]))
except (ValueError,TypeError,KeyError):ok=False
sys.exit(0 if ok else 1)
'''
    return subprocess.run([str(python), '-B', '-c', script, json.dumps(pins), '1' if optional else '0'], check=False).returncode == 0


def installed_source_matches(python, name, version, commit, source=None):
    script = '''import importlib.metadata as m,json,sys
try:
    d=m.distribution(sys.argv[1]);direct=json.loads(d.read_text("direct_url.json") or "{}")
    vcs=direct.get("vcs_info",{})
    ok=(d.version==sys.argv[2] and vcs.get("vcs")=="git" and vcs.get("commit_id")==sys.argv[3]
        and (not sys.argv[4] or direct.get("url","").rstrip("/")==sys.argv[4].rstrip("/")))
except (m.PackageNotFoundError,ValueError,TypeError):ok=False
sys.exit(0 if ok else 1)
'''
    return subprocess.run([str(python), '-B', '-c', script, name, version, commit, source or ''], check=False).returncode == 0


def install_environment(folder, pins, *, cpu_torch=False, torch_build='cpu', constraints=None, dry_run=False, update_existing=False):
    pins = build_pins(pins, torch_build)
    python = assert_local_environment(folder)
    print(f'Environment: {folder}', flush=True)
    if dry_run:
        print('  Create a local environment if absent; verify existing exact pins.')
        if any(pin.startswith('torch==') for pin in pins):
            print(f'  PyTorch build: {torch_build}; runtime auto/gpu/cpu is selected separately.')
        if constraints: print(f'  Locked dependency constraints: {constraints}')
        print('  Exact pins: ' + ', '.join(pins))
        print('  Then run pip check. No files or packages changed.')
        return
    if folder.exists():
        if not python.is_file():
            raise ValueError(f'Incomplete environment: {folder}; inspect it before installing')
        if installed_pins_match(python, pins) and (not constraints or installed_pins_match(python, lock_pins(constraints), optional=True)):
            command([python, '-m', 'pip', 'check'])
            print('  Existing environment matches the selected pins; retained.')
            return
        if not update_existing:
            raise ValueError(
                f'Existing environment differs from selected pins: {folder}. '
                'It was not modified. Use --update-existing only if you intend '
                'to update this local environment.')
    else:
        print('  Creating a project-local virtual environment.', flush=True)
        venv.EnvBuilder(with_pip=True).create(folder)
    extra = ['--extra-index-url', f'https://download.pytorch.org/whl/{torch_build}'] if any(p.startswith('torch==') for p in pins) else []
    assert_install_destinations(folder, python)
    command([python, '-m', 'pip', 'install', *extra, *(['--constraint', constraints] if constraints else []), *pins])
    command([python, '-m', 'pip', 'check'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--admet', action='store_true', help='Also install optional ADMET into the docking .venv (large download)')
    parser.add_argument('--torch-build', choices=TORCH_BUILDS, default='cpu', help='PyTorch wheel build, independently of runtime auto/gpu/cpu; default cpu')
    parser.add_argument('--qsar', action='store_true', help='Also install optional QSARtuna into .venv-qsar (large download; Git required)')
    parser.add_argument('--all', action='store_true', help='Install docking, ADMET and QSARtuna; tests remain optional via --test')
    parser.add_argument('--test', action='store_true', help='Also add the test group to the docking environment')
    parser.add_argument('--interactive', action='store_true', help='Ask whether to include optional ADMET and QSARtuna')
    parser.add_argument('--dry-run', action='store_true', help='Show exact groups and paths; do not install or write files')
    parser.add_argument('--update-existing', action='store_true', help='Allow updating existing LOCAL environments with different pins; links remain forbidden')
    args = parser.parse_args(argv)
    if sys.version_info[:2] != (3, 12):
        parser.error('Use Python 3.12: py -3.12 scripts/install.py on Windows')
    try:
        groups = dependency_groups()
        if args.all: args.admet = args.qsar = True
        if args.interactive and not args.dry_run:
            for flag,label in (('admet','local ADMET'),('qsar','QSARtuna training and screening')):
                if not getattr(args,flag):
                    answer = input(f'Install optional {label} too (large download)? [y/N]: ').strip().lower()
                    setattr(args,flag,answer in ('y','yes','да','д'))
        pins = list(dict.fromkeys(groups['docking'] + (groups['admet'] if args.admet else []) + (groups['test'] if args.test else [])))
        lock = ROOT/'settings/docking-admet-lock-windows-py312.txt' if sys.platform == 'win32' else None
        if lock is not None and not lock.is_file(): raise ValueError(f'Missing dependency lock: {lock}')
        plans = [(ROOT / '.venv', pins, args.admet)]
        # Validate ALL destinations first, so a shared ADMET directory cannot
        # trigger an installation into the other environment before rejection.
        for folder, _, _ in plans:
            assert_local_environment(folder)
        qsar_plan = None
        if args.qsar:
            assert_local_environment(ROOT/'.venv-qsar')
            from scripts import install_qsar
            qsar_plan = install_qsar.prepare_plan(ROOT)
        print(f'Dependency source: {ROOT / "pyproject.toml"}', flush=True)
        print('Selected: docking'+(' + ADMET' if args.admet else '')+(' + QSARtuna' if args.qsar else ''),flush=True)
        for folder, pins, cpu in plans:
            install_environment(folder, pins, cpu_torch=cpu, dry_run=args.dry_run,
                                update_existing=args.update_existing, torch_build=args.torch_build, constraints=lock)
        if qsar_plan is not None:
            install_qsar.install_prepared(qsar_plan,dry_run=args.dry_run,update_existing=args.update_existing,torch_build=args.torch_build)
        print('Dry run complete.' if args.dry_run else 'Installation complete. Run CHECK.cmd, then START.cmd.')
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Installation stopped: {error}', file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print('Installation interrupted. Run the installer again after inspecting any incomplete local environment.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
