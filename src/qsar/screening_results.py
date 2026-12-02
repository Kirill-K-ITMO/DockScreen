"""Saved screening distributions and explicit docking handoffs; no inference here."""
import math
from pathlib import Path

from src.core.calculation_cache import atomic_json
from src.qsar.csv_stream import CSVInput, CSVOutput, file_sha


def distribution(db,classification):
    count,low,high=db.execute("SELECT COUNT(*),MIN(score),MAX(score) FROM rows WHERE status='success'").fetchone()
    if classification:
        bins=[{'lower':i/10,'upper':(i+1)/10,'upper_inclusive':i==9,'count':0} for i in range(10)]
    elif not count:bins=[]
    elif low==high:bins=[{'lower':low,'upper':high,'upper_inclusive':True,'count':count}]
    else:
        width=(high-low)/10
        bins=[{'lower':low+i*width,'upper':high if i==9 else low+(i+1)*width,'upper_inclusive':i==9,'count':0} for i in range(10)]
    if bins:
        # Compare with the published edges directly: arithmetic bucket indices can
        # round an adjacent IEEE float across an otherwise exact boundary.
        terms=[];parameters=[]
        for item in bins:
            upper_operator='<=' if item['upper_inclusive'] else '<'
            terms.append(f'COALESCE(SUM(CASE WHEN score>=? AND score{upper_operator}? THEN 1 ELSE 0 END),0)')
            parameters.extend((item['lower'],item['upper']))
        counts=db.execute("SELECT "+','.join(terms)+" FROM rows WHERE status='success'",parameters).fetchone()
        for item,n in zip(bins,counts):item['count']=n
    for item in bins:item['fraction']=item['count']/count if count else 0
    return {'population':'all successful predictions before selection filters','successful_rows':count,'bins':bins,
            'method':'dockscreen-score-distribution-v2','implementation_sha256':file_sha(__file__),
            'boundaries':'lower inclusive; upper exclusive except last bin; regression uses fixed observed range'}


def saved_screen(root,run):
    from src.qsar import workflow as q
    run=Path(run)
    if not run.is_absolute():run=Path(root)/run
    run=run.resolve()
    if not run.is_relative_to(Path(root).resolve()/'output/runs') or run.name.startswith('.'):
        raise ValueError('Choose a completed screening run inside output/runs')
    summary=q.load(run/'summary.json')
    if summary.get('kind')!='qsar_screen' or summary.get('status')!='complete':raise ValueError('Not a completed QSAR library screening')
    return run,summary


def load_distribution(root,run):
    """Old screen results can also be inspected without rerunning prediction."""
    import sqlite3
    run,summary=saved_screen(root,run)
    if 'score_distribution' in summary:return summary['score_distribution']
    classification=summary.get('task')=='classification';column='classification_score' if classification else 'predicted_activity'
    # SQL aggregation on a disk database, never a Python list of the whole library.
    import tempfile
    from contextlib import closing
    with tempfile.TemporaryDirectory(prefix='distribution-',dir=run/'qsar') as folder,closing(sqlite3.connect(str(Path(folder)/'scores.sqlite'))) as db:
        db.execute('CREATE TABLE rows(status TEXT,score REAL)')
        with CSVInput(run/'qsar/predictions.csv') as source:
            for row in source.records():
                if row['status']=='success':db.execute('INSERT INTO rows VALUES (?,?)',('success',float(row[column])))
        return distribution(db,classification)


def show_distribution(root,run,console):
    from rich.table import Table
    _,summary=saved_screen(root,run);data=load_distribution(root,run)
    table=Table(title='QSAR score distribution' if summary.get('task')=='classification' else f'Predicted activity distribution ({summary["units"]})')
    for name in ('Interval','Molecules','Share'):table.add_column(name)
    for item in reversed(data['bins']):
        table.add_row(f'[{item["lower"]:.6g}, {item["upper"]:.6g}{"]" if item["upper_inclusive"] else ")"}',str(item['count']),f'{item["fraction"]:.1%}')
    console.print(table)
    console.print(f'All successful predictions before selection: {data["successful_rows"]}; failed/invalid: {summary["failed_rows"]}.',markup=False)
    if summary.get('task')=='classification':console.print('Scores are model estimates, not independently calibrated experimental probabilities.')
    return data


def _threshold(value,direction,classification):
    if type(value) not in (int,float) or not math.isfinite(value) or direction not in ('min','max'):raise ValueError('Use a finite threshold and explicit min/max activity direction')
    if classification and (not 0<=value<=1 or direction!='max'):raise ValueError('Classification docking threshold must be in 0..1, direction max')


def docking_candidates(root,run,threshold,direction='max',*,destination=None,expected_sha=None):
    """Preview/count or export, always respecting previous explicit selection."""
    run,summary=saved_screen(root,run);classification=summary.get('task')=='classification'
    _threshold(threshold,direction,classification)
    source=run/'qsar/predictions.csv';sha=file_sha(source)
    if expected_sha and expected_sha!=sha:raise ValueError('Saved predictions changed after preview; repeat the selection')
    column='classification_score' if classification else 'predicted_activity';count=0
    from contextlib import nullcontext
    columns=['row_id','source_id','original_source_id','name','smiles',column]
    notes={'kind':'qsar_docking_selection','source_run':str(run),'source_sha256':sha,'threshold':threshold,'direction':direction,
           'previous_selection':'retained; invalid, failed and previously unselected rows excluded','endpoint':summary['endpoint'],'units':summary['units'],
           'model_manifest_sha256':summary['model_manifest_sha256']}
    with CSVInput(source,known_sha=sha) as incoming,(CSVOutput(destination,columns,['source_id','original_source_id','name','smiles'],notes) if destination else nullcontext()) as outgoing:
        for row in incoming.records():
            if row['status']!='success' or row['selected'].lower() not in ('true','1'):continue
            score=float(row[column])
            if not math.isfinite(score):raise ValueError('Nonfinite saved prediction')
            if (score>=threshold if direction=='max' else score<=threshold):
                count+=1
                # CSVInput yields text; restore the known numeric field before
                # the safe CSV writer checks formula-like text cells.
                if outgoing:outgoing.row({**row,column:score})
    if file_sha(source)!=sha:raise ValueError('Saved predictions changed during selection')
    return {'selected_rows':count,**notes}


def prepare_docking(root,run,threshold,direction='max',*,expected_sha=None):
    from src.qsar import workflow as q
    stage,destination=q.new_run(root,'qsar-docking-selection');directory=stage/'qsar'
    try:
        result=docking_candidates(root,run,threshold,direction,destination=directory/'docking_library.csv',expected_sha=expected_sha)
        if not result['selected_rows']:raise ValueError('No molecules meet the docking selection')
        atomic_json(directory/'selection.json',result)
        atomic_json(stage/'summary.json',{'kind':'qsar_docking_selection','status':'complete',**result})
        atomic_json(directory/'status.json',{'status':'complete'})
        stage.rename(destination)
        return {'directory':str(destination),'library':str(destination/'qsar/docking_library.csv'),**result}
    except BaseException as error:
        atomic_json(directory/'status.json',{'status':'cancelled' if isinstance(error,KeyboardInterrupt) else 'failed','error':str(error)})
        raise
