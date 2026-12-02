"""Independent contracts for the confirmed 0.5.1 export/cache defects."""
import csv
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import zipfile

from src.core.calculation_cache import CalculationCache
from src.core.project import ProjectUtils
from src.reporting.csv_import import import_docking_csv
from src.reporting.document_names import publish_documents
from src.reporting.hits import export_hits


def imported_run(root):
    source = root / 'source.csv'
    with source.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['row_id', 'name', 'smiles', 'R_delta_g', 'R_ki', 'R_ki_formatted', 'R_pki'])
        writer.writerow([24, 'known', 'CCN', -8.5, '', '', ''])
    return import_docking_csv(root, source)


def test_latest_completed_csv_import_and_incomplete_import(tmp_path):
    run = imported_run(tmp_path)
    incomplete = tmp_path / 'output/runs/csv-import-incomplete'
    incomplete.mkdir()
    (incomplete / 'summary.json').write_text('{"status":"running"}')
    (incomplete / 'results.json').write_text('{}')
    with zipfile.ZipFile(ProjectUtils(tmp_path).export_results_to_zip(tmp_path / 'latest.zip')) as archive:
        assert json.loads(archive.read('MANIFEST.json'))['selected_run'] == str(run)
        assert json.loads(archive.read('run/results.json')) == json.loads((run / 'results.json').read_text())


def test_zip_named_documents_index_links_and_report_option(tmp_path):
    run = imported_run(tmp_path)
    (run / 'report.html').write_text('<a href="scores.csv">scores</a>', encoding='utf-8')
    (run / 'scores.csv').write_text('name,score\nknown,-8.5\n', encoding='utf-8')
    mapping = publish_documents(run, kind='DOCKING', target='R', identity='example',
        created_utc='2026-01-01T00:00:00Z', filenames=['report.html', 'scores.csv'])
    with zipfile.ZipFile(ProjectUtils(tmp_path).export_results_to_zip(tmp_path / 'docs.zip', run_dir=run)) as archive:
        assert 'run/documents/INDEX.json' in archive.namelist()
        for path in (run / 'documents').iterdir():
            assert archive.read('run/documents/' + path.name) == path.read_bytes()
        assert Path(mapping['scores.csv']).name.encode() in archive.read('run/' + mapping['report.html'])
    with zipfile.ZipFile(ProjectUtils(tmp_path).export_results_to_zip(tmp_path / 'compact.zip', run_dir=run, include_reports=False)) as archive:
        assert not any('/documents/' in name for name in archive.namelist())


def test_imported_hits_preserve_unknown_scoring_and_legacy_default(tmp_path):
    run = imported_run(tmp_path)
    results = json.loads((run / 'results.json').read_text())
    exports = export_hits(results, run / 'hits')
    note = json.loads(Path(exports['R']['notes']).read_text())
    assert note['scoring'] == 'unknown'
    assert note['count'] == 1
    legacy = export_hits({'known': {'R': {'affinity': -8.5}}}, tmp_path / 'legacy')
    assert json.loads(Path(legacy['R']['notes']).read_text())['scoring'] == 'vina'


def test_dead_forced_refresh_closed_on_cache_hit_without_recompute(tmp_path):
    cache = CalculationCache(tmp_path / 'cache')
    spec = {'control': 'known'}
    cache.get_or_compute('test', spec, lambda: ({'original': True}, b'original'))
    program = "from pathlib import Path; import os,sys; from src.core.calculation_cache import CalculationCache; CalculationCache(Path(sys.argv[1])).get_or_compute('test', {'control':'known'}, lambda: os._exit(47), force=True)"
    child = subprocess.run([sys.executable, '-B', '-c', program, str(cache.root)], timeout=20)
    assert child.returncode == 47
    def forbidden():
        raise AssertionError('The successful cached computation must be reused')
    result = cache.get_or_compute('test', spec, forbidden)
    assert result.hit and result.artifact == b'original' and result.payload == {'original': True}
    with sqlite3.connect(cache.database) as database:
        attempts = database.execute('SELECT status,finished FROM attempts ORDER BY id').fetchall()
    assert [row[0] for row in attempts] == ['success', 'interrupted']
    assert all(row[1] for row in attempts)
