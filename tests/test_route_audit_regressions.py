"""Boundary and corruption cases from the independent 0.5.1 audit."""
import csv
import json
import math
from pathlib import Path
import sqlite3

import pytest

from src.core.calculation_cache import atomic_json
from src.qsar.admet_filter import filter_library
from src.qsar.csv_stream import CSVInput, CSVOutput, file_sha
from src.qsar.screening_results import distribution, docking_candidates, prepare_docking


def test_negative_regression_handoff_keeps_numeric_score_and_protected_text(tmp_path, monkeypatch):
    # This route must consume saved predictions, with no inference or docking.
    monkeypatch.setattr('src.qsar.workflow.invoke', lambda *a, **k: pytest.fail('Unexpected inference'))
    run = tmp_path / 'output/runs/signed-screen'
    directory = run / 'qsar'
    directory.mkdir(parents=True)
    atomic_json(run / 'summary.json', {'kind': 'qsar_screen', 'status': 'complete',
        'task': 'regression', 'endpoint': 'synthetic mechanics', 'units': 'signed units',
        'model_manifest_sha256': '0' * 64})
    source = directory / 'predictions.csv'
    headers = ['row_id', 'source_id', 'original_source_id', 'name', 'smiles',
               'predicted_activity', 'status', 'selected']
    with CSVOutput(source, headers, ['source_id', 'original_source_id', 'name', 'smiles', 'status'], {}) as output:
        for i, score, selected in [(1, -1.5, True), (2, .5, True), (3, -2.0, False)]:
            output.row({'row_id': i, 'source_id': f'={i}', 'original_source_id': '-original',
                'name': '=same', 'smiles': 'CCO', 'predicted_activity': score,
                'status': 'success', 'selected': selected})
    original = file_sha(source)
    preview = docking_candidates(tmp_path, run, 0.0, 'min')
    result = prepare_docking(tmp_path, run, 0.0, 'min', expected_sha=preview['source_sha256'])
    assert preview['selected_rows'] == result['selected_rows'] == 1
    with CSVInput(result['library']) as incoming:
        rows = list(incoming.records())
    assert [(r['row_id'], r['source_id'], r['original_source_id'], r['name'], float(r['predicted_activity']))
            for r in rows] == [('1', '=1', '-original', '=same', -1.5)]
    with Path(result['library']).open(encoding='utf-8', newline='') as stream:
        raw = list(csv.DictReader(stream))
    assert raw[0]['predicted_activity'] == '-1.5'
    assert raw[0]['name'] == "'=same" and raw[0]['source_id'] == "'=1"
    assert file_sha(source) == original


def test_csv_writer_still_rejects_formula_text_in_numeric_column(tmp_path):
    with pytest.raises(ValueError, match='Formula-like text'):
        with CSVOutput(tmp_path / 'unsafe.csv', ['score'], [], {}) as output:
            output.row({'score': '=1+1'})


@pytest.mark.parametrize('classification,low,high', [
    (True, 0., 1.), (False, 0., 1.), (False, -1., 4.),
    (False, 1.3, 1.8), (False, -9.9, -7.3),
])
def test_bin_counts_match_exact_half_open_membership(classification, low, high):
    # Analytical membership on the published boundaries, without bucket arithmetic.
    edges = [i / 10 for i in range(11)] if classification else [
        low + i * ((high - low) / 10) for i in range(10)] + [high]
    values = sorted({low, high} | {value for edge in edges for value in (
        math.nextafter(edge, -math.inf), edge, math.nextafter(edge, math.inf)) if low <= value <= high})
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE rows(status TEXT, score REAL)')
        db.executemany("INSERT INTO rows VALUES ('success',?)", [(v,) for v in values])
        db.execute("INSERT INTO rows VALUES ('prediction_failed',NULL)")
        result = distribution(db, classification)
    bins = result['bins']
    assert [(b['lower'], b['upper']) for b in bins] == list(zip(edges, edges[1:]))
    memberships = [[b['lower'] <= value and (value < b['upper'] or
        b['upper_inclusive'] and value == b['upper']) for b in bins] for value in values]
    assert all(sum(member) == 1 for member in memberships)
    assert [b['count'] for b in bins] == [sum(row[i] for row in memberships) for i in range(10)]
    assert sum(b['count'] for b in bins) == result['successful_rows'] == len(values)


@pytest.mark.parametrize('corruption', ['[]', 'null', 'true', '3', '"text"', '[',
    '{"key":"wrong","prediction":{}}'])
def test_one_malformed_admet_cache_record_is_a_local_miss(tmp_path, monkeypatch, corruption):
    source = tmp_path / 'library.csv'
    source.write_text('id,name,smiles\nA,same,CCO\nB,same,CCN\nC,same,OCC\n', encoding='utf-8')
    source_sha = file_sha(source)
    python = tmp_path / 'controlled-python.exe'
    python.write_bytes(b'Not executed')
    requested = []
    provenance = {'metadata': {'version': 'controlled'}, 'endpoints': {'DILI': {}}}

    def invoke(_python, request, _timeout, _directory):
        if request['action'] == 'predict_file':
            smiles = [json.loads(line)['smiles'] for line in Path(request['input_file']).read_text(encoding='utf-8').splitlines()]
            requested.append(smiles)
            Path(request['output_file']).write_text(''.join(json.dumps({'smiles': s, 'status': 'success',
                'values': {'DILI': .2}}) + '\n' for s in smiles), encoding='utf-8')
        return provenance

    monkeypatch.setattr('src.admet.pipeline._invoke', invoke)
    first = filter_library(tmp_path, source, {'DILI': .3}, python=python, id_column='id')
    cache = sorted((tmp_path / '.calculation_cache/admet-v1').glob('*.json'))
    assert len(cache) == 2 and len(requested[0]) == 2
    intact = cache[1].read_bytes()
    cache[0].write_text(corruption, encoding='utf-8')
    second = filter_library(tmp_path, source, {'DILI': .3}, python=python, id_column='id')
    assert second['cache_hits'] == 1 and len(requested) == 2 and len(requested[1]) == 1
    assert second['selected_rows'] == first['selected_rows'] == 3
    with CSVInput(second['library']) as table:
        assert [row['source_id'] for row in table.records()] == ['A', 'B', 'C']
    assert cache[1].read_bytes() == intact and file_sha(source) == source_sha
    third = filter_library(tmp_path, source, {'DILI': .3}, python=python, id_column='id')
    assert third['cache_hits'] == 2 and len(requested) == 2
