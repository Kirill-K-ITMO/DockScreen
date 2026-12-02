"""Optional ADMET preparation and explicit saved-QSAR-to-docking navigation."""
import json
import math
from pathlib import Path
import shutil

from src.core.calculation_cache import atomic_json
from src.qsar.csv_stream import file_sha
from src.ui.prompts import confirm


def settings(root):
    from src.qsar.admet_filter import ENDPOINTS,validate_filters
    path=Path(root)/'settings/screening_workflow.json'
    if not path.is_file():path=Path(__file__).resolve().parents[2]/'settings/screening_workflow.json'
    data=json.loads(path.read_text(encoding='utf-8'))
    if data.get('schema')!=1 or set(data['admet_filters'])!=set(ENDPOINTS):raise ValueError('Invalid screening_workflow.json schema/endpoints')
    if any(data['admet_filters'][k]['direction']!=v for k,v in ENDPOINTS.items()):raise ValueError('Unsupported ADMET filter direction')
    validate_filters({k:v['threshold'] for k,v in data['admet_filters'].items()})
    if type(data['admet_batch_size']) is not int or not 1<=data['admet_batch_size']<=4096:raise ValueError('Invalid ADMET batch size')
    v=data['docking_min_classification_score']
    if type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1:raise ValueError('Invalid docking classifier threshold')
    return data


def number(console,message,default=None,*,score=True):
    while True:
        value=console.input(message+(f' [{default:g}]' if default is not None else '')+': ').strip()
        if value=='0' and not score:return 0.0
        try:
            result=default if not value else float(value)
            if type(result) not in (int,float) or not math.isfinite(result) or (score and not 0<=result<=1):raise ValueError()
            return result
        except ValueError:console.print('Enter a finite score in 0..1.' if score else 'Enter a finite value in the model output units.')


def optional_admet(root,dataset,columns,console,*,python=None):
    """Return an independent filtered library or the unchanged original input."""
    from src.qsar.admet_filter import filter_library,WARNING
    from src.qsar.interface import monitored
    if not confirm(console,'Apply ADMET filters before QSAR screening?'):return Path(dataset),columns,None
    defaults=settings(root);filters={}
    prompts=[('Bioavailability_Ma','Apply a minimum Bioavailability_Ma score?','Minimum Bioavailability_Ma score'),
             ('DILI','Apply a maximum DILI score?','Maximum DILI score'),
             ('ClinTox','Apply a maximum ClinTox score?','Maximum ClinTox score')]
    for key,question,label in prompts:
        if confirm(console,question):filters[key]=number(console,label,defaults['admet_filters'][key]['threshold'])
    if not filters:
        console.print('No ADMET limits selected; continuing with the original library.');return Path(dataset),columns,None
    console.print(WARNING)
    for key,value in filters.items():console.print(f'{key} {">=" if key=="Bioavailability_Ma" else "<="} {value:g}')
    if not confirm(console,'Run local ADMET prediction with these filters?'):return Path(dataset),columns,None
    result=monitored(filter_library,root,dataset,filters,console=console,batch_size=defaults['admet_batch_size'],
        **({'python':python} if python is not None else {}),**columns)
    console.print(f'ADMET: passed {result["selected_rows"]}; filtered {result["filtered_rows"]}; failed/invalid {result["failed_rows"]}. Results: {result["directory"]}',markup=False)
    if not result['selected_rows']:
        console.print('No molecules remain. Review the ADMET audit and adjust the limits before another screening.');return None,columns,result
    return Path(result['library']),{'smiles_column':'smiles','name_column':'name','id_column':'row_id','delimiter':','},result


def record_prefilter(screen,filtered):
    if filtered is None:return
    source=Path(filtered['directory']);destination=Path(screen['directory'])/'qsar/admet_filter'
    destination.mkdir()
    names={'summary.json':source/'summary.json',**{name:source/'qsar'/name for name in ('filter_settings.json','admet_provenance.json','admet_filter_audit.csv','admet_filter_audit.csv.notes.json')}}
    hashes={}
    for name,path in names.items():
        before=file_sha(path);shutil.copyfile(path,destination/name)
        if file_sha(destination/name)!=before or file_sha(path)!=before:raise ValueError('ADMET filter artifact changed while copying')
        hashes[name]=before
    atomic_json(destination/'provenance.json',{'source_run':str(source),'artifact_sha256':hashes,'original_library_sha256':filtered['input_sha256']})


def review(root,run,console,*,docking_callback=None):
    from src.qsar.screening_results import saved_screen,show_distribution,docking_candidates,prepare_docking
    run,summary=saved_screen(root,run)
    show_distribution(root,run,console)
    while True:
        console.print('1  Prepare docking from these results\n0  Return to main menu')
        choice=console.input('Action: ').strip()
        if choice in ('','0'):return
        if choice=='1':break
        console.print('Choose 1 or 0.')
    classification=summary.get('task')=='classification'
    default=settings(root)['docking_min_classification_score'] if classification else None
    console.print('Docking selection respects previous threshold/top-N selections. No model is retrained.')
    while True:
        if not confirm(console,'Choose a docking threshold?',default=True):return
        threshold=number(console,'Minimum QSAR score for docking' if classification else f'Docking threshold ({summary["units"]})',default,score=classification)
        direction='max'
        if not classification:
            while True:
                direction=console.input('Active direction (min = <=; max = >=): ').strip().lower()
                if direction in ('min','max'):break
                console.print('Enter min or max.')
        preview=docking_candidates(root,run,threshold,direction)
        console.print(f'{preview["selected_rows"]} molecules meet the docking selection.',markup=False)
        if not preview['selected_rows']:continue
        if not confirm(console,f'Use these {preview["selected_rows"]} molecules and proceed to docking setup?'):continue
        selected=prepare_docking(root,run,threshold,direction,expected_sha=preview['source_sha256'])
        console.print(f'Docking library saved: {selected["library"]}',markup=False)
        if docking_callback:docking_callback(Path(selected['library']),selected)
        else:console.print('Docking was not started. The CSV is ready for the docking workflow.')
        return selected
