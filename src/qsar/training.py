"""Native QSARtuna search over models, parameters and molecular feature sets."""
import math
from pathlib import Path
import time
import traceback
import shutil

from src.qsar.catalogue import features_for,trials_for,planned_trials
from src.qsar.fitting import feature_descriptor,fit_algorithm


def train(request,progress):
    import csv
    import dill
    import numpy as np
    import optuna
    from apischema import deserialize,serialize
    from optunaz.config.optconfig import OptimizationConfig
    from optunaz.config.buildconfig import AnyAlgorithm
    from optunaz.config.build_from_opt import suggest_alg_params
    from optunaz.config import ModelMode
    from optunaz.descriptors import descriptor_from_config
    from optunaz.model_writer import wrap_model
    from optunaz.three_step_opt_build_merge import run_study
    from threadpoolctl import threadpool_limits
    from src.qsar.worker import probe,save,digest,metrics,score_summary,search_parameters,predict_values,execution_device,fatal_compute_error,annotate_device_error

    device_mode=request.get('torch_device','auto')
    neural=any(name.startswith('ChemProp') for name in request['settings']['search']['models'])
    provenance=probe(request.get('environment_profile'),device_mode=device_mode,neural=neural)
    device=provenance['torch_device']
    directory=Path(request['output_dir']);directory.mkdir(parents=True,exist_ok=False)
    settings,samples,splits=request['settings'],request['samples'],request['splits']
    validation,search=settings['validation'],settings['search']
    seed,threads=validation['seed'],search['threads']
    task=settings.get('task','regression')
    cutoff=settings.get('classification',{}).get('decision_threshold',0.5)
    primary='balanced_accuracy' if task=='classification' else 'rmse'
    y=np.asarray([s['target'] for s in samples],dtype=float)
    if {s['sample_id'] for s in samples}!=set(splits['train_ids']): raise ValueError('Worker must receive training rows only')
    total=planned_trials(settings);completed=0;results=[];feature_cache={}
    reused={}
    if request.get('resume_from'):
        from src.qsar.recovery import inspect_checkpoint
        source=Path(request['resume_from'])
        if source.parent.resolve()!=directory.parent.resolve() or source.resolve()==directory.resolve():raise ValueError('Checkpoint must belong to this same training run')
        if digest(source/'comparison.json')!=request['resume_comparison_sha256']:raise ValueError('Checkpoint comparison changed before resuming')
        reused=inspect_checkpoint(source,request['input_hashes'],settings,samples,splits,provenance)
        if not reused:raise ValueError('Checkpoint contains no reusable completed families')
        save(directory/'resume_source.json',{'source':str(source),'comparison_sha256':request['resume_comparison_sha256'],
             'models':list(reused),'policy':'same input/settings/splits, method, fit code, library versions, model hashes and OOF metrics; unfinished families restart'})

    def features(name):
        if name not in feature_cache:
            descriptor=feature_descriptor(name,settings)
            X,failed=descriptor_from_config([s['smiles'] for s in samples],descriptor)
            if failed: raise ValueError(f'{name} cannot featurize sample IDs {[samples[i]["sample_id"] for i in failed]}')
            X=np.asarray(X)
            if name!='Graph' and not np.isfinite(X.astype(float)).all(): raise ValueError(f'Nonfinite {name} features')
            feature_cache[name]=(X,descriptor)
        return feature_cache[name]

    def tune(family,indices,assignments,location,phase_seed,label):
        nonlocal completed
        location.mkdir(parents=True)
        dataset=location/'training.csv'
        with dataset.open('w',encoding='utf-8',newline='') as stream:
            writer=csv.writer(stream);writer.writerow(['smiles','activity'])
            writer.writerows((samples[i]['smiles'],float(y[i])) for i in indices)
        inner=[]
        for fold in sorted(set(assignments.values())):
            a=[i for i in indices if assignments[str(samples[i]['sample_id'])]!=fold]
            b=[i for i in indices if assignments[str(samples[i]['sample_id'])]==fold]
            if not a or not b or {samples[i]['group_id'] for i in a}&{samples[i]['group_id'] for i in b}: raise ValueError('Invalid saved inner folds')
            inner.append((a,b))
        save(location/'fixed_folds.json',[{'train_ids':[samples[i]['sample_id'] for i in a],
                                          'validation_ids':[samples[i]['sample_id'] for i in b]} for a,b in inner])
        options=features_for(settings,family)
        descriptors=[feature_descriptor(f,settings) for f in options]
        raw={'task':'optimization','name':family,
             'description':'DockScreen grouped nested adapter; fixed_folds.json and saved internal splits are authoritative; reproduce via DockScreen.',
             'data':{'training_dataset_file':str(dataset),'input_column':'smiles','response_column':'activity',
                     'response_type':task,'split_strategy':{'name':'NoSplitting'},'deduplication_strategy':{'name':'KeepAllNoDeduplication'}},
             'settings':{'mode':task,'direction':'maximize','scoring':'balanced_accuracy' if task=='classification' else 'neg_mean_squared_error',
                         'n_trials':trials_for(settings,family),'n_startup_trials':min(3,trials_for(settings,family)),
                         'n_splits':validation['inner_folds'],'n_replicates':1,'random_seed':phase_seed,'n_jobs':threads,
                         'use_cache':False,'split_chemprop':False,'track_to_mlflow':False,
                         'optimization_split_strategy':{'name':'Random','seed':phase_seed}},
             'algorithms':[{'name':family,'parameters':search_parameters(family,min(len(a) for a,_ in inner),settings)}],
             'descriptors':[serialize(d) for d in descriptors]}
        save(location/'qsartuna_config.json',raw)
        opt=deserialize(OptimizationConfig,raw)

        class Objective:
            cache=None
            def __call__(self,trial):
                nonlocal completed
                name=trial.suggest_categorical('dockscreen_feature_set',options)
                if trial.number==0:
                    # Guarantee coverage before adaptive selection; public Optuna queue API.
                    for feature in options:
                        if feature!=name: trial.study.enqueue_trial({'dockscreen_feature_set':feature})
                trial.set_user_attr('trial_ran',True)
                trial.set_user_attr('feature_set',name)
                try:
                    algorithm=suggest_alg_params(trial,opt.algorithms[0])
                    X,_=features(name)
                    actual,predicted,fold_scores=[],[],[]
                    for a,b in inner:
                        fitted=fit_algorithm(algorithm,X,y,a,samples,phase_seed,threads,task,name,location,device=device)
                        values=predict_values(fitted,X[b],task,device=device)
                        fold_scores.append(metrics(y[b],values,task,cutoff))
                        actual.extend(y[b]);predicted.extend(values)
                    trial.set_user_attr('build_algorithm',serialize(algorithm))
                    trial.set_user_attr('fixed_fold_metrics',fold_scores)
                    score=metrics(actual,predicted,task,cutoff)[primary]
                    return score if task=='classification' else -score**2
                except Exception as error:
                    if fatal_compute_error(error,device) and family.startswith('ChemProp'):raise
                    traceback.print_exc();trial.set_user_attr('failure',str(error))
                    raise optuna.TrialPruned(str(error)) from error
                finally:
                    completed+=1
                    progress('training',completed=completed,total=total,model=family,feature=name,fold=label)
        budget=trials_for(settings,family)
        study=run_study(opt,f'{family}-{label}',Objective(),min(3,budget),budget,phase_seed,storage=False)
        save(location/'trials.json',[{'number':t.number,'state':t.state.name,
             'value':t.value if t.value is not None and math.isfinite(t.value) else None,'params':t.params,'attributes':t.user_attrs} for t in study.trials])
        if not any(t.state==optuna.trial.TrialState.COMPLETE and t.value is not None and math.isfinite(t.value) for t in study.trials):
            raise ValueError('No finite successful trial; inspect trials.json and worker.log')
        best=study.best_trial
        algorithm=deserialize(AnyAlgorithm,best.user_attrs['build_algorithm'])
        name=best.user_attrs['feature_set'];X,descriptor=features(name)
        save(location/'best_algorithm.json',{'algorithm':serialize(algorithm),'feature_set':name,'descriptor':serialize(descriptor)})
        return fit_algorithm(algorithm,X,y,indices,samples,phase_seed,threads,task,name,location,device=device),descriptor,name,serialize(algorithm)

    with threadpool_limits(limits=threads):
        for family in search['models']:
            started=time.monotonic();family_dir=directory/family
            device=execution_device(device_mode,neural=family.startswith('ChemProp'))
            if family in reused:
                shutil.copytree(Path(request['resume_from'])/family,family_dir)
                from src.qsar.workflow import check_bundle
                if check_bundle(family_dir/'model')[2]!=reused[family]['reused_manifest_sha256']:
                    raise ValueError('Checkpoint model changed while being copied')
                results.append(reused[family]);completed+=trials_for(settings,family)*(validation['outer_folds']+1)
                save(directory/'comparison.json',{'models':results,'provenance':provenance})
                progress('resuming',completed=completed,total=total,model=family,feature=reused[family]['features'])
                continue
            try:
                oof,fold_scores,selected_features=[],[],[]
                for fold in range(validation['outer_folds']):
                    a=[i for i,s in enumerate(samples) if splits['outer_folds'][str(s['sample_id'])]!=fold]
                    b=[i for i,s in enumerate(samples) if splits['outer_folds'][str(s['sample_id'])]==fold]
                    model,descriptor,feature,_=tune(family,a,splits['inner_folds'][str(fold)],family_dir/f'outer-{fold}',(seed+fold+1)%4294967296,fold)
                    values=predict_values(model,features(feature)[0][b],task,device=device)
                    fold_scores.append(metrics(y[b],values,task,cutoff));selected_features.append(feature)
                    oof.extend({'sample_id':samples[i]['sample_id'],'outer_fold':fold,'actual':float(y[i]),'predicted':float(p),'feature_set':feature} for i,p in zip(b,values))
                model,descriptor,feature,algorithm=tune(family,list(range(len(samples))),splits['final_inner_folds'],family_dir/'final',(seed+200)%4294967296,'final')
                bundle=family_dir/'model';bundle.mkdir()
                wrapped=wrap_model(model,descriptor,ModelMode.CLASSIFICATION if task=='classification' else ModelMode.REGRESSION,metadata=None)
                with (bundle/'model.pkl').open('wb') as stream:dill.dump(wrapped,stream)
                data=settings['data']
                family_device=device
                family_provenance={**provenance,'torch_device':family_device}
                metadata={'schema':1,'kind':'dockscreen_qsar_model','task':task,'algorithm':family,'algorithm_config':algorithm,
                    'feature_set':feature,'feature_config':serialize(descriptor),'feature_search':features_for(settings,family),
                    'preprocessing':'fold-local StandardScaler where applicable; saved in predictor',
                    'endpoint':data['endpoint'],'input_units':data['units'],'transform':data['transform'],
                    'output_units':'classifier_score_0_1' if task=='classification' else 'p'+data['endpoint'] if data['transform']=='pActivity' else data['units'],
                    'preparation':data,'classification':settings.get('classification') if task=='classification' else None,
                    'trained_on':'training_only','no_train_test_merge':True,'preparation_environment':request['preparation_environment'],
                    'training_sample_ids':[s['sample_id'] for s in samples],'provenance':family_provenance,'input_hashes':request['input_hashes']}
                save(bundle/'metadata.json',metadata)
                save(bundle/'MANIFEST.json',{'schema':1,'files':{n:digest(bundle/n) for n in ('model.pkl','metadata.json')}})
                pooled=metrics([r['actual'] for r in oof],[r['predicted'] for r in oof],task,cutoff)
                result={'model_id':family,'status':'success','features':feature,'outer_features':selected_features,'task':task,
                    'pooled_outer_cv':pooled,'folds':fold_scores,**score_summary(fold_scores,task),'oof_predictions':oof,
                    'model_relative':f'{family}/model','seconds':time.monotonic()-started,'torch_device':family_device}
            except BaseException as error:
                annotate_device_error(error,device)
                if not isinstance(error,Exception):raise
                if fatal_compute_error(error,device) and family.startswith('ChemProp'):raise
                traceback.print_exc();result={'model_id':family,'status':'failed','error':str(error),'seconds':time.monotonic()-started}
            results.append(result);save(directory/'comparison.json',{'models':results,'provenance':provenance})
    successful=[m for m in results if m['status']=='success']
    recommended=min(successful,key=lambda m:((-1 if task=='classification' else 1)*m['pooled_outer_cv'][primary],m['model_id']))['model_id'] if successful else None
    return {'models':results,'recommended_model':recommended,'task':task,'primary_metric':primary,
        'recommendation_rule':('highest pooled nested outer-CV balanced accuracy' if task=='classification' else 'lowest pooled nested outer-CV RMSE')+'; model + features chosen only inside training folds; exact ties by model ID; held-out test not read',
        'provenance':provenance,'output_dir':str(directory)}
