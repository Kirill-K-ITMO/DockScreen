"""Import a native DockScreen report as a NEW saved run, without calculations.

Only docking score columns are used as scientific values. Existing ADMET columns
are retained in the byte-exact report snapshot but are not trusted as predictions:
subsequent enrichment computes/loads locally validated ADMET in the usual way.
"""
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import stat
import uuid

from src.core.calculation_cache import atomic_json, atomic_write
from src.reporting.csv_safety import (decode_cell, load_export_metadata,
    notes_path, validate_export_metadata, write_csv)

IMPORT_VERSION = 'dockscreen-native-csv-v1'
MAX_ROWS = 100000
MAX_TARGETS = 64
MAX_SCORE_PAIRS = 100000
MAX_REPORT_BYTES = 64 * 1024 * 1024
MAX_NOTES_BYTES = 8 * 1024 * 1024
MAX_ROW_ID = 2**53 - 1
SCORE_SUFFIX = '_delta_g'


def _source(path, root):
    path = Path(path).expanduser()
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if not path.is_file() or path.suffix.lower() != '.csv':
        raise ValueError('Choose a DockScreen CSV report (.csv)')
    if path.stat().st_size > MAX_REPORT_BYTES:
        raise ValueError('CSV report exceeds the 64 MiB limit')
    data = path.read_bytes()
    if len(data) > MAX_REPORT_BYTES:
        raise ValueError('CSV report exceeds the 64 MiB limit')
    sidecar = notes_path(path)
    if sidecar.exists() and (not sidecar.is_file() or sidecar.stat().st_size > MAX_NOTES_BYTES):
        raise ValueError('Invalid or oversized CSV metadata file (8 MiB limit)')
    notes = sidecar.read_bytes() if sidecar.exists() else None
    marker = load_export_metadata(path, data)
    # The snapshot must describe exactly the marker used for decoding, even if
    # another process edits the optional sidecar concurrently.
    if notes is not None:
        try:
            snapshot_document = json.loads(notes.decode('utf-8'))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ValueError('Could not read CSV metadata') from error
        snapshot_marker = (snapshot_document.get('csv_safety')
                           if isinstance(snapshot_document, dict) else None)
        if snapshot_marker != marker:
            raise ValueError('CSV metadata changed while being read')
        if marker is not None:
            validate_export_metadata(data, snapshot_marker)
    elif marker is not None:
        raise ValueError('CSV metadata changed while being read')
    return path, data, notes, marker


def _parse(data, marker):
    try:
        text = data.decode('utf-8-sig')
        reader = csv.reader(io.StringIO(text, newline=''), strict=True)
        raw_headers = next(reader)
        headers = ([decode_cell(h) for h in raw_headers] if marker else raw_headers)
        if not headers or any(not h for h in headers) or len(set(headers)) != len(headers):
            raise ValueError('CSV headers must be nonempty and unique')
        if not {'name', 'smiles'}.issubset(headers):
            raise ValueError('A DockScreen CSV report with name and smiles columns is required; a molecule table without docking scores is not supported')
        targets = [h[:-len(SCORE_SUFFIX)] for h in headers
                   if h.endswith(SCORE_SUFFIX) and not h.startswith('ADMET__')]
        if not targets or any(not t for t in targets):
            raise ValueError('Report has no docking columns named <target>_delta_g')
        if len(targets) > MAX_TARGETS:
            raise ValueError(f'Import supports up to {MAX_TARGETS} targets in one CSV')
        missing = [t + suffix for t in targets for suffix in ('_ki', '_ki_formatted', '_pki')
                   if t + suffix not in headers]
        if missing:
            raise ValueError('Incomplete DockScreen report schema; missing ' + ', '.join(missing))
        text_columns = set(marker['text_columns']) if marker else set()
        rows, seen = [], set()
        for physical_row, cells in enumerate(reader, 1):
            if (len(rows) + 1) * len(targets) > MAX_SCORE_PAIRS:
                raise ValueError(f'Import supports up to {MAX_SCORE_PAIRS} molecule/target pairs; split the CSV')
            if len(rows) >= MAX_ROWS:
                raise ValueError(f'Import supports up to {MAX_ROWS} rows; split the CSV')
            if len(cells) != len(headers):
                raise ValueError(f'CSV data row {physical_row}: cell count does not match the header')
            row = {h: decode_cell(v) if h in text_columns else v for h, v in zip(headers, cells)}
            if 'row_id' in row:
                raw_id = row['row_id'].strip()
                if not re.fullmatch(r'[0-9]+', raw_id) or len(raw_id) > 32:
                    raise ValueError(f'CSV data row {physical_row}: row_id must be a positive integer')
                row_id = int(raw_id)
                if not 1 <= row_id <= MAX_ROW_ID:
                    raise ValueError(f'CSV data row {physical_row}: row_id must be between 1 and {MAX_ROW_ID}')
            else:
                row_id = physical_row
            if row_id in seen:
                raise ValueError(f'CSV: duplicate row_id {row_id}')
            seen.add(row_id)
            scores = {}
            for target in targets:
                value = row[target + SCORE_SUFFIX].strip()
                if not value:
                    scores[target] = None
                    continue
                try:
                    score = float(value)
                except (ValueError, OverflowError) as error:
                    raise ValueError(f'CSV row {row_id}, {target}: docking score must be numeric or empty') from error
                if not math.isfinite(score):
                    raise ValueError(f'CSV row {row_id}, {target}: docking score must be finite')
                scores[target] = score
            rows.append({'row_id': row_id, 'label': f'row_{physical_row:06d}',
                         'name': row['name'], 'smiles': row['smiles'], 'scores': scores})
    except (UnicodeError, csv.Error, StopIteration) as error:
        raise ValueError('Cannot read CSV report: UTF-8 encoding and comma delimiter required') from error
    if not rows:
        raise ValueError('CSV report contains no molecule rows')
    return rows, targets, headers


def _runs_parent(root):
    # Never follow output/runs links or junctions into another project or into
    # existing user directories. The resolved project root itself is intentional.
    for part in ('output', 'output/runs'):
        path = root / part
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, 'st_file_attributes', 0) & 0x400
                    or path.resolve() != path):
                raise ValueError('The output/runs path must not contain symlinks or junctions')
            if not path.is_dir():
                raise ValueError('output/runs must be a directory')
        else:
            path.mkdir()
    return root / 'output/runs'


def import_docking_csv(root, path):
    """Return a new completed run reconstructed from a native CSV report.

    Existing rows, including duplicate names, empty SMILES and missing scores,
    are retained. Missing scores never become successful docking records. Native
    report-derived Ki/pKi and any ADMET columns are deliberately not imported as
    independent measurements or verified predictions. Original files are read-only.
    """
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError('Project directory does not exist')
    source, data, notes, marker = _source(path, root)
    rows, targets, headers = _parse(data, marker)
    sha = hashlib.sha256(data).hexdigest()
    warnings = [
        'Only docking scores were imported from the saved report; docking and structure preparation were not run.',
        'Original docking protocol is unknown: CSV cannot reconstruct receptor/config/engine/seed provenance.',
        'Report Ki/pKi values are not independent measurements and are not used during import.',
    ]
    if marker is None:
        warnings.append('No verified csv_safety marker: text is preserved literally; escaping apostrophes cannot reliably be distinguished from original text.')
    if any(h.startswith('ADMET__') for h in headers) or 'admet_status' in headers:
        warnings.append('Existing ADMET columns are retained only in the CSV snapshot and are not accepted as verified predictions; a separate local ADMET analysis is required.')
    parent = _runs_parent(root)
    identifier = uuid.uuid4().hex
    destination = parent / ('csv-import-' + identifier)
    stage = root / 'output' / ('.csv-import-stage-' + identifier)
    stage.mkdir()
    try:
        snapshot = stage / 'reports/import'
        snapshot.mkdir(parents=True)
        atomic_write(snapshot / 'source_report.csv', data)
        source_hashes = {'source_report.csv': sha}
        if notes is not None:
            atomic_write(snapshot / 'source_report.csv.notes.json', notes)
            source_hashes['source_report.csv.notes.json'] = hashlib.sha256(notes).hexdigest()
        spec = {'kind': 'imported_csv', 'report_format': IMPORT_VERSION,
                'source_report_sha256': sha,
                'source_protocol': 'unknown; original docking protocol unavailable in CSV'}
        preparation, results, outcomes = [], {}, {}
        for row in rows:
            original = {k: row[k] for k in ('row_id', 'label', 'name', 'smiles')}
            preparation.append({**original, 'status': 'imported_csv',
                                'identity_source': 'saved_csv_report',
                                'preparation_note': 'No conformer preparation was performed during import'})
            records, failures = {}, {}
            for target, score in row['scores'].items():
                if score is None:
                    failures[target] = {'status': 'not_available',
                                        'error': 'Source CSV has no docking score'}
                else:
                    records[target] = {'selection_row_id': row['row_id'],
                        'input_name': row['name'], 'smiles': row['smiles'],
                        'affinity': score, 'spec': dict(spec),
                        'source': 'imported_csv_score', 'scoring': 'unknown'}
            results[row['label']] = records
            if failures:
                outcomes[row['label']] = failures
        atomic_json(stage / 'preparation.json', preparation)
        atomic_json(stage / 'results.json', results)
        atomic_json(stage / 'task_outcomes.json', outcomes)
        successful = sum(len(records) for records in results.values())
        metadata = {'schema_version': 1, 'kind': 'imported_docking_csv',
            'import_version': IMPORT_VERSION, 'created_utc': datetime.now(timezone.utc).isoformat(),
            'source_csv': str(source), 'source_sha256': source_hashes,
            'source_protocol': spec['source_protocol'],
            'csv_safety_decoded': marker is not None,
            'text_decoding': 'validated marked text columns only' if marker else 'literal text; no unescaping',
            'existing_admet_policy': 'ignored; source bytes retained; use local enrichment',
            'row_id_policy': 'preserved unique positive integer' if 'row_id' in headers else 'one-based CSV data-record order',
            'input_rows': len(rows), 'receptors': targets, 'successful_pairs': successful,
            'failed_pairs': len(rows) * len(targets) - successful,
            'new_docking_calculations': 0, 'new_preparation_calculations': 0,
            'warnings': warnings}
        atomic_json(snapshot / 'import_metadata.json', metadata)
        write_csv(stage / 'input.csv', ['row_id', 'name', 'smiles'], preparation,
                  text_columns=['name', 'smiles'], bom=True,
                  notes={'kind': 'reconstructed_report_identities', 'source_report_sha256': sha,
                         'warning': 'Reconstructed row identities, not the original pre-docking ligand input.'})
        atomic_json(stage / 'summary.json', {**metadata, 'run_dir': str(destination),
                    'status': 'complete', 'completion_kind': 'CSV import, not docking execution',
                    'input_csv_snapshot': str(destination / 'input.csv')})
        stage.rename(destination)
    except BaseException:
        # The stage is a freshly generated exact child of output; remove only it.
        # Even a failed cleanup cannot expose it through output/runs discovery.
        if stage.is_dir() and stage.resolve().parent == (root / 'output').resolve():
            shutil.rmtree(stage)
        raise
    return destination
