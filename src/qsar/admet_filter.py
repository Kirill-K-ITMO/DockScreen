"""Optional disk-backed library ADMET filtering, with immutable source snapshots."""
import json
import hashlib
import math
import os
from pathlib import Path
import sqlite3

from src.core.calculation_cache import atomic_json, fingerprint, molecule_identity
from src.qsar.csv_stream import CSVInput, CSVOutput, file_sha, snapshot
from src.core.torch_device import requested_device

ENDPOINTS={'Bioavailability_Ma':'min','DILI':'max','ClinTox':'max'}
WARNING='ADMET classifier scores are model estimates, not percent bioavailability or calibrated clinical risk. These editable thresholds are research preferences.'


def validate_filters(filters):
    if not isinstance(filters,dict) or not filters or set(filters)-set(ENDPOINTS):
        raise ValueError('Choose at least one supported ADMET endpoint')
    for name,value in filters.items():
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=1:
            raise ValueError(f'{name} threshold must be a finite score in 0..1')
    return dict(filters)


def rejection_reasons(prediction,filters):
    reasons=[]
    if prediction.get('status')!='success':return [prediction.get('error') or 'ADMET prediction failed']
    for name,threshold in filters.items():
        value=prediction.get('values',{}).get(name)
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=1:
            reasons.append(f'{name}: missing or invalid score')
        elif (value<threshold if ENDPOINTS[name]=='min' else value>threshold):
            reasons.append(f'{name}: score {value:g} outside {">=" if ENDPOINTS[name]=="min" else "<="} {threshold:g}')
    return reasons


def filter_library(root,dataset,filters,*,smiles_column='smiles',name_column='name',id_column=None,
                   delimiter=',',python=None,batch_size=64,timeout=0,progress=None,torch_device=None):
    from src.core.cpu_budget import project_budget
    with project_budget(Path(root)).reserve(1):
        return _filter_library(root,dataset,filters,smiles_column=smiles_column,name_column=name_column,id_column=id_column,
            delimiter=delimiter,python=python,batch_size=batch_size,timeout=timeout,progress=progress,torch_device=torch_device)


def _filter_library(root,dataset,filters,*,smiles_column='smiles',name_column='name',id_column=None,
                    delimiter=',',python=None,batch_size=64,timeout=0,progress=None,torch_device=None):
    from src.qsar import workflow as q
    from src.admet.pipeline import _invoke, _valid_prediction, POLICY
    from src.preparation.validation import validated_molecule
    filters=validate_filters(filters);root=Path(root)
    mode=requested_device(root,torch_device)
    if type(batch_size) is not int or not 1<=batch_size<=4096:raise ValueError('Invalid ADMET batch size')
    if type(timeout) not in (int,float) or not math.isfinite(timeout) or timeout<0:raise ValueError('Invalid ADMET timeout')
    python=Path(python) if python else root/'.venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    if not python.is_file():raise RuntimeError('ADMET environment unavailable. Run INSTALL.cmd --admet; the original library is unchanged.')
    stage,destination=q.new_run(root,'qsar-prefilter');directory=stage/'qsar';db=None
    def update(phase,completed=None,total=None):
        if progress:progress({k:v for k,v in {'phase':phase,'completed':completed,'total':total}.items() if v is not None})
    try:
        update('copying_input');input_sha=snapshot(dataset,directory/'input.csv')
        atomic_json(directory/'filter_settings.json',{'schema':1,'filters':filters,'directions':ENDPOINTS,
                    'missing_prediction':'exclude with reason','inclusive':True,'batch_size':batch_size,'timeout':timeout,
                    'torch_device':{'requested':mode,'device':None},'warning':WARNING})
        db=sqlite3.connect(directory/'rows.sqlite')
        db.execute('PRAGMA cache_size=-8192');db.execute('PRAGMA temp_store=FILE')
        db.execute('CREATE TABLE rows (id INTEGER PRIMARY KEY,source_id TEXT,name TEXT,smiles TEXT,canonical TEXT,error TEXT)')
        db.execute('CREATE TABLE structures (canonical TEXT PRIMARY KEY,structure_id TEXT,cache_key TEXT,prediction TEXT)')
        count=0
        from rdkit import rdBase
        with CSVInput(directory/'input.csv',delimiter,known_sha=input_sha) as source,rdBase.BlockLogs():
            needed=[x for x in (smiles_column,name_column,id_column) if x is not None]
            if len(set(needed))!=len(needed) or not set(needed)<=set(source.headers):raise ValueError('Library column roles missing or overlapping; found: '+', '.join(source.headers))
            for count,raw in enumerate(source.records(),1):
                canonical=error=None
                try:
                    validated_molecule(raw[smiles_column]);canonical,identity=molecule_identity(raw[smiles_column])
                    db.execute('INSERT OR IGNORE INTO structures(canonical,structure_id) VALUES (?,?)',(canonical,identity))
                except (ValueError,TypeError) as problem:error=str(problem)
                db.execute('INSERT INTO rows VALUES (?,?,?,?,?,?)',(count,raw[id_column] if id_column else '',raw[name_column] if name_column else f'row_{count}',raw[smiles_column],canonical,error))
                if count%512==0:db.commit();update('validating',count)
        db.commit();update('checking_admet_environment')
        provenance=_invoke(python,{'action':'probe','torch_device':mode},timeout,directory)
        if not set(filters)<=set(provenance.get('endpoints',{})):raise ValueError('ADMET model does not provide the selected endpoint IDs')
        atomic_json(directory/'admet_provenance.json',provenance)
        cache=root/'.calculation_cache/admet-v1';cache.mkdir(parents=True,exist_ok=True)
        cache_key=cache_key_function(POLICY,provenance)
        hits=missing=0
        with (directory/'admet_candidates.jsonl').open('x',encoding='utf-8') as requests:
            for ordinal,(canonical,identity) in enumerate(db.execute('SELECT canonical,structure_id FROM structures ORDER BY canonical'),1):
                key=cache_key(identity);prediction=None
                cached=cache/(key+'.json')
                if cached.is_file():
                    try:
                        item=q.load(cached)
                        if isinstance(item,dict) and item.get('key')==key and _valid_prediction(item.get('prediction')) and item.get('prediction_sha256')==fingerprint(item['prediction']):prediction=item['prediction']
                    except (OSError,ValueError,TypeError):pass
                if prediction is None:
                    requests.write(json.dumps({'smiles':canonical},ensure_ascii=False)+'\n');missing+=1
                else:hits+=1
                db.execute('UPDATE structures SET cache_key=?,prediction=? WHERE canonical=?',(key,json.dumps(prediction) if prediction else None,canonical))
                if ordinal%512==0:update('checking_admet_cache',ordinal)
        db.commit()
        if missing:
            def notify(event):
                update('admet_'+event['stage'],event.get('completed'),event.get('total'))
            output=directory/'admet_predictions.jsonl'
            response=_invoke(python,{'action':'predict_file','torch_device':mode,'provenance':provenance,'input_file':str(directory/'admet_candidates.jsonl'),
                'output_file':str(output),'batch_size':batch_size,'row_count':missing,'_progress_callback':notify},timeout,directory)
            if any(response.get(k)!=provenance[k] for k in ('metadata','endpoints')):raise ValueError('ADMET provenance changed')
            received=0
            with output.open(encoding='utf-8') as answers:
                for line in answers:
                    item=json.loads(line);canonical=item.pop('smiles');key=db.execute('SELECT cache_key FROM structures WHERE canonical=? AND prediction IS NULL',(canonical,)).fetchone()
                    if key is None:raise ValueError('Unexpected or duplicate ADMET prediction')
                    if item.get('status')=='success' and not _valid_prediction(item):raise ValueError('Malformed ADMET prediction')
                    if item.get('status') not in ('success','prediction_failed'):raise ValueError('Invalid ADMET prediction status')
                    db.execute('UPDATE structures SET prediction=? WHERE canonical=?',(json.dumps(item,allow_nan=False),canonical));received+=1
                    if _valid_prediction(item):atomic_json(cache/(key[0]+'.json'),{'key':key[0],'prediction':item,'prediction_sha256':fingerprint(item)})
                    if received%512==0:db.commit()
            if received!=missing:raise ValueError('ADMET prediction count mismatch')
        db.commit();update('saving_admet_filter',0,count)
        endpoints=sorted(set(provenance['endpoints'])|set(ENDPOINTS))
        columns=['row_id','source_id','name','smiles','canonical_smiles',*endpoints,'status','selected','reasons']
        text=['source_id','name','smiles','canonical_smiles','status','reasons']
        notes={'filters':filters,'directions':ENDPOINTS,'warning':WARNING,'input_sha256':input_sha}
        accepted=failed=0
        with CSVOutput(directory/'admet_filter_audit.csv',columns,text,notes) as audit,CSVOutput(directory/'filtered_library.csv',columns,text,notes) as chosen:
            for row_id,source_id,name,smiles,canonical,error,encoded in db.execute('SELECT r.*,s.prediction FROM rows r LEFT JOIN structures s ON r.canonical=s.canonical ORDER BY r.id'):
                prediction=json.loads(encoded) if encoded else {};reasons=[error] if error else rejection_reasons(prediction,filters)
                valid=not error and prediction.get('status')=='success' and not any('missing or invalid' in r for r in reasons)
                if not valid:failed+=1
                keep=not reasons;accepted+=keep
                row={'row_id':row_id,'source_id':source_id,'name':name,'smiles':smiles,'canonical_smiles':canonical,
                     **{key:prediction.get('values',{}).get(key) for key in endpoints},'status':'passed' if keep else 'filtered' if valid else 'failed','selected':keep,'reasons':'; '.join(reasons)}
                audit.row(row)
                if keep:chosen.row(row)
                if row_id%512==0:update('saving_admet_filter',row_id,count)
        summary={'kind':'qsar_prefilter','status':'complete','source_rows':count,'selected_rows':accepted,'failed_rows':failed,
                 'filtered_rows':count-accepted-failed,'unique_structures':hits+missing,'cache_hits':hits,'input_sha256':input_sha,
                 'filters':filters,'warning':WARNING,'preparation_environment':q.preparation_environment(),
                 'torch_device':provenance['metadata'].get('torch_device',{'requested':mode,'device':None})}
        summary.update(method='dockscreen-admet-library-filter-v1',implementation_sha256=file_sha(__file__))
        atomic_json(stage/'summary.json',summary);atomic_json(directory/'status.json',{'status':'complete'})
        db.close();db=None;stage.rename(destination);update('complete',count,count)
        return {'directory':str(destination),'library':str(destination/'qsar/filtered_library.csv'),**summary}
    except BaseException as error:
        atomic_json(directory/'status.json',{'status':'cancelled' if isinstance(error,KeyboardInterrupt) else 'failed',
                    'error':str(error),'torch_device':{'requested':mode,'device':None}})
        raise
    finally:
        if db is not None:db.close()


def cache_key_function(policy,provenance):
    """Exactly the established ADMET cache key, hashing the constant prefix once."""
    from src.core.calculation_cache import json_text
    prefix=hashlib.sha256(('{"policy":'+json_text(policy)+',"provenance":'+json_text(provenance)+',"structure_id":').encode('utf-8'))
    def key(identity):
        state=prefix.copy();state.update((json_text(identity)+'}').encode('utf-8'));return state.hexdigest()
    return key
