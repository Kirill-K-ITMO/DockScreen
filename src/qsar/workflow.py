"""Auditable preparation, nested training, one-time selection and separate screening."""
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import stat
import uuid

from filelock import FileLock
from src.core.calculation_cache import atomic_json, atomic_write
from src.core.cpu_budget import project_budget
from src.reporting.csv_safety import write_csv, notes_path
from src.qsar.data import DEFAULT, MODELS, MODEL_POOLS, prepare, partitions, library
from src.qsar.runtime import invoke, recover_interrupted_workers
from src.version import __version__

LOGGER = logging.getLogger(__name__)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def preparation_environment():
    from rdkit import rdBase
    source_root=Path(__file__).resolve().parents[2]
    return {'dockscreen': __version__, 'rdkit': rdBase.rdkitVersion,
            'implementation_sha256':{name:sha(source_root/name) for name in ('src/qsar/data.py','src/qsar/csv_stream.py',
                'src/qsar/streaming.py','src/preparation/validation.py','src/core/calculation_cache.py')},
            'policy': 'validated single connected graph; isomeric canonical identity without atom maps; connectivity-group splitting'}


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def create_template(path, task='regression'):
    import copy
    if task not in MODEL_POOLS: raise ValueError('Choose regression or classification')
    settings = copy.deepcopy(DEFAULT)
    settings['task'] = task
    if task=='classification':
        settings['data']['units'] = 'class_label'
        settings['search']['models'] = ['RandomForestClassifier','LogisticRegression']
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(settings, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    return path


def new_run(root, kind):
    parent = Path(root).resolve()/'output/runs'
    parent.mkdir(parents=True, exist_ok=True)
    identity = f'{kind}-{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")}-{uuid.uuid4().hex[:12]}'
    stage = parent/('.'+identity+'.incomplete')
    stage.mkdir()
    (stage/'qsar').mkdir()
    atomic_json(stage/'results.json', {})
    return stage, parent/identity


def training_run(root, run):
    root = Path(root).resolve()
    run = Path(run)
    if not run.is_absolute(): run = root/run
    run = run.resolve()
    if not run.is_relative_to(root/'output/runs') or run.name.startswith('.'):
        raise ValueError('Choose a QSAR training run inside output/runs')
    if load(run/'summary.json').get('kind') != 'qsar_training': raise ValueError('Not a QSAR training run')
    return run


def audit_csv(path, rows):
    headers = ['row_id','source_id','name','smiles','raw_activity','canonical_smiles','sample_id','prepared_target','status','reasons']
    write_csv(path, headers, ({**r, 'reasons': '; '.join(r.get('reasons', []))} for r in rows),
              text_columns=[h for h in headers if h not in ('row_id','sample_id','prepared_target')],
              notes={'kind': 'qsar_preparation', 'warning': 'All original rows retained; prepared samples may aggregate duplicates.'})


def prepare_training(root, dataset, settings_file):
    settings_file, dataset = Path(settings_file), Path(dataset)
    original_settings = settings_file.read_bytes()
    sidecar = notes_path(dataset)
    original_sidecar = sidecar.read_bytes() if sidecar.is_file() else None
    content, rows, samples, settings = prepare(dataset, json.loads(original_settings.decode('utf-8-sig')))
    if original_sidecar != (sidecar.read_bytes() if sidecar.is_file() else None):
        raise ValueError('CSV safety metadata changed during preparation; try again')
    stage, destination = new_run(root, 'qsar-training')
    q = stage/'qsar'
    try:
        atomic_write(q/'input.csv', content)
        if original_sidecar is not None:
            atomic_write(notes_path(q/'input.csv'), original_sidecar)
        atomic_write(q/'settings.input.json', original_settings)
        atomic_json(q/'settings.json', settings)
        atomic_json(q/'rows.json', rows)
        atomic_json(q/'samples.json', samples)
        audit_csv(q/'preparation.csv', rows)
        error = None
        try: split = partitions(samples, settings['validation'],settings['task'])
        except ValueError as problem:
            error, split = str(problem), None
        if split: atomic_json(q/'splits.json', split)
        snapshots = ['input.csv','settings.input.json','settings.json','rows.json','samples.json']
        if original_sidecar is not None: snapshots.append('input.csv.notes.json')
        if split: snapshots.append('splits.json')
        atomic_json(q/'preparation_manifest.json', {name: sha(q/name) for name in snapshots})
        summary = {'kind': 'qsar_training', 'status': 'prepared', 'source_rows': len(rows),
                   'task':settings['task'],
                   'prepared_samples': len(samples), 'excluded_rows': sum(r['status']=='excluded' for r in rows),
                   'collapsed_rows': sum(r['status']=='duplicate_collapsed' for r in rows),
                   'ready_to_train': split is not None, 'preparation_error': error,
                   'endpoint': settings['data']['endpoint'], 'input_units': settings['data']['units'],
                   'output_units': 'classifier_score_0_1' if settings['task']=='classification' else 'p'+settings['data']['endpoint'] if settings['data']['transform']=='pActivity' else settings['data']['units'],
                   'preparation_environment': preparation_environment(),
                   'input_sha256': hashlib.sha256(content).hexdigest(),
                   'settings_sha256': hashlib.sha256(original_settings).hexdigest()}
        if settings['task']=='classification':
            labels = settings['classification']
            summary['source_class_counts'] = {name:sum(r['raw'][settings['data']['activity_column']].strip()==labels[name+'_label'] for r in rows)
                                              for name in ('active','inactive')}
            if split: summary['class_distributions'] = split['class_distributions']
        atomic_json(stage/'summary.json', summary)
        atomic_json(q/'state.json', {'status': 'prepared'})
        stage.rename(destination)
        LOGGER.info('QSAR preparation: %s (%s samples; %s excluded)', destination, len(samples), summary['excluded_rows'])
        return {'directory': str(destination), **summary}
    except BaseException as error:
        atomic_json(q/'state.json', {'status': 'failed', 'error': str(error)})
        raise


def train_models(root, run, *, python=None, timeout=0, progress=None, resume=False):
    run = training_run(root, run)
    q = run/'qsar'
    with FileLock(str(q/'.operation.lock'), timeout=0):
        summary, settings = load(run/'summary.json'), load(q/'settings.json')
        if not summary['ready_to_train']: raise ValueError(summary['preparation_error'])
        if load(q/'state.json')['status'] in ('trained','selected'):
            raise ValueError('Training already started/completed; prepare a new run to change it')
        # A stale status is not a process lock. Check surviving workers while the
        # operation lock excludes another coordinator, then retain old attempts.
        recover_interrupted_workers(q)
        for name, expected_sha in load(q/'preparation_manifest.json').items():
            if name not in ('input.csv','input.csv.notes.json','settings.input.json','settings.json','rows.json','samples.json','splits.json') or sha(q/name) != expected_sha:
                raise ValueError('Prepared snapshot changed; create a new preparation run')
        expected = summary['input_sha256']
        if sha(q/'input.csv') != expected: raise ValueError('Prepared input snapshot changed')
        splits, all_samples = load(q/'splits.json'), load(q/'samples.json')
        train_ids = set(splits['train_ids'])
        samples = [s for s in all_samples if s['sample_id'] in train_ids]
        if train_ids & set(splits['test_ids']): raise ValueError('Train/test IDs overlap')
        if {s['group_id'] for s in samples} & {s['group_id'] for s in all_samples if s['sample_id'] in splits['test_ids']}:
            raise ValueError('Structure-group leakage into held-out test')
        inputs = {n: sha(q/n) for n in ('input.csv','settings.input.json','settings.json','samples.json','splits.json')}
        if 'input.csv.notes.json' in load(q/'preparation_manifest.json'):
            inputs['input.csv.notes.json'] = sha(notes_path(q/'input.csv'))
        resume_request={}
        if resume:
            from src.qsar.recovery import find_checkpoint
            source=find_checkpoint(q,inputs,settings,samples,splits)
            if source is None:raise ValueError('No verified completed model families found to resume')
            resume_request={'resume_from':str(source),'resume_comparison_sha256':sha(source/'comparison.json')}
        atomic_json(q/'state.json', {'status': 'training', 'input_hashes': inputs})
        attempt = q/('models-'+uuid.uuid4().hex[:12])
        try:
            pool = project_budget(Path(root))
            threads = settings['search']['threads']
            if threads > pool.total: raise ValueError('QSAR threads exceed the project CPU budget')
            with pool.reserve(threads):
                result = invoke(root, q, {'action': 'train', 'settings': settings, 'samples': samples,
                    'splits': splits, 'input_hashes': inputs, 'output_dir': str(attempt),
                    **resume_request,
                    'preparation_environment': summary['preparation_environment']},
                    python=python, timeout=timeout, progress=progress)
            if inputs != {n: sha(q/n) for n in inputs}: raise ValueError('Prepared inputs changed during training')
            if not result.get('recommended_model'): raise ValueError('All candidate models failed; inspect runtime logs and comparison.json')
            atomic_json(q/'comparison.json', result)
            task = settings.get('task','regression')
            keys = ('balanced_accuracy','accuracy','precision','recall','f1','roc_auc','average_precision') if task=='classification' else ('rmse','mae','r2')
            columns = ['model_id','status','features','reused','reused_from',*[f'pooled_outer_cv_{k}' for k in keys],*[f'{k}_{suffix}' for k in keys for suffix in ('mean','std')],'seconds','error']
            comparison_rows = [{**model, **{'pooled_outer_cv_'+k:model.get('pooled_outer_cv',{}).get(k) for k in keys}} for model in result['models']]
            write_csv(q/'comparison.csv', columns, comparison_rows, text_columns=['model_id','status','features','reused_from','error'],
                      notes={'recommendation': result['recommendation_rule'], 'units': summary['output_units'],
                             'task':task, 'decision_threshold':settings.get('classification',{}).get('decision_threshold',0.5) if task=='classification' else None,
                             'validation': 'nested grouped CV; held-out test not read'})
            oof = [{**r, 'model_id': model['model_id']} for model in result['models'] if model['status']=='success' for r in model['oof_predictions']]
            write_csv(q/'validation_predictions.csv', ['model_id','sample_id','outer_fold','feature_set','actual','predicted'], oof,
                      text_columns=['model_id','feature_set'], notes={'kind': 'nested outer-fold predictions', 'units': summary['output_units'],
                      'actual_encoding':'0=inactive, 1=active' if task=='classification' else summary['output_units']})
            atomic_json(q/'state.json', {'status': 'trained', 'model_directory': attempt.name,
                                        'recommended_model': result['recommended_model'], 'input_hashes': inputs})
            summary.update(status='trained')
            atomic_json(run/'summary.json', summary)
            LOGGER.info('QSAR models trained: %s; recommendation %s', run, result['recommended_model'])
            return result
        except BaseException as error:
            atomic_json(q/'state.json', {'status': 'cancelled' if isinstance(error, KeyboardInterrupt) else 'failed', 'error': str(error)})
            raise


def check_bundle(path):
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents, *(path/n for n in ('MANIFEST.json','metadata.json','model.pkl'))):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Model bundle path must not contain links')
    if (path/'MANIFEST.json').stat().st_size > 65536 or (path/'metadata.json').stat().st_size > 8*1024*1024:
        raise ValueError('Model metadata is too large')
    marker = load(path/'MANIFEST.json')
    if marker.get('schema') != 1 or set(marker.get('files', {})) != {'model.pkl','metadata.json'}:
        raise ValueError('Invalid model bundle manifest')
    for name, expected in marker['files'].items():
        target = path/name
        if target.is_symlink() or target.stat().st_size > 512*1024*1024 or sha(target) != expected:
            raise ValueError('Model bundle hash mismatch or oversized file')
    meta = load(path/'metadata.json')
    if meta.get('schema') != 1 or meta.get('kind') != 'dockscreen_qsar_model': raise ValueError('Unsupported model bundle')
    return path.resolve(), meta, sha(path/'MANIFEST.json')


def select_model(root, run, model_id=None, *, python=None, timeout=0, progress=None):
    run = training_run(root, run)
    q = run/'qsar'
    with FileLock(str(q/'.operation.lock'), timeout=0):
        state, comparison = load(q/'state.json'), load(q/'comparison.json')
        if state['status'] not in ('trained','selected'): raise ValueError('Train models before selection')
        model_id = model_id or comparison['recommended_model']
        if model_id not in MODELS: raise ValueError('Unsupported saved model ID')
        if not isinstance(state.get('model_directory'),str) or Path(state['model_directory']).name != state['model_directory'] or not state['model_directory'].startswith('models-'):
            raise ValueError('Invalid saved model directory')
        candidates = {m['model_id']: m for m in comparison['models'] if m['status']=='success'}
        if model_id not in candidates: raise ValueError('Choose a successfully trained model ID from comparison.csv')
        receipt = q/'selection.json'
        if not receipt.exists() and (state['status']=='selected'
                or any((q/name).exists() for name in ('test_predictions.csv','test_predictions.csv.notes.json'))
                or any(load(path).get('action')=='predict' for path in (q/'runtime').glob('*/request.json'))):
            raise ValueError('Model selection is locked: selection.json is missing but held-out test selection/evaluation evidence remains. Restore the original receipt; another test evaluation is not allowed.')
        if receipt.exists():
            previous = load(receipt)
            if previous['model_id'] != model_id:
                raise ValueError('Model selection is locked after test evaluation; do not select another model using test results')
            if previous['status']=='complete': return previous
            if (any((q/name).exists() for name in ('test_predictions.csv','test_predictions.csv.notes.json'))
                    or any(load(path).get('action')=='predict' for path in (q/'runtime').glob('*/request.json'))):
                raise ValueError('Model selection is locked: test evaluation evidence exists but the selection receipt is incomplete. Restore the original completed receipt; another test evaluation is not allowed.')
        for name, expected in state['input_hashes'].items():
            if sha(q/name) != expected: raise ValueError('Training snapshot changed after fitting')
        bundle, metadata, bundle_sha = check_bundle(q/state['model_directory']/model_id/'model')
        if receipt.exists() and load(receipt).get('manifest_sha256') != bundle_sha:
            raise ValueError('Model bundle changed after selection')
        selection = {'model_id': model_id, 'recommended_model': comparison['recommended_model'],
                     'override': model_id != comparison['recommended_model'], 'status': 'selected',
                     'model_bundle': str(bundle), 'manifest_sha256': bundle_sha,
                     'rule': comparison['recommendation_rule'], 'trained_on': 'training_only',
                     'endpoint': metadata['endpoint'], 'units': metadata['output_units']}
        # Commit choice BEFORE revealing held-out test predictions.
        atomic_json(receipt, selection)
        state['status'] = 'selected'
        state['selected_model_id'] = model_id
        state['selected_manifest_sha256'] = bundle_sha
        atomic_json(q/'state.json', state)
        ids = set(load(q/'splits.json')['test_ids'])
        test = [s for s in load(q/'samples.json') if s['sample_id'] in ids]
        with project_budget(Path(root)).reserve(1):
            result = invoke(root, q, {'action': 'predict', 'model_dir': str(bundle), 'trusted_model': True,
                                    'smiles': [s['smiles'] for s in test]}, python=python, timeout=timeout, progress=progress)
        predictions = result['predictions']
        if check_bundle(bundle)[2] != bundle_sha: raise ValueError('Model changed during test evaluation')
        if len(predictions) != len(test) or any(p['status']!='success' for p in predictions):
            raise ValueError('Selected-model test prediction failed; choice stays locked; inspect runtime logs')
        from src.qsar.worker import metrics
        score = metrics([s['target'] for s in test], [p['value'] for p in predictions],metadata.get('task','regression'),
                        (metadata.get('classification') or {}).get('decision_threshold',0.5))
        records = [{**s, 'predicted': p['value']} for s,p in zip(test,predictions)]
        write_csv(q/'test_predictions.csv', ['sample_id','smiles','target','predicted'], records,
                  text_columns=['smiles'], notes={'kind': 'held-out test evaluated only after committed model selection', 'units': metadata['output_units']})
        selection.update(status='complete', held_out_test=score)
        atomic_json(receipt, selection)
        return selection


def screen(root, dataset, model, *, trusted_model=False, smiles_column='smiles', name_column='name',
           id_column=None, delimiter=',', threshold=None, threshold_direction=None, top_n=None,
           rank_direction=None, python=None, timeout=0, progress=None, batch_size=512):
    from src.qsar.streaming import screen as stream_screen
    if progress:progress({'phase':'waiting_for_cpu'})
    with project_budget(Path(root)).reserve(1):
        return stream_screen(root,dataset,model,trusted_model=trusted_model,smiles_column=smiles_column,
            name_column=name_column,id_column=id_column,delimiter=delimiter,threshold=threshold,
            threshold_direction=threshold_direction,top_n=top_n,rank_direction=rank_direction,
            python=python,timeout=timeout,progress=progress,batch_size=batch_size)
