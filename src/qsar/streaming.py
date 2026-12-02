"""Disk-backed library screening: bounded RAM, one worker/model load, complete row audit."""
from functools import lru_cache
import json
import math
from pathlib import Path
import sqlite3

from src.core.calculation_cache import atomic_json
from src.qsar.csv_stream import CSVInput,CSVOutput,snapshot
from src.core.torch_device import requested_device


def screen(root,dataset,model,*,trusted_model=False,smiles_column='smiles',name_column='name',id_column=None,
           delimiter=',',threshold=None,threshold_direction=None,top_n=None,rank_direction=None,
           python=None,timeout=0,progress=None,batch_size=512):
    from src.qsar import workflow as q
    from src.qsar.data import structure
    if trusted_model is not True:raise ValueError('Serialized models can execute code. Use --qsar-trust-model only for a model bundle you trust.')
    bundle,metadata,bundle_sha=q.check_bundle(model)
    classification=metadata.get('task','regression')=='classification'
    if threshold is not None and (type(threshold) not in (int,float) or not math.isfinite(threshold) or threshold_direction not in ('min','max')):
        raise ValueError('A finite threshold requires explicit min/max direction, in the model output units')
    if threshold is None and threshold_direction is not None:raise ValueError('Threshold direction requires a threshold')
    if top_n is not None and (type(top_n) is not int or top_n<=0 or rank_direction not in ('min','max')):raise ValueError('Positive top-N requires explicit rank direction min/max')
    if top_n is None and rank_direction is not None:raise ValueError('Rank direction requires top-N')
    if classification and ((threshold is not None and (not 0<=threshold<=1 or threshold_direction!='max')) or (top_n is not None and rank_direction!='max')):
        raise ValueError('Classification uses scores 0..1: threshold/top-N direction must be max')
    if type(batch_size) is not int or not 16<=batch_size<=4096:raise ValueError('Screening batch_size must be in 16..4096')
    mode=requested_device(root)
    execution={'requested':mode,'device':None,'execution':'not_executed'}
    cutoff=(metadata.get('classification') or {}).get('decision_threshold',0.5)
    # Reject missing input before creating a run or asking the worker to load a model.
    if not Path(dataset).is_file():raise ValueError(f'Library CSV does not exist: {dataset}')
    stage,destination=q.new_run(root,'qsar-screen');directory=stage/'qsar';db=None
    def update(phase,completed=None,total=None):
        if progress:progress({k:v for k,v in {'phase':phase,'completed':completed,'total':total}.items() if v is not None})
    try:
        update('copying_input')
        input_sha=snapshot(dataset,directory/'input.csv')
        atomic_json(directory/'model_metadata.json',metadata)
        db=sqlite3.connect(directory/'rows.sqlite')
        db.execute('PRAGMA cache_size=-8192');db.execute('PRAGMA temp_store=FILE')
        db.execute('CREATE TABLE rows (id INTEGER PRIMARY KEY, record TEXT NOT NULL, status TEXT NOT NULL, score REAL, error TEXT, selected INTEGER DEFAULT 0)')
        valid,total=0,0
        cached_structure=lru_cache(maxsize=4096)(structure)
        from rdkit import rdBase
        with CSVInput(directory/'input.csv',delimiter,known_sha=input_sha) as source,(directory/'candidates.jsonl').open('w',encoding='utf-8') as candidates,rdBase.BlockLogs():
            if id_column is None and 'row_id' in source.headers and 'row_id' not in (smiles_column,name_column):id_column='row_id'
            needed=[c for c in (smiles_column,name_column,id_column) if c is not None]
            if len(set(needed))!=len(needed) or not set(needed)<=set(source.headers):raise ValueError('CSV column roles are missing or overlap; found: '+', '.join(source.headers))
            for total,raw in enumerate(source.records(),1):
                row={'row_id':total,'source_id':raw[id_column] if id_column else '',
                     'original_source_id':raw.get('source_id','') if id_column=='row_id' else '',
                     'name':raw[name_column] if name_column else f'row_{total}','smiles':raw[smiles_column],'raw':raw,'reasons':[]}
                status='valid'
                try:
                    row['canonical_smiles'],row['structure_id'],row['group_id']=cached_structure(row['smiles'])
                    candidates.write(json.dumps({'row_id':total,'smiles':row['canonical_smiles']},ensure_ascii=False)+'\n');valid+=1
                except (ValueError,TypeError) as error:status='excluded';row['reasons']=[str(error)]
                db.execute('INSERT INTO rows(id,record,status) VALUES (?,?,?)',(total,json.dumps(row,ensure_ascii=False),status))
                if total%batch_size==0:db.commit();update('preparing',total)
        cached_structure.cache_clear();db.commit();update('preparing',total,total)
        predictions=directory/'worker_predictions.jsonl'
        result={'provenance':None}
        if valid:
            execution={**execution,'execution':'started'}
            result=q.invoke(root,directory,{'action':'predict_file','model_dir':str(bundle),'trusted_model':True,'torch_device':mode,
                'input_file':str(directory/'candidates.jsonl'),'output_file':str(predictions),'row_count':valid,'batch_size':batch_size},
                python=python,timeout=timeout,progress=progress)
            execution={**((result.get('provenance') or {}).get('torch_device') or {}),
                       'requested':mode,'execution':'executed'}
            if q.check_bundle(bundle)[2]!=bundle_sha:raise ValueError('Model bundle changed during screening')
            count=0
            with predictions.open(encoding='utf-8') as stream:
                for line in stream:
                    item=json.loads(line);value=item.get('value');status=item.get('status')
                    if type(item.get('row_id')) is not int:raise ValueError('Invalid prediction row ID')
                    if status=='success':
                        if type(value) not in (int,float) or not math.isfinite(value) or (classification and not 0<=value<=1):raise ValueError('Invalid prediction score')
                    elif status=='prediction_failed':value=None
                    else:raise ValueError('Invalid prediction status')
                    cursor=db.execute("UPDATE rows SET status=?,score=?,error=? WHERE id=? AND status='valid'",(status,value,item.get('error'),item['row_id']))
                    if cursor.rowcount!=1:raise ValueError('Unexpected or duplicate prediction ID')
                    count+=1
                    if count%batch_size==0:db.commit()
            if count!=valid:raise ValueError('Prediction row count mismatch')
        db.commit()
        db.execute("UPDATE rows SET selected=1 WHERE status='success'")
        if threshold is not None:
            comparison='>' if threshold_direction=='min' else '<'
            db.execute(f'UPDATE rows SET selected=0 WHERE score {comparison} ?',(threshold,))
        if top_n is not None:
            direction='ASC' if rank_direction=='min' else 'DESC'
            db.execute(f'UPDATE rows SET selected=0 WHERE selected=1 AND id NOT IN (SELECT id FROM rows WHERE selected=1 ORDER BY score {direction},id LIMIT ?)',(min(top_n,total),))
        db.commit();update('saving',0,total)
        notes={'endpoint':metadata['endpoint'],'units':metadata['output_units'],'model_manifest_sha256':bundle_sha,
               'task':metadata.get('task','regression'),'threshold':threshold,'threshold_direction':threshold_direction,'top_n':top_n,'rank_direction':rank_direction,
               'classification_decision_threshold':cutoff if classification else None,
               'streaming':True,'batch_size':batch_size,'torch_device':execution,
               'warning':'Classifier scores are not independently calibrated experimental probabilities.' if classification else 'Regression predictions are not activity probabilities.'}
        headers=['row_id','source_id','original_source_id','name','smiles','canonical_smiles']+(['classification_score','predicted_class'] if classification else ['predicted_activity'])+['activity_class','status','selected','reasons']
        texts=[h for h in headers if h not in ('row_id','classification_score','predicted_activity','selected')]
        selected_headers=['row_id','source_id','original_source_id','name','smiles']+(['classification_score','predicted_class'] if classification else ['predicted_activity'])
        success=selected=0
        with CSVOutput(directory/'predictions.csv',headers,texts,notes) as table,CSVOutput(directory/'selected_library.csv',selected_headers,
              ['source_id','original_source_id','name','smiles']+(['predicted_class'] if classification else []),notes) as chosen,(directory/'rows.json').open('w',encoding='utf-8') as records:
            records.write('[\n')
            for number,(row_id,encoded,status,value,error,keep) in enumerate(db.execute('SELECT id,record,status,score,error,selected FROM rows ORDER BY id')):
                row=json.loads(encoded);row.update(status=status,selected=bool(keep))
                if status=='success':
                    success+=1;row['predicted_activity']=value
                    if classification:row.update(classification_score=value,predicted_class='active' if value>=cutoff else 'inactive')
                    passes=threshold is None or (value<=threshold if threshold_direction=='min' else value>=threshold)
                    row['activity_class']=row['predicted_class'] if classification else ('active' if passes else 'inactive') if threshold is not None else ''
                    if not passes:row['reasons'].append('Outside explicit activity/score threshold')
                    elif not keep:row['reasons'].append('Outside explicit top-N; exact ties ordered by source row ID')
                elif error:row['reasons'].append(error)
                if number:records.write(',\n')
                json.dump(row,records,ensure_ascii=False,allow_nan=False)
                shown={**row,'reasons':'; '.join(row['reasons'])};table.row(shown)
                if keep:chosen.row(shown);selected+=1
                if (number+1)%batch_size==0:update('saving',number+1,total)
            records.write('\n]\n')
        from src.qsar.screening_results import distribution
        score_distribution=distribution(db,classification)
        atomic_json(directory/'score_distribution.json',score_distribution)
        with CSVOutput(directory/'score_distribution.csv',['lower','upper','upper_inclusive','count','fraction'],[],
                       {'units':metadata['output_units'],**score_distribution}) as histogram:
            for item in score_distribution['bins']:histogram.row(item)
        db.close();db=None
        summary={'kind':'qsar_screen','status':'complete','source_rows':total,'successful_rows':success,'selected_rows':selected,
                 'failed_rows':total-success,'input_sha256':input_sha,'preparation_environment':q.preparation_environment(),
                 'prediction_provenance':result.get('provenance'),'torch_device':execution,'score_distribution':score_distribution,**notes}
        atomic_json(stage/'summary.json',summary);atomic_json(directory/'status.json',{'status':'complete','torch_device':execution})
        stage.rename(destination);update('complete',total,total)
        return {'directory':str(destination),**summary}
    except BaseException as error:
        if execution['execution']=='started':execution={**execution,'execution':'failed'}
        atomic_json(directory/'status.json',{'status':'cancelled' if isinstance(error,KeyboardInterrupt) else 'failed','error':str(error),'torch_device':execution})
        raise
    finally:
        if db is not None:db.close()
