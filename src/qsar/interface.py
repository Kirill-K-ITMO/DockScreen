"""Terminal-only QSAR workflows; training, choice and screening are explicit actions."""
from pathlib import Path

from src.qsar import workflow
from src.qsar.catalogue import FEATURE_SETS,planned_trials


def monitored(action,*args,console=None,**kwargs):
    from src.ui.qsar_progress import QsarProgress
    with QsarProgress(console) as panel:
        kwargs['progress']=panel.update
        return action(*args,**kwargs)


def path(root, value):
    value = Path(value)
    return value if value.is_absolute() else Path(root)/value


def show_comparison(result, console):
    from rich.table import Table
    table = Table(title='QSAR model comparison — nested outer validation')
    classification = result.get('task')=='classification'
    columns = ('Model ID','Features','OOF BA','Fold BA ± SD','Precision','Recall','F1','ROC-AUC','Seconds','Status') if classification else ('Model ID','Features','OOF RMSE','Fold RMSE ± SD','MAE ± SD','R² ± SD','Seconds','Status')
    for name in columns:
        table.add_column(name)
    def pair(row, key):
        mean, std = row.get(key+'_mean'), row.get(key+'_std')
        return 'undefined' if mean is None else f'{mean:.4g} ± {std:.3g}' if std is not None else f'{mean:.4g}'
    for row in result['models']:
        success = row['status']=='success'
        if classification:
            pooled = row.get('pooled_outer_cv',{})
            fmt = lambda key: f'{pooled[key]:.4g}' if success else '—'
            scores = [fmt('balanced_accuracy'),pair(row,'balanced_accuracy'),fmt('precision'),fmt('recall'),fmt('f1'),fmt('roc_auc')]
        else:
            scores = [f'{row["pooled_outer_cv"]["rmse"]:.4g}' if success else '—',pair(row,'rmse'),pair(row,'mae'),pair(row,'r2')]
        table.add_row(row['model_id'],row.get('features','—'),*scores,f'{row["seconds"]:.1f}',row['status'])
        if not success: console.print(f'{row["model_id"]}: {row.get("error", "Failed")}', markup=False)
    console.print(table)
    console.print('Successful model IDs: '+', '.join(row['model_id'] for row in result['models'] if row['status']=='success'),markup=False)
    reused=[row['model_id'] for row in result['models'] if row.get('reused')]
    if reused:console.print('Reused completed models (original fit times retained): '+', '.join(reused),markup=False)
    console.print(f'Recommended: {result["recommended_model"]}. {result["recommendation_rule"]}', markup=False)
    console.print('SD is variation across folds, not an individual prediction uncertainty. Held-out test not used for recommendation.')
    if classification: console.print('BA = balanced accuracy. Classifier scores are not independently calibrated probabilities.')


def show_class_balance(result, console):
    if result.get('task') != 'classification': return
    raw = result['source_class_counts']
    console.print(f'Original recognised labels: active={raw["active"]}, inactive={raw["inactive"]}. Preparation may exclude/collapse rows.')
    for name in ('prepared','train','test'):
        counts = result.get('class_distributions',{}).get(name)
        if counts:
            console.print(f'{name}: active={counts["active"]}, inactive={counts["inactive"]}; active share={counts["active_fraction"]:.2%}')
    console.print('Whole structure groups stay together. Ratios can differ due to rounding/group sizes; no oversampling or undersampling.')


def choose_models(settings, console):
    from src.qsar.data import MODEL_POOLS
    pool = MODEL_POOLS[settings['task']]
    for number,name in enumerate(pool,1): console.print(f'{number}  {name}')
    response = console.input('Models to compare: comma-separated numbers/IDs, all, or Enter for defaults: ').strip()
    if response.lower()=='all': chosen = list(pool)
    elif response:
        chosen = []
        for token in response.split(','):
            token = token.strip()
            if token.isdigit() and 1 <= int(token) <= len(pool): token = pool[int(token)-1]
            if token not in pool or token in chosen: raise ValueError('Choose distinct model numbers/IDs from the task list')
            chosen.append(token)
    else: chosen = settings['search']['models']
    settings['search']['models'] = chosen
    console.print('Will compare: '+', '.join(chosen))


def progress(event):
    # Explicit plain callback for API scripts; public CLI/menu use monitored().
    phase = event['phase']
    detail = f' {event["completed"]}/{event["total"]}' if 'completed' in event and 'total' in event else ''
    model = f' {event["model"]}' if 'model' in event else ''
    print(f'QSAR: {phase}{model}{detail}', flush=True)


def requested(args):
    return any(getattr(args, 'qsar_'+key, None) for key in ('template','prepare','train','select','screen','menu'))


def dispatch(args, root):
    from src.ui.console import console
    if args.overwrite_zip and not args.export_zip: raise ValueError('Use --export-zip with --overwrite-zip')
    if not args.qsar_screen and any(x is not None for x in (args.qsar_threshold,args.qsar_threshold_direction,args.qsar_top,args.qsar_rank_direction,args.qsar_model)):
        raise ValueError('Screening model/threshold/top-N options require --qsar-screen')
    if args.qsar_trust_model and not args.qsar_screen: raise ValueError('Use --qsar-trust-model with --qsar-screen')
    if args.qsar_model_id and not args.qsar_select: raise ValueError('--qsar-model-id is for --qsar-select')
    if args.qsar_settings and not args.qsar_prepare: raise ValueError('--qsar-settings is for --qsar-prepare')
    if args.qsar_task and not args.qsar_template: raise ValueError('--qsar-task is for --qsar-template; preparation uses the JSON task')
    if args.qsar_resume and not args.qsar_train:raise ValueError('--qsar-resume is for --qsar-train')
    if args.qsar_menu:
        if args.export_zip: raise ValueError('Use a QSAR run action with --export-zip')
        def docking_callback(library,provenance):
            from src.ui.application import DockScreenApp
            from src.ui.docking_menu import docking_menu
            app=DockScreenApp(root)
            try:docking_menu(app,console,library_path=library,source_metadata=provenance)
            finally:app.close()
        menu(root, console,docking_callback=docking_callback,
             qsar_python=path(root,args.qsar_python) if args.qsar_python else None,
             admet_python=path(root,args.admet_python) if args.admet_python else None,
             qsar_timeout=args.qsar_timeout)
        return 0
    common = {'python': args.qsar_python, 'timeout': args.qsar_timeout}
    run = None
    if args.qsar_template:
        if args.export_zip: raise ValueError('Template creation does not export results')
        result = workflow.create_template(path(root,args.qsar_template),args.qsar_task or 'regression')
        print(f'QSAR settings template: {result}. Set task-appropriate endpoint/units/labels and explicitly confirm a single endpoint before preparation.')
    elif args.qsar_prepare:
        if not args.qsar_settings: raise ValueError('Use --qsar-settings JSON to declare the endpoint and preparation policy')
        result = workflow.prepare_training(root,path(root,args.qsar_prepare),path(root,args.qsar_settings))
        run = Path(result['directory'])
        print(f'QSAR preparation: {run}\nRows: {result["source_rows"]}; samples: {result["prepared_samples"]}; excluded: {result["excluded_rows"]}; collapsed: {result["collapsed_rows"]}')
        if not result['ready_to_train']: print(f'Not ready to train: {result["preparation_error"]}')
        show_class_balance(result,console)
    elif args.qsar_train:
        run = path(root,args.qsar_train)
        result = monitored(workflow.train_models,root,run,resume=args.qsar_resume,**common)
        show_comparison(result,console)
        print(f'Models: {run / "qsar"}. Choose explicitly with --qsar-select RUN [--qsar-model-id ID].')
    elif args.qsar_select:
        run = path(root,args.qsar_select)
        result = monitored(workflow.select_model,root,run,args.qsar_model_id,**common)
        print(f'Selected model: {result["model_id"]}\nBundle: {result["model_bundle"]}\nHeld-out test: {result["held_out_test"]}')
    elif args.qsar_screen:
        if not args.qsar_model: raise ValueError('Use --qsar-model MODEL_BUNDLE_DIRECTORY')
        result = monitored(workflow.screen,root,path(root,args.qsar_screen),path(root,args.qsar_model),
            trusted_model=args.qsar_trust_model, smiles_column=args.qsar_smiles_column,
            name_column=None if args.qsar_name_column=='-' else args.qsar_name_column,
            id_column=args.qsar_id_column, delimiter='\t' if args.qsar_delimiter=='tab' else args.qsar_delimiter,
            threshold=args.qsar_threshold, threshold_direction=args.qsar_threshold_direction,
            top_n=args.qsar_top, rank_direction=args.qsar_rank_direction,batch_size=args.qsar_batch_size,**common)
        run = Path(result['directory'])
        print(f'QSAR screening: {run}\nRows: {result["source_rows"]}; successful: {result["successful_rows"]}; selected: {result["selected_rows"]}; failed: {result["failed_rows"]}\nPredicted endpoint: {result["endpoint"]}; units: {result["units"]}. No docking/ADMET started.')
        from src.qsar.screening_results import show_distribution
        show_distribution(root,run,console)
    if args.export_zip and run:
        from src.core.project import ProjectUtils
        output = ProjectUtils(root).export_results_to_zip(output_file=path(root,args.export_zip),run_dir=run,
                    include_docking_pdbqt=False,overwrite=args.overwrite_zip)
        print(f'Result ZIP: {output}')
    return 0


def menu(root, console, *, docking_callback=None, qsar_python=None, admet_python=None, qsar_timeout=0):
    if qsar_python is not None:console.print(f'QSAR interpreter: {path(root,qsar_python)}',markup=False)
    if admet_python is not None:console.print(f'ADMET interpreter: {path(root,admet_python)}',markup=False)
    console.print('QSARtuna — regression or active/inactive classification')
    console.print('1  Create training-settings template\n2  Prepare training CSV\n3  Train and compare a prepared run\n4  Choose a trained model\n5  Screen with a saved model\n6  Train → choose → screen wizard\n7  Review saved screening / prepare docking\n0  Back')
    choice = console.input('Action: ').strip()
    if choice=='0' or not choice: return
    if choice=='7':
        from src.qsar.screening_menu import review
        run=path(root,console.input('Completed QSAR screening run directory: ').strip())
        return review(root,run,console,docking_callback=docking_callback)
    if choice=='1':
        target = console.input('New settings JSON [settings/QSAR_TRAINING.json]: ').strip() or 'settings/QSAR_TRAINING.json'
        console.print(str(workflow.create_template(path(root,target))), markup=False)
        console.print('Edit endpoint, units and preparation options. No training was started.')
        return
    common = {}
    if qsar_python is not None:common['python']=path(root,qsar_python)
    if qsar_timeout:common['timeout']=qsar_timeout
    run = None
    model = None
    if choice in ('2','6'):
        dataset = path(root,console.input('Training CSV: ').strip())
        if choice=='6':
            from src.qsar.data import DEFAULT
            import copy
            settings = copy.deepcopy(DEFAULT)
            task = console.input('Task [regression / classification; Enter = regression]: ').strip() or 'regression'
            if task not in ('regression','classification'): raise ValueError('Choose regression or classification')
            settings['task'] = task
            if task=='classification': settings['search']['models'] = ['RandomForestClassifier','LogisticRegression']
            d = settings['data']
            d['smiles_column'] = console.input('SMILES column [smiles]: ').strip() or 'smiles'
            d['activity_column'] = console.input('Experimental activity column [activity]: ').strip() or 'activity'
            name = console.input('Name column [name; - means no name column]: ').strip() or 'name'
            d['name_column'] = None if name=='-' else name
            d['id_column'] = console.input('Source ID column [Enter = source row number]: ').strip() or None
            if task=='classification':
                d['endpoint'] = console.input('Endpoint/assay definition (e.g. JAK1 inhibition): ').strip()
                d['units'] = 'class_label'
                settings['classification']['active_label'] = console.input('Active label exactly as written in activity [1]: ').strip() or '1'
                settings['classification']['inactive_label'] = console.input('Inactive label exactly as written in activity [0]: ').strip() or '0'
                cutoff = console.input('Classifier decision threshold [0.5]: ').strip()
                settings['classification']['decision_threshold'] = float(cutoff) if cutoff else 0.5
            else:
                d['endpoint'] = console.input('Endpoint (IC50 / EC50 / Ki / Kd / AC50): ').strip()
                d['units'] = console.input('Units (M/mM/uM/nM/pM or matching pEndpoint): ').strip()
                d['transform'] = 'pActivity' if console.input('Explicitly convert concentrations to pActivity? [y/N]: ').strip().lower() in ('y','yes') else 'none'
            d['endpoint_column'] = console.input('Endpoint column [Enter = declared single endpoint]: ').strip() or None
            if d['endpoint_column'] is None:
                d['confirm_single_endpoint'] = console.input('Confirm all rows represent the declared endpoint/assay conditions [y/N]: ').strip().lower() in ('y','yes')
            d['units_column'] = console.input('Units column [Enter = declared units for all rows]: ').strip() or None
            d['relation_column'] = console.input('Exact relation column (= / > / <) [Enter = embedded values only]: ').strip() or None
            if task=='regression': d['duplicate_policy'] = console.input('Duplicate policy [reject_conflicts / mean / median]: ').strip() or 'reject_conflicts'
            else: console.print('Conflicting labels for an identical structure will be excluded; identical repeats collapse.')
            delim = console.input('CSV delimiter [comma / semicolon / tab]: ').strip() or 'comma'
            d['delimiter'] = {'comma':',','semicolon':';','tab':'\t'}.get(delim,delim)
            choose_models(settings,console)
            for number,name in enumerate(FEATURE_SETS,1): console.print(f'{number}  {name}')
            feature_input=console.input('Feature sets to search [Enter/all = all; comma-separated numbers/IDs]: ').strip()
            if feature_input and feature_input.lower()!='all':
                settings['search']['feature_sets']=[FEATURE_SETS[int(x.strip())-1] if x.strip().isdigit() and 1<=int(x.strip())<=len(FEATURE_SETS) else x.strip() for x in feature_input.split(',')]
            trials=console.input('Trials per model/search [5; at least one per selected feature set]: ').strip()
            if trials: settings['search']['trials']=int(trials)
            if any(m.startswith('ChemProp') for m in settings['search']['models']):
                epochs=console.input('Chemprop epochs per fit [30]: ').strip()
                if epochs: settings['search']['chemprop_epochs']=int(epochs)
                console.print('Chemprop uses learned graph features and grouped internal early stopping; fingerprint choices apply to other models.')
            console.print(f'Planned tuning trials: {planned_trials(settings)}; RF maximum: {settings["search"]["random_forest_max_trees"]} trees.')
            from src.core.calculation_cache import atomic_json
            import uuid
            settings_file = Path(root)/'settings'/f'QSAR_TRAINING_{uuid.uuid4().hex[:8]}.json'
            atomic_json(settings_file,settings)
        else: settings_file = path(root,console.input('Training-settings JSON: ').strip())
        prepared = workflow.prepare_training(root,dataset,settings_file)
        run = Path(prepared['directory'])
        console.print(f'Prepared: {run}\n{prepared["source_rows"]} rows → {prepared["prepared_samples"]} samples; excluded {prepared["excluded_rows"]}; collapsed {prepared["collapsed_rows"]}. Units: {prepared["output_units"]}.',markup=False)
        console.print(f'Review reasons: {run / "qsar/preparation.csv"}',markup=False)
        show_class_balance(prepared,console)
        if not prepared['ready_to_train']:
            console.print(prepared['preparation_error'],markup=False)
            return
        if choice=='2' or console.input('Start nested training/CV with saved settings? [y/N]: ').strip().lower() not in ('y','yes'): return
    if choice in ('3','4','6'):
        if run is None: run = path(root,console.input('Prepared/trained run directory: ').strip())
        if choice in ('3','6'):
            resume=False
            state=workflow.load(run/'qsar/state.json')
            if state['status'] in ('failed','cancelled'):
                resume=console.input('Reuse verified completed models from interrupted attempt? [Y/n]: ').strip().lower() not in ('n','no')
            console.print('QSAR has no automatic time limit. Ctrl+C interrupts the calculation; completed families remain saved.')
            result = monitored(workflow.train_models,root,run,console=console,resume=resume,**common)
            show_comparison(result,console)
            if choice=='3': return
        else: show_comparison(workflow.load(run/'qsar/comparison.json'),console)
        model_id = console.input('Model ID [Enter = recommended; 0 = cancel]: ').strip()
        if model_id=='0': return
        console.print('Choosing commits the model before held-out test evaluation; changing the choice afterwards is blocked.')
        if console.input('Confirm selection and evaluate held-out test? [y/N]: ').strip().lower() not in ('y','yes'): return
        selected = monitored(workflow.select_model,root,run,model_id or None,console=console,**common)
        model = Path(selected['model_bundle'])
        console.print(f'Saved model bundle: {model}\nHeld-out test: {selected["held_out_test"]}',markup=False)
        if choice=='4': return
    if choice not in ('5','6'): raise ValueError('Unknown QSAR action')
    if model is None: model = path(root,console.input('Saved model bundle directory: ').strip())
    model, metadata, _ = workflow.check_bundle(model)
    classification = metadata.get('task','regression')=='classification'
    console.print(f'Task: {metadata.get("task","regression")}; endpoint: {metadata["endpoint"]}; prediction/threshold units: {metadata["output_units"]}. Scores are not independently validated probabilities.',markup=False)
    dataset = console.input('Screening library CSV [Enter = finish without screening]: ').strip()
    if not dataset: return
    if console.input('Only load trusted models: serialized models can execute code. Trust this bundle? [y/N]: ').strip().lower() not in ('y','yes'): return
    smiles = console.input('Library SMILES column [smiles]: ').strip() or 'smiles'
    names = console.input('Library name column [name; - = none]: ').strip() or 'name'
    ids = console.input('Library ID column [Enter = source row number]: ').strip() or None
    delim = console.input('Library delimiter [comma / semicolon / tab]: ').strip() or 'comma'
    from src.qsar.screening_menu import optional_admet,record_prefilter,review
    columns={'smiles_column':smiles,'name_column':None if names=='-' else names,'id_column':ids,
             'delimiter':{'comma':',','semicolon':';','tab':'\t'}.get(delim,delim)}
    dataset,columns,prefilter=optional_admet(root,path(root,dataset),columns,console,
        **({'python':path(root,admet_python)} if admet_python is not None else {}))
    if dataset is None:return
    if classification: console.print('Labels use the saved decision threshold; without an explicit filter all valid rows remain selected. Classification filter/top-N direction: max.')
    threshold = console.input('Optional selection threshold in model output units [Enter = no filter]: ').strip()
    direction = ('max' if classification else console.input('Active direction (min = <= threshold; max = >= threshold): ').strip()) if threshold else None
    top = console.input('Optional top-N [Enter = all]: ').strip()
    rank = ('max' if classification else console.input('Top-N rank direction (min/max): ').strip()) if top else None
    result = monitored(workflow.screen,root,dataset,model,console=console,trusted_model=True,**columns,
        threshold=float(threshold) if threshold else None,threshold_direction=direction,
        top_n=int(top) if top else None,rank_direction=rank,**common)
    record_prefilter(result,prefilter)
    console.print(f'Results: {result["directory"]}; selected {result["selected_rows"]} / {result["source_rows"]}.',markup=False)
    return review(root,result['directory'],console,docking_callback=docking_callback)
