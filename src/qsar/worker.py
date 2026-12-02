"""QSARtuna 4.0.1 adapter, executed only by the separate QSAR interpreter."""
import hashlib
import importlib.metadata as md
import json
import math
import os
import platform
from pathlib import Path
import sys
import time
import traceback
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))

BACKEND_VERSION = '4.0.1'
BACKEND_COMMIT = '664f73e3a9f68aaf788ee6a92a4889778ddeaf84'
METHOD = 'dockscreen-qsartuna-nested-featuresearch-device-v4'
COMPATIBLE_METHODS = (METHOD,'dockscreen-qsartuna-nested-featuresearch-v3',
                      'dockscreen-qsartuna-nested-fixedfold-v2','dockscreen-qsartuna-nested-fixedfold-v1')
CORE = ('qsartuna', 'rdkit', 'numpy', 'scikit-learn', 'dill', 'apischema', 'pandas', 'optuna')


def save(path, value, *, retries=5):
    path = Path(path)
    content = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)+'\n'
    temp = path.with_name('.'+path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        temp.write_text(content,encoding='utf-8')
        for attempt in range(retries+1):
            try:
                os.replace(temp,path)
                return
            except PermissionError:
                # Windows readers/antivirus can briefly prevent atomic replacement.
                if attempt==retries: raise
                time.sleep(min(.01*2**attempt,.1))
    finally:
        try: temp.unlink(missing_ok=True)
        except OSError: pass  # Cleanup must not mask a failed critical write.


def report_progress(path,event):
    """Progress is advisory; a locked indicator must never invalidate a fitted model."""
    try:
        save(path,event,retries=2)
        return True
    except OSError:
        return False


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def execution_device(mode='auto', *, neural=True):
    from src.core.torch_device import resolve_device,validate_mode
    validate_mode(mode)
    # Ordinary estimators do not execute PyTorch kernels. Their actual CPU
    # execution must not be presented as a GPU-accelerated calculation.
    value=resolve_device(mode if neural else 'cpu')
    value.update(requested=mode,applies_to='pytorch_neural_models' if neural else 'not_applicable_classical_model')
    return value


def annotate_device_error(error, device):
    """Keep operation-local execution context without changing exception type.

    Metadata construction is deliberately side-effect free. Preserve a more
    specific nested context, and never replace the original computation error
    if an unusual third-party exception refuses diagnostic attributes.
    """
    try:
        if device is not None and getattr(error, '_dockscreen_torch_device', None) is None:
            error._dockscreen_torch_device = dict(device)
    except Exception:
        pass


def fatal_compute_error(error, device):
    """Do not turn resource/device failures into row retries or CPU fallback."""
    message=str(error).lower()
    return (device.get('accelerator')=='gpu' or isinstance(error,MemoryError)
            or type(error).__name__ in ('OutOfMemoryError','AcceleratorError')
            or any(token in message for token in ('out of memory','cuda error','cudnn','cublas','device-side assert')))


def probe(profile=None, *, device_mode='auto', neural=True):
    dist = md.distribution('qsartuna')
    direct = json.loads(dist.read_text('direct_url.json') or '{}')
    if dist.version != BACKEND_VERSION or direct.get('vcs_info', {}).get('commit_id') != BACKEND_COMMIT:
        raise ValueError('QSARtuna version/source does not match the pinned 4.0.1 commit; use py -3.12 scripts/install.py --qsar')
    versions = {d.metadata['Name'].lower().replace('_', '-'): d.version for d in md.distributions()}
    if profile:
        if profile.get('version') != BACKEND_VERSION or profile.get('commit') != BACKEND_COMMIT:
            raise ValueError('Environment profile differs from supported QSARtuna version/commit')
        for pin in profile['requirements']:
            package, expected = pin.split('==')
            actual = versions.get(package.lower().replace('_','-'), '')
            if actual.split('+')[0] != expected:
                raise ValueError(f'Pinned QSAR environment mismatch: {pin}; installed {actual or "missing"}')
    return {'backend': 'qsartuna', 'version': dist.version, 'commit': BACKEND_COMMIT,
            'method': METHOD, 'versions': versions, 'python': sys.version,
            'worker_sha256': digest(__file__),
            'adapter_sources':{name:digest(Path(__file__).with_name(name)) for name in ('worker.py','training.py','fitting.py','catalogue.py')},
            'platform': platform.platform(), 'environment_profile': profile,
            'torch_device':execution_device(device_mode,neural=neural)}


def metrics(actual, predicted, task='regression', threshold=0.5):
    import numpy as np
    y, p = np.asarray(actual, dtype=float), np.asarray(predicted, dtype=float)
    if len(y) != len(p) or len(y) == 0 or not np.isfinite(y).all() or not np.isfinite(p).all():
        raise ValueError('Cannot score empty, nonfinite or mismatched QSAR predictions')
    if task == 'classification':
        if not np.isin(y,[0,1]).all() or not ((p>=0)&(p<=1)).all():
            raise ValueError('Classification needs binary labels and finite scores in 0..1')
        positive, negative = y==1, y==0
        if not positive.any() or not negative.any(): raise ValueError('Both classes required to score classification')
        labels = p>=threshold
        tp,tn = int(np.sum(labels & positive)),int(np.sum(~labels & negative))
        fp,fn = int(np.sum(labels & negative)),int(np.sum(~labels & positive))
        precision = tp/(tp+fp) if tp+fp else 0.0
        recall = tp/(tp+fn)
        # ROC-AUC and AP use complete tied-score groups, independent of row order.
        order = np.argsort(-p,kind='stable')
        sorted_y, sorted_p = y[order], p[order]
        ends = np.r_[np.flatnonzero(np.diff(sorted_p)),len(y)-1]
        true_positive = np.cumsum(sorted_y)[ends]
        false_positive = (ends+1)-true_positive
        tpr = np.r_[0,true_positive/positive.sum()]
        fpr = np.r_[0,false_positive/negative.sum()]
        auc = float(np.sum(np.diff(fpr)*(tpr[1:]+tpr[:-1])/2))
        ap = float(np.sum(np.diff(tpr)*true_positive/(ends+1)))
        return {'balanced_accuracy':(recall+tn/(tn+fp))/2, 'accuracy':(tp+tn)/len(y),
                'precision':precision, 'recall':recall, 'f1':2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else 0.0,
                'roc_auc':auc,'average_precision':ap,'tp':tp,'tn':tn,'fp':fp,'fn':fn,'n':len(y)}
    mse = float(np.mean((p-y)**2))
    ss = float(np.sum((y-np.mean(y))**2))
    return {'rmse': math.sqrt(mse), 'mae': float(np.mean(np.abs(p-y))),
            'r2': 1-float(np.sum((p-y)**2))/ss if len(y) > 1 and ss > 0 else None, 'n': len(y)}


def score_summary(values, task='regression'):
    import statistics
    result = {}
    keys = ('balanced_accuracy','accuracy','precision','recall','f1','roc_auc','average_precision') if task=='classification' else ('rmse','mae','r2')
    for key in keys:
        finite = [v[key] for v in values if v[key] is not None]
        result[key+'_mean'] = statistics.mean(finite) if finite else None
        result[key+'_std'] = statistics.stdev(finite) if len(finite) > 1 else None
    return result


def estimator(algorithm, seed, threads):
    est = algorithm.estimator()
    params = est.get_params()
    overrides = {}
    for key in params:
        if key.split('__')[-1] == 'random_state': overrides[key] = seed
        if key.split('__')[-1] == 'n_jobs': overrides[key] = threads
    est.set_params(**overrides)
    return est


def search_parameters(family, smallest_inner_train, settings=None):
    search=(settings or {}).get('search',{})
    if family.startswith('RandomForest'):
        return {'max_depth': {'low':2,'high':12}, 'n_estimators':{'low':30,'high':search.get('random_forest_max_trees',2000)},'max_features':['auto','sqrt']}
    if family=='Ridge': return {'alpha':{'low':0.01,'high':100.0}}
    if family=='Lasso': return {'alpha':{'low':0.00001,'high':2.0},'max_iter':{'low':1000,'high':3000,'step':1000},'tol':{'low':0.0001,'high':0.01}}
    if family in ('SVR','SVC'): return {'C':{'low':0.01,'high':100.0},'gamma':{'low':0.0001,'high':0.1}}
    if family=='LogisticRegression': return {'C':{'low':0.01,'high':100.0},'solver':['lbfgs']}
    if family.startswith('KNeighbors'):
        return {'n_neighbors':{'low':1,'high':min(10,smallest_inner_train)},'weights':['uniform','distance'],'metric':['euclidean','manhattan']}
    if family=='AdaBoostClassifier':
        return {'n_estimators':{'low':10,'high':80},'learning_rate':{'low':0.01,'high':1.0},'max_depth':{'low':1,'high':3}}
    if family.startswith('CatBoost'):
        return {'n_estimators':{'low':50,'high':500},'depth':{'low':3,'high':8},'learning_rate':{'low':0.01,'high':0.3},
                'l2_leaf_reg':{'low':0.01,'high':10.0},'random_strength':{'low':0.01,'high':10.0}}
    if family.startswith('XGB'):
        return {'n_estimators':{'low':50,'high':500},'max_depth':{'low':2,'high':10},'learning_rate':{'low':0.01,'high':0.3},
                'subsample':{'low':0.6,'high':1.0},'colsample_bytree':{'low':0.6,'high':1.0},'gamma':{'low':0.0001,'high':1.0}}
    if family.startswith('ChemProp'):
        return {'epochs':search.get('chemprop_epochs',30),'ensemble_size':1,'patience':10,
                'depth':{'low':2,'high':4,'step':1},'ffn_hidden_dim':{'low':300,'high':600,'step':100},
                'message_hidden_dim':{'low':300,'high':600,'step':100},'ffn_num_layers':{'low':1,'high':2,'step':1},
                'max_lr':{'low':0.001,'high':0.003},'warmup_epochs_ratio':{'low':0.1,'high':0.1,'step':0.1}}
    raise ValueError('Unsupported model family')


def predict_values(model, X, task, device=None):
    if type(model).__module__.startswith('optunaz.algorithms.chem_prop'):
        from src.qsar.fitting import chemprop_prediction_context
        with chemprop_prediction_context(device or execution_device('auto')):
            return model.predict_proba(X)[:,1] if task=='classification' else model.predict(X)
    if task=='classification':
        import numpy as np
        if list(model.classes_) != [0,1]: raise ValueError('Classifier class mapping must be [0,1]')
        values = np.asarray(model.predict_proba(X))[:,1]
        if not np.isfinite(values).all() or not ((values>=0)&(values<=1)).all():
            raise ValueError('Invalid classifier score')
        return values
    return model.predict(X)


def train(request, progress):
    from src.qsar.training import train as run_training
    return run_training(request,progress)


def load_model(request):
    import numpy as np
    bundle = Path(request['model_dir'])
    manifest = json.loads((bundle/'MANIFEST.json').read_text(encoding='utf-8'))
    if set(manifest.get('files', {})) != {'metadata.json', 'model.pkl'}:
        raise ValueError('Invalid model bundle file list')
    for name, expected in manifest['files'].items():
        if (bundle/name).is_symlink() or digest(bundle/name) != expected: raise ValueError('Model bundle hash mismatch')
    metadata = json.loads((bundle/'metadata.json').read_text(encoding='utf-8'))
    if metadata.get('kind') != 'dockscreen_qsar_model' or metadata.get('schema') != 1:
        raise ValueError('Only versioned DockScreen QSAR model bundles are supported')
    neural=metadata.get('algorithm','').startswith('ChemProp')
    provenance = probe(request.get('environment_profile'),device_mode=request.get('torch_device','auto'),neural=neural)
    trained = metadata['provenance']
    if trained['method'] not in COMPATIBLE_METHODS or trained['commit'] != BACKEND_COMMIT:
        raise ValueError('Model/backend method mismatch')
    for package in CORE:
        if trained['versions'].get(package) != provenance['versions'].get(package):
            raise ValueError(f'Model environment version differs: {package}')
    if neural:
        for package in ('chemprop', 'torch'):
            previous = trained['versions'].get(package, '')
            current = provenance['versions'].get(package, '')
            if package == 'torch':
                previous, current = previous.split('+')[0], current.split('+')[0]
            if not previous or previous != current:
                raise ValueError(f'Neural model environment version differs: {package}; use its original environment')
    # The caller has explicitly accepted trusted local serialized code.
    if request.get('trusted_model') is not True: raise ValueError('Explicit trust confirmation required before loading a model')
    import dill
    with (bundle/'model.pkl').open('rb') as stream: model = dill.load(stream)
    if hasattr(model.predictor,'get_params'):
        params=model.predictor.get_params()
        controls={key:1 for key in params if key.split('__')[-1]=='n_jobs'}
        controls.update({key:0 for key in params if key.split('__')[-1]=='num_workers'})
        if controls:model.predictor.set_params(**controls)
        if 'thread_count' in params:
            from functools import partial
            for name in ('predict','predict_proba'):
                if hasattr(model.predictor,name):setattr(model.predictor,name,partial(getattr(model.predictor,name),thread_count=1))
    provenance['inference_threads'] = 1
    return model,metadata,provenance


def predict(request,progress,*,loaded=None):
    import numpy as np
    model,metadata,provenance=loaded if loaded is not None else load_model(request)
    def values_for(batch):
        if metadata.get('algorithm','').startswith('ChemProp'):
            from src.qsar.fitting import chemprop_prediction_context
            with chemprop_prediction_context(provenance['torch_device']):return model.predict_from_smiles(batch,uncert=False,sim_to_train=False)
        return model.predict_from_smiles(batch,uncert=False,sim_to_train=False)
    output = []
    smiles = request['smiles']
    for start in range(0, len(smiles), 128):
        batch = smiles[start:start+128]
        try:
            values = values_for(batch)
            if len(values) != len(batch): raise ValueError('Prediction count mismatch')
            output.extend({'status': 'success', 'value': float(v)} if np.isfinite(v)
                          else {'status': 'prediction_failed', 'error': 'QSARtuna feature/prediction failure'} for v in values)
        except BaseException as error:
            annotate_device_error(error,provenance.get('torch_device'))
            if not isinstance(error,Exception) or fatal_compute_error(error,provenance.get('torch_device',{})):raise
            # Preserve individual statuses; a bad batch must not hide valid molecules.
            for item in batch:
                try:
                    value = float(values_for([item])[0])
                    if not math.isfinite(value): raise ValueError('Nonfinite prediction')
                    output.append({'status': 'success', 'value': value})
                except BaseException as individual:
                    annotate_device_error(individual,provenance.get('torch_device'))
                    if not isinstance(individual,Exception) or fatal_compute_error(individual,provenance.get('torch_device',{})):raise
                    output.append({'status': 'prediction_failed', 'error': str(individual), 'batch_error': str(error)})
        progress('predicting', completed=len(output), total=len(smiles))
    return {'predictions': output, 'provenance': provenance, 'model_metadata': metadata}


def predict_file(request,progress):
    loaded=load_model(request)
    size=request['batch_size']
    if type(size) is not int or not 16<=size<=4096:raise ValueError('Invalid prediction batch size')
    completed=0
    with Path(request['input_file']).open(encoding='utf-8') as source,Path(request['output_file']).open('x',encoding='utf-8') as target:
        batch=[]
        def flush():
            nonlocal completed
            result=predict({'smiles':[row['smiles'] for row in batch]},lambda *args,**kwargs:None,loaded=loaded)
            for row,value in zip(batch,result['predictions']):
                target.write(json.dumps({'row_id':row['row_id'],**value},ensure_ascii=False,allow_nan=False)+'\n')
            completed+=len(batch);target.flush()
            progress('predicting',completed=completed,total=request['row_count'])
        for line in source:
            batch.append(json.loads(line))
            if len(batch)==size:flush();batch.clear()
        if batch:flush()
    if completed!=request['row_count']:raise ValueError('Prepared prediction row count mismatch')
    return {'row_count':completed,'predictions_file':request['output_file'],'provenance':loaded[2]}


def main():
    request_file, response_file = map(Path, sys.argv[1:3])
    request = json.loads(request_file.read_text(encoding='utf-8'))
    progress_warning = False
    def progress(phase, **counts):
        nonlocal progress_warning
        if not report_progress(request_file.parent/'progress.json',{'phase':phase,**counts}) and not progress_warning:
            print('Warning: progress indicator could not be updated; calculation continues. Result writes remain mandatory.',file=sys.stderr,flush=True)
            progress_warning = True
    try:
        progress('loading')
        action = request['action']
        result = probe(request.get('environment_profile'),device_mode=request.get('torch_device','auto')) if action == 'probe' else train(request, progress) if action == 'train' else predict(request, progress) if action == 'predict' else predict_file(request,progress) if action=='predict_file' else None
        if result is None: raise ValueError('Unknown QSAR action')
        save(response_file, result)
        return 0
    except BaseException as error:
        traceback.print_exc()
        save(response_file, {'error': str(error), 'type': type(error).__name__,
                             'requested_torch_device':request.get('torch_device','auto'),
                             'torch_device':getattr(error, '_dockscreen_torch_device', None)})
        return 130 if isinstance(error, KeyboardInterrupt) else 1


if __name__ == '__main__':
    raise SystemExit(main())
