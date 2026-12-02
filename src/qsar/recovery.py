"""Validate completed families in an interrupted local run before explicit reuse."""
import math
from pathlib import Path


def inspect_checkpoint(source,input_hashes,settings,samples,splits,provenance=None):
    from src.qsar import workflow as q
    from src.qsar.worker import METHOD,CORE,metrics,score_summary
    from src.qsar.catalogue import features_for
    source=Path(source)
    if not source.name.startswith('models-') or not source.is_dir():raise ValueError('Invalid checkpoint directory')
    for path in (source,*source.rglob('*')):
        if path.is_symlink() or path.is_junction():raise ValueError('Linked checkpoint files are forbidden')
    document=q.load(source/'comparison.json')
    result={};by_id={s['sample_id']:s for s in samples}
    task=settings.get('task','regression');cutoff=settings.get('classification',{}).get('decision_threshold',.5)
    current=Path(__file__).parent
    for record in document['models']:
        family=record['model_id']
        if record['status']!='success' or family not in settings['search']['models']:continue
        bundle,metadata,manifest_sha=q.check_bundle(source/family/'model')
        if metadata.get('input_hashes')!=input_hashes:continue
        if metadata.get('algorithm')!=family or set(metadata.get('training_sample_ids',[]))!=set(by_id):
            raise ValueError(f'Checkpoint training identity mismatch: {family}')
        trained=metadata['provenance']
        if trained.get('method')!=METHOD:raise ValueError(f'Checkpoint method mismatch: {family}')
        # METHOD must change when scientific search/validation semantics change.
        # training.py may change administratively to add recovery; fit/catalogue/worker must match.
        for name in ('worker.py','fitting.py','catalogue.py'):
            expected=trained.get('adapter_sources',{}).get(name)
            if expected and q.sha(current/name)!=expected:raise ValueError(f'Checkpoint implementation changed: {name}')
        if provenance:
            for package in (*CORE,'torch','chemprop','catboost','xgboost'):
                if trained['versions'].get(package)!=provenance['versions'].get(package):raise ValueError(f'Checkpoint library version changed: {package}')
            expected_device=provenance.get('torch_device')
            if expected_device is not None and not family.startswith('ChemProp'):
                expected_device={**expected_device,'device':'cpu','accelerator':'cpu',
                                 'gpu_name':None,'applies_to':'not_applicable_classical_model'}
            if trained.get('torch_device') != expected_device:
                raise ValueError(f'Checkpoint PyTorch device/provenance changed: {family}; start a new preparation run')
        oof=record.get('oof_predictions',[])
        if len(oof)!=len(by_id) or {r['sample_id'] for r in oof}!=set(by_id):raise ValueError(f'Incomplete checkpoint validation: {family}')
        for row in oof:
            if (row['actual']!=by_id[row['sample_id']]['target'] or row['outer_fold']!=splits['outer_folds'][str(row['sample_id'])]
                    or not math.isfinite(row['predicted']) or row.get('feature_set',record['features']) not in features_for(settings,family)):
                raise ValueError(f'Checkpoint validation/split mismatch: {family}')
        pooled=metrics([r['actual'] for r in oof],[r['predicted'] for r in oof],task,cutoff)
        fold_scores=[]
        for fold in sorted({row['outer_fold'] for row in oof}):
            rows=[row for row in oof if row['outer_fold']==fold]
            fold_scores.append(metrics([r['actual'] for r in rows],[r['predicted'] for r in rows],task,cutoff))
        for name,value in pooled.items():
            old=record['pooled_outer_cv'].get(name)
            if old is None and value is None:continue
            if old is None or value is None or not math.isclose(old,value,rel_tol=1e-9,abs_tol=1e-10):
                raise ValueError(f'Checkpoint validation metric mismatch: {family}/{name}')
        for name,value in score_summary(fold_scores,task).items():
            old=record.get(name)
            if old is None and value is None:continue
            if old is None or value is None or not math.isclose(old,value,rel_tol=1e-9,abs_tol=1e-10):
                raise ValueError(f'Checkpoint fold metric mismatch: {family}/{name}')
        result[family]={**record,'reused':True,'reused_from':str(source),'reused_manifest_sha256':manifest_sha}
    return result


def find_checkpoint(directory,input_hashes,settings,samples,splits):
    candidates=[]
    for source in Path(directory).glob('models-*'):
        if (source/'comparison.json').is_file():
            records=inspect_checkpoint(source,input_hashes,settings,samples,splits)
            if records:candidates.append((len(records),source.stat().st_mtime_ns,source))
    return max(candidates,key=lambda item:item[:2])[2] if candidates else None
