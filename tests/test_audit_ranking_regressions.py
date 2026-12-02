"""Analytical and saved-artifact regressions from the 0.5.1 audit."""
import csv
import hashlib
import json
from decimal import Decimal, ROUND_CEILING
from types import SimpleNamespace

import numpy as np
import pytest

from src.analysis.smaa import analyze_preferences
from src.reporting.combined import build_combined_data
from src.reporting.pareto_csv import pareto_csv_menu


def save(run, name, value):
    (run / name).write_text(json.dumps(value), encoding='utf-8')


def saved(root, name='run', *, endpoint=None):
    run = root / 'output/runs' / name
    run.mkdir(parents=True)
    rows = [dict(row_id=i, label=f'row_{i}', name='duplicate', smiles=s)
            for i, s in [(24, 'CCN'), (78, 'CCC')]]
    save(run, 'preparation.json', rows)
    save(run, 'results.json', {r['label']: {'R': dict(selection_row_id=r['row_id'],
        input_name=r['name'], smiles=r['smiles'], affinity=-i-7)} for i, r in enumerate(rows)})
    save(run, 'summary.json', {'status': 'complete', 'receptors': ['R', 'Blank']})
    if endpoint:
        hashes = {n: hashlib.sha256((run / n).read_bytes()).hexdigest()
                  for n in ('preparation.json', 'results.json', 'summary.json')}
        save(run, 'admet.json', {'metadata': {'input_sha256': hashes},
            'endpoints': {endpoint: {}}, 'rows': []})
    return run


@pytest.mark.parametrize('n,iterations', [(10, 7), (10, 113), (40, 7), (6, 31)])
def test_p1_inverse_cdf_at_exact_tie_boundaries(n, iterations):
    result = analyze_preferences([{'id': str(i), 'values': {'x': 1}} for i in range(n)],
        [dict(key='x', direction='max', worst=0, best=2, alpha=1)], iterations=iterations)
    expected = {key: int((Decimal(q)*n).to_integral_value(rounding=ROUND_CEILING))
                for key, q in [('median_rank', '.5'), ('rank_p05', '.05'), ('rank_p95', '.95')]}
    for row in result['rows']:
        assert {k: row[k] for k in expected} == expected
        assert sum(row['rank_acceptability'].values()) == pytest.approx(1)


def test_p1_adjacent_quantiles_remain_distinct():
    result = analyze_preferences([{'id': str(i), 'values': {'x': 1}} for i in range(10)],
        [dict(key='x', direction='max', worst=0, best=2, alpha=1)], iterations=7,
        rank_quantiles=(float(np.nextafter(.5, 0)), float(np.nextafter(.5, 1))))
    assert all(r['rank_quantile_low'] == 5 and r['rank_quantile_high'] == 6 for r in result['rows'])


@pytest.mark.parametrize('field,bad', [('selection_row_id', 78), ('input_name', 'other'), ('smiles', 'CO')])
def test_p2_reject_conflicting_record_identity(tmp_path, field, bad):
    run = saved(tmp_path)
    results = json.loads((run / 'results.json').read_text())
    results['row_24']['R'][field] = bad
    save(run, 'results.json', results)
    with pytest.raises(ValueError, match='identity'):
        build_combined_data(tmp_path, run, include_images=False)


def test_p2_legacy_missing_identity_and_duplicate_names_remain_supported(tmp_path):
    run = saved(tmp_path)
    results = json.loads((run / 'results.json').read_text())
    for record in results.values():
        for field in ('selection_row_id', 'input_name', 'smiles'):
            record['R'].pop(field)
    save(run, 'results.json', results)
    data = build_combined_data(tmp_path, run, include_images=False)
    assert [r['docking']['R']['score'] for r in data['rows']] == [-7, -8]
    assert [r['name'] for r in data['rows']] == ['duplicate', 'duplicate']


def test_p3_outcome_changes_are_hashed(tmp_path):
    run = saved(tmp_path)
    hashes = []
    for error in ('first failure', 'second failure'):
        save(run, 'task_outcomes.json', {'row_24': {'Blank': {'error': error}}})
        data = build_combined_data(tmp_path, run, include_images=False)
        assert data['rows'][0]['docking']['Blank']['error'] == error
        hashes.append(data['source_sha256'])
        assert hashes[-1]['task_outcomes.json'] == hashlib.sha256((run / 'task_outcomes.json').read_bytes()).hexdigest()
    assert hashes[0] != hashes[1]


def test_p4_menu_catalogue_reflects_selected_run_preserves_criteria(tmp_path):
    from src.admet.workflow import available_runs
    first, second = saved(tmp_path, 'first'), saved(tmp_path, 'second', endpoint='DILI')
    catalogues = []
    criteria = None
    for run in (first, second):
        answers = iter([str(available_runs(tmp_path).index(run)+1), ''])
        messages = []
        pareto_csv_menu(tmp_path, SimpleNamespace(input=lambda *a: next(answers), print=lambda v, **k: messages.append(str(v))))
        path = next(m.split(': ', 1)[1] for m in messages if m.startswith('Available parameter catalogue: '))
        with open(path, encoding='utf-8-sig', newline='') as stream:
            catalogues.append([r['Parameter'] for r in csv.DictReader(stream, delimiter=';')])
        editable = tmp_path / 'settings/PARETO_CRITERIA.csv'
        if criteria is None:
            editable.write_bytes(editable.read_bytes() + b'\r\n# user content\r\n')
            criteria = editable.read_bytes()
        else:
            assert editable.read_bytes() == criteria
    assert 'DILI' not in catalogues[0] and 'DILI' in catalogues[1]


def test_h4_ordinary_report_keeps_unscored_input_and_target(tmp_path):
    from src.reporting.admet import generate_run_reports
    run = saved(tmp_path, endpoint='DILI')
    results = json.loads((run / 'results.json').read_text())
    results['row_24'] = {}
    save(run, 'results.json', results)
    admet = json.loads((run / 'admet.json').read_text())
    admet['metadata']['input_sha256']['results.json'] = hashlib.sha256((run/'results.json').read_bytes()).hexdigest()
    save(run, 'admet.json', admet)
    html, table = generate_run_reports(tmp_path, run)
    with table.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert (rows[0]['row_id'], rows[0]['name'], rows[0]['smiles']) == ('24', 'duplicate', 'CCN')
    assert rows[0]['R_delta_g'] == '' and rows[0]['Blank_delta_g'] == ''
    assert 'Blank' in html.read_text(encoding='utf-8')
