"""Fit-time adapters: fold-local scaling, grouped SVC calibration and graph validation."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch


def feature_descriptor(name,settings):
    from optunaz import descriptors as d
    fp=settings['search']['fingerprint']
    if name in ('ECFP','ECFP_r3'):
        return d.ECFP.new(radius=3 if name=='ECFP_r3' else fp['radius'],nBits=fp['nBits'])
    if name=='ECFP_counts': return d.ECFP_counts.new(radius=fp['radius'],nBits=fp['nBits'],useFeatures=False)
    if name=='MACCS_keys': return d.MACCS_keys.new()
    if name=='RDKit2D': return d.UnscaledPhyschemDescriptors.new()
    if name=='Graph': return d.SmilesFromFile.new()
    raise ValueError('Unsupported feature set')


def grouped_internal_folds(indices,samples,y,seed,task):
    import numpy as np
    from sklearn.model_selection import StratifiedGroupKFold,GroupKFold
    groups=[samples[i]['group_id'] for i in indices]
    target=np.asarray(y)[indices]
    if task=='classification':
        splitter=StratifiedGroupKFold(n_splits=2,shuffle=True,random_state=seed)
        splits=list(splitter.split(np.zeros(len(indices)),target,groups))
    else: splits=list(GroupKFold(n_splits=2).split(np.zeros(len(indices)),target,groups))
    for a,b in splits:
        if set(groups[i] for i in a)&set(groups[i] for i in b): raise ValueError('Internal group leakage')
        if task=='classification' and (set(target[a])!={0,1} or set(target[b])!={0,1}):
            raise ValueError('SVC/Chemprop internal validation needs both classes per grouped fold; more independent groups are required')
    return splits


@contextmanager
def trusted_checkpoint_loading():
    # Only self-created training checkpoints or an explicitly trusted, hash-checked bundle.
    # Native Chemprop 2.2.1 checkpoints include Lightning metadata, not just tensors.
    with patch.dict(os.environ,{'TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD':'1'}):yield


@contextmanager
def chemprop_training_context(splits_file, device=None):
    """Scoped CLI configuration, no patches to installed source or persistent global state."""
    from optunaz.algorithms import chem_prop as cp
    original=cp.TrainSubcommand.func
    named_temp=tempfile.NamedTemporaryFile
    def run(args):
        args.splits_file=Path(splits_file)
        args.splits_column=None
        args.accelerator=(device or {'accelerator':'cpu'})['accelerator']
        args.devices=1
        args.num_workers=0
        return original(args)
    def reopenable(*args,**kwargs):
        if os.name=='nt' and kwargs.get('delete',True): kwargs.setdefault('delete_on_close',False)
        return named_temp(*args,**kwargs)
    with trusted_checkpoint_loading(),patch.object(cp.TrainSubcommand,'func',staticmethod(run)),patch.object(tempfile,'NamedTemporaryFile',reopenable):
        yield


@contextmanager
def chemprop_prediction_context(device):
    """Set the Lightning execution device on upstream's public prediction CLI.

    Chemprop stages trusted checkpoint tensors on CPU, then its Trainer moves
    models and batches to this explicit device. No upstream files are changed.
    """
    from optunaz.algorithms import chem_prop as cp
    original=cp.PredictSubcommand.func
    def run(args):
        args.accelerator=device['accelerator']
        args.devices=1
        args.num_workers=0
        return original(args)
    with trusted_checkpoint_loading(),patch.object(cp.PredictSubcommand,'func',staticmethod(run)):
        yield


def fit_algorithm(algorithm,X,y,indices,samples,seed,threads,task,feature,location,device=None):
    from src.qsar.worker import estimator,save
    import numpy as np
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    family=algorithm.name
    model=estimator(algorithm,seed,threads)
    if family.startswith('CatBoost'):
        from catboost import CatBoostClassifier,CatBoostRegressor
        factory=CatBoostClassifier if task=='classification' else CatBoostRegressor
        # The upstream wrapper hardcodes seed=42 and hides thread_count.
        model=factory(**model.get_params(),random_seed=seed,thread_count=threads,verbose=False,allow_writing_files=False)
    if family.startswith('ChemProp'):
        folds=grouped_internal_folds(indices,samples,y,seed,task)
        train,validation=folds[0]
        signature=hashlib.sha256(json.dumps([seed,indices]).encode()).hexdigest()[:16]
        split_file=Path(location)/f'chemprop-split-{signature}.json'
        save(split_file,[{'train':train.tolist(),'val':validation.tolist(),'test':[]}])
        save(split_file.with_suffix('.ids.json'),{'train_ids':[samples[indices[i]]['sample_id'] for i in train],
             'validation_ids':[samples[indices[i]]['sample_id'] for i in validation],
             'policy':'grouped internal early stopping; external validation/test never supplied'})
        model.set_params(seed=seed,num_workers=0)
        with chemprop_training_context(split_file,device): model.fit(X[indices],np.asarray(y)[indices])
        return model
    if feature=='RDKit2D' or family in ('Ridge','Lasso','SVR','SVC','LogisticRegression','KNeighborsClassifier','KNeighborsRegressor'):
        model=make_pipeline(StandardScaler(),model)
    if family=='SVC':
        from sklearn.calibration import CalibratedClassifierCV
        # Disable libsvm's hidden ungrouped probability CV. All calibration folds are saved.
        model.steps[-1][1].set_params(probability=False)
        splits=grouped_internal_folds(indices,samples,y,seed,task)
        signature=hashlib.sha256(json.dumps([seed,indices]).encode()).hexdigest()[:16]
        save(Path(location)/f'svc-calibration-{signature}.json',[
            {'train_ids':[samples[indices[i]]['sample_id'] for i in a],
             'validation_ids':[samples[indices[i]]['sample_id'] for i in b]} for a,b in splits])
        model=CalibratedClassifierCV(model,method='sigmoid',cv=splits,ensemble=False,n_jobs=1)
    return model.fit(X[indices],np.asarray(y)[indices])
