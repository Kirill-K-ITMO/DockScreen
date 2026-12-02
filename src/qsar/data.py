"""Explicit endpoint preparation and structure-grouped, saved validation partitions."""
import copy
import math
from pathlib import Path
import random
import re
import statistics

from src.core.calculation_cache import molecule_identity, fingerprint
from src.preparation.validation import validated_molecule
from src.qsar.catalogue import MODEL_POOLS, MODELS, FEATURE_SETS

MAX_TRAIN_ROWS = 10000
MAX_LIBRARY_ROWS = None
FACTORS = {'M': 1.0, 'mM': 1e-3, 'uM': 1e-6, 'µM': 1e-6, 'nM': 1e-9, 'pM': 1e-12}
ENDPOINTS = ('IC50', 'EC50', 'Ki', 'Kd', 'AC50')
DEFAULT = {
    'schema': 1,
    'task': 'regression',
    'classification': {'active_label': '1', 'inactive_label': '0', 'decision_threshold': 0.5},
    'data': {'smiles_column': 'smiles', 'activity_column': 'activity', 'name_column': 'name',
             'id_column': None, 'endpoint': None, 'units': None, 'transform': 'none',
             'endpoint_column': None, 'units_column': None, 'relation_column': None,
             'confirm_single_endpoint': False, 'duplicate_policy': 'reject_conflicts', 'delimiter': ','},
    'validation': {'seed': 42, 'test_fraction': 0.2, 'outer_folds': 3, 'inner_folds': 2},
    'search': {'models': ['RandomForestRegressor', 'Ridge'], 'trials': 5, 'threads': 1,
               'feature_sets':list(FEATURE_SETS), 'random_forest_max_trees':2000,'chemprop_epochs':30,
               'fingerprint': {'name': 'ECFP', 'radius': 2, 'nBits': 2048}},
}


def config(value):
    result = copy.deepcopy(DEFAULT)
    if not isinstance(value, dict) or set(value) - set(DEFAULT):
        raise ValueError('Unknown QSAR settings or invalid JSON object')
    for key, item in value.items():
        if key == 'schema':
            if type(item) is not int or item != 1: raise ValueError('Unsupported QSAR settings schema')
            continue
        if key == 'task':
            if not isinstance(item,str) or item not in MODEL_POOLS: raise ValueError('task must be regression or classification')
            result[key] = item
            continue
        if not isinstance(item, dict) or set(item) - set(DEFAULT[key]):
            raise ValueError(f'Unknown QSAR settings in {key}')
        result[key].update(item)
    d, v, s = result['data'], result['validation'], result['search']
    classification = result['task'] == 'classification'
    if classification and 'models' not in value.get('search',{}):
        s['models'] = ['RandomForestClassifier','LogisticRegression']
    c = result['classification']
    if (any(not isinstance(c[k],str) or not c[k] or c[k] != c[k].strip() for k in ('active_label','inactive_label'))
            or c['active_label'] == c['inactive_label']):
        raise ValueError('Declare distinct nonempty active_label and inactive_label strings')
    if type(c['decision_threshold']) not in (int,float) or not 0 < c['decision_threshold'] < 1:
        raise ValueError('Classification decision_threshold must be between 0 and 1')
    if any(not isinstance(d[key], str) or not d[key] for key in ('smiles_column','activity_column')):
        raise ValueError('SMILES and activity column names are required')
    if classification:
        if not isinstance(d['endpoint'],str) or not d['endpoint'].strip():
            raise ValueError('Declare the classification endpoint/assay, e.g. JAK1 inhibition')
        if d['units'] != 'class_label' or d['transform'] != 'none':
            raise ValueError('Classification uses units=class_label and transform=none')
        if d['duplicate_policy'] != 'reject_conflicts':
            raise ValueError('Classification conflicting labels must be rejected; mean/median are not class labels')
    elif d['endpoint'] not in ENDPOINTS:
        raise ValueError('Choose one endpoint: IC50, EC50, Ki, Kd or AC50')
    if not classification and d['units'] not in FACTORS and d['units'] != 'p' + d['endpoint']:
        raise ValueError('Choose M/mM/uM/µM/nM/pM, or the matching pEndpoint unit')
    if d['transform'] not in ('none', 'pActivity') or (d['transform'] == 'pActivity' and d['units'] not in FACTORS):
        raise ValueError('pActivity explicitly converts positive concentrations to -log10(molar); do not transform p-values twice')
    if d['endpoint_column'] is None and d['confirm_single_endpoint'] is not True:
        raise ValueError('Supply endpoint_column or explicitly confirm_single_endpoint=true')
    if d['duplicate_policy'] not in ('reject_conflicts', 'mean', 'median'):
        raise ValueError('duplicate_policy must be reject_conflicts, mean or median')
    if d['delimiter'] not in (',', ';', '\t'):
        raise ValueError('Choose comma, semicolon or tab delimiter')
    columns = [d[k] for k in ('smiles_column', 'activity_column', 'name_column', 'id_column',
                               'endpoint_column', 'units_column', 'relation_column') if d[k] is not None]
    if any(not isinstance(x, str) or not x for x in columns) or len(columns) != len(set(columns)):
        raise ValueError('CSV roles must use distinct, nonempty column names')
    if type(v['seed']) is not int or not 0 <= v['seed'] <= 4294967295:
        raise ValueError('seed must be an integer in 0..4294967295')
    if type(v['test_fraction']) not in (int, float) or not 0.1 <= v['test_fraction'] <= 0.4:
        raise ValueError('test_fraction must be in 0.1..0.4')
    for key in ('outer_folds', 'inner_folds'):
        if type(v[key]) is not int or not 2 <= v[key] <= 5:
            raise ValueError(f'{key} must be in 2..5')
    if (not isinstance(s['models'], list) or not s['models'] or not all(isinstance(m,str) for m in s['models'])
            or len(set(s['models'])) != len(s['models'])
            or any(m not in MODEL_POOLS[result['task']] for m in s['models'])):
        raise ValueError('Choose models for this task: '+', '.join(MODEL_POOLS[result['task']]))
    if type(s['trials']) is not int or not 1 <= s['trials'] <= 100:
        raise ValueError('trials must be in 1..100 per family per optimization')
    if type(s['threads']) is not int or not 1 <= s['threads'] <= 16:
        raise ValueError('threads must be in 1..16')
    if (not isinstance(s['feature_sets'],list) or not s['feature_sets'] or any(not isinstance(f,str) or f not in FEATURE_SETS for f in s['feature_sets'])
            or len(s['feature_sets'])!=len(set(s['feature_sets']))):
        raise ValueError('Choose distinct feature sets: '+', '.join(FEATURE_SETS))
    if type(s['random_forest_max_trees']) is not int or not 30 <= s['random_forest_max_trees'] <= 2000:
        raise ValueError('random_forest_max_trees must be in 30..2000')
    if type(s['chemprop_epochs']) is not int or not 1 <= s['chemprop_epochs'] <= 1000:
        raise ValueError('chemprop_epochs must be in 1..1000')
    fp = s['fingerprint']
    if (not isinstance(fp, dict) or set(fp) != {'name', 'radius', 'nBits'} or fp['name'] != 'ECFP'
            or type(fp['radius']) is not int or not 1 <= fp['radius'] <= 4
            or fp['nBits'] not in (256, 512, 1024, 2048, 4096)):
        raise ValueError('ECFP requires radius 1..4 and nBits 256/512/1024/2048/4096')
    return result


def read_csv(path, delimiter=',', limit=MAX_LIBRARY_ROWS):
    from src.qsar.csv_stream import CSVInput
    path=Path(path)
    with CSVInput(path,delimiter) as source:
        rows=[]
        for record in source.records():
            rows.append(record)
            if limit is not None and len(rows)>limit:raise ValueError(f'CSV limit is {limit} source rows')
        headers=source.headers
    return path.read_bytes(),headers,rows


def structure(smiles):
    from rdkit import Chem
    validated_molecule(smiles)
    canonical, identity = molecule_identity(smiles)
    # Keep stereoisomers together as ECFP here does not encode chirality.
    group = Chem.MolToSmiles(Chem.MolFromSmiles(canonical), canonical=True, isomericSmiles=False)
    return canonical, identity, fingerprint({'connectivity_group': group})


def library(path, *, smiles_column='smiles', name_column='name', id_column=None, delimiter=',', limit=MAX_LIBRARY_ROWS):
    content, headers, raw = read_csv(path, delimiter, limit)
    if id_column is None and 'row_id' in headers and 'row_id' not in (smiles_column, name_column):
        id_column = 'row_id'
    needed = [x for x in (smiles_column, name_column, id_column) if x is not None]
    if len(needed) != len(set(needed)) or not set(needed).issubset(headers):
        raise ValueError('CSV column roles are missing or overlap')
    rows = []
    for index, record in enumerate(raw, 1):
        row = {'row_id': index, 'source_id': record[id_column] if id_column else '',
               'name': record[name_column] if name_column else f'row_{index}',
               'smiles': record[smiles_column], 'status': 'valid', 'reasons': [], 'raw': record}
        try:
            row['canonical_smiles'], row['structure_id'], row['group_id'] = structure(row['smiles'])
        except (ValueError, TypeError) as error:
            row.update(status='excluded', reasons=[str(error)])
        rows.append(row)
    return content, rows


def prepare(path, settings):
    settings = config(settings)
    d = settings['data']
    content, rows = library(path, smiles_column=d['smiles_column'], name_column=d['name_column'],
                            id_column=d['id_column'], delimiter=d['delimiter'], limit=MAX_TRAIN_ROWS)
    headers = set(rows[0]['raw'])
    needed = [d[k] for k in ('activity_column', 'endpoint_column', 'units_column', 'relation_column') if d[k]]
    if not set(needed).issubset(headers): raise ValueError('Activity/endpoint/units/relation column is missing')
    groups = {}
    for row in rows:
        raw = row['raw']
        value = raw[d['activity_column']].strip()
        row['raw_activity'] = value
        if d['endpoint_column'] and raw[d['endpoint_column']].strip() != d['endpoint']:
            row['reasons'].append('Different or missing endpoint')
        if d['units_column'] and raw[d['units_column']].strip() != d['units']:
            row['reasons'].append('Different or missing units; mixed units require explicit prior preparation')
        if d['relation_column'] and raw[d['relation_column']].strip() != '=':
            row['reasons'].append('Measurement is not explicitly exact (=)')
        try:
            if settings['task'] == 'classification':
                labels = {settings['classification']['active_label']:1, settings['classification']['inactive_label']:0}
                if value not in labels: raise ValueError('Unrecognised classification label')
                number = labels[value]
            else:
                number = None
            if number is None and not re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?', value):
                raise ValueError('Activity must be an exact decimal number')
            if number is None: number = float(value)
            if not math.isfinite(number): raise ValueError('Activity is not finite')
            if d['units'] in FACTORS and number <= 0: raise ValueError('Concentration must be positive')
            row['activity'] = number
            row['target'] = -math.log10(number * FACTORS[d['units']]) if d['transform'] == 'pActivity' else number
            if not math.isfinite(row['target']): raise ValueError('Transformed activity is not finite')
        except (ValueError, OverflowError):
            row['reasons'].append('Unrecognised/missing class label; expected the explicitly declared active/inactive labels' if settings['task']=='classification'
                                  else 'Missing, nonnumeric, nonfinite, censored or invalid activity')
        if row['reasons']:
            row['status'] = 'excluded'
        else:
            groups.setdefault(row['structure_id'], []).append(row)
    samples = []
    for identity, members in groups.items():
        targets = [r['target'] for r in members]
        if len(set(targets)) > 1 and d['duplicate_policy'] == 'reject_conflicts':
            for row in members:
                row.update(status='excluded', reasons=['Conflicting exact measurements for the same structure'])
            continue
        target = statistics.mean(targets) if d['duplicate_policy'] == 'mean' else statistics.median(targets)
        sample_id = members[0]['row_id']
        samples.append({'sample_id': sample_id, 'structure_id': identity, 'group_id': members[0]['group_id'],
                        'smiles': members[0]['canonical_smiles'], 'target': target,
                        'source_row_ids': [r['row_id'] for r in members]})
        for position, row in enumerate(members):
            row.update(status='included' if position == 0 else 'duplicate_collapsed', sample_id=sample_id,
                       prepared_target=target, reasons=[] if position == 0 else ['Grouped with the same structure; one prepared sample'])
    return content, rows, samples, settings


def class_distribution(samples):
    counts = {label: sum(s['target']==label for s in samples) for label in (0,1)}
    return {'samples':len(samples), 'groups':len({s['group_id'] for s in samples}),
            'inactive':counts[0], 'active':counts[1],
            'active_fraction':counts[1]/len(samples) if samples else None}


def stratified_groups(samples, fractions, seed):
    """Seeded whole-group allocation minimizing squared class-count deviation.

    Never separates groups, resamples rows or uses molecular features/metrics.
    Exact ratios are possible for divisible singleton groups; otherwise counts
    are approximate and every resulting distribution is preserved for inspection.
    """
    members = {}
    for sample in samples:
        if sample['target'] not in (0,1): raise ValueError('Stratification requires binary targets')
        counts = members.setdefault(sample['group_id'],[0,0])
        counts[int(sample['target'])] += 1
    totals = [sum(c[label] for c in members.values()) for label in (0,1)]
    if not all(totals): raise ValueError('Classification requires both active and inactive samples')
    targets = [[fraction*total for total in totals] for fraction in fractions]
    best = None
    rng = random.Random(seed)
    # Keep successful historical allocations unchanged. If fractional targets
    # round a rare class out of a part, reserve one member of each class first
    # and retry with class-presence targets and rare-class groups first.
    for attempt in range(32):
        if attempt == 16:
            if best is not None: break
            if any(total < len(fractions) for total in totals): break
            for label, total in enumerate(totals):
                original = [fraction*total for fraction in fractions]
                deficit = sum(max(0, 1-value) for value in original)
                excess = sum(max(0, value-1) for value in original)
                for part, value in enumerate(original):
                    targets[part][label] = max(1, value) - (deficit*(value-1)/excess if value>1 and excess else 0)
        groups = sorted(members)
        rng.shuffle(groups)
        if attempt < 16:
            groups.sort(key=lambda group: (-sum(members[group]),-max(members[group])))
        else:
            groups.sort(key=lambda group: (-max(members[group][k]/totals[k] for k in (0,1)), -sum(members[group])))
        counts = [[0,0] for _ in fractions]
        group_counts = [0]*len(fractions)
        mapping = {}
        for group in groups:
            vector = members[group]
            def increment(bin_id):
                return sum(((counts[bin_id][k]+vector[k]-targets[bin_id][k])**2
                            -(counts[bin_id][k]-targets[bin_id][k])**2)/max(targets[bin_id][k],1e-12) for k in (0,1))
            choices = list(range(len(fractions)))
            rng.shuffle(choices)
            chosen = min(choices,key=increment)
            mapping[group] = chosen
            group_counts[chosen] += 1
            counts[chosen] = [counts[chosen][k]+vector[k] for k in (0,1)]
        if not all(min(c)>0 for c in counts) or min(group_counts)<2: continue
        loss = sum((counts[b][k]-targets[b][k])**2/max(targets[b][k],1e-12)
                   for b in range(len(fractions)) for k in (0,1))
        if best is None or loss < best[0]: best = (loss,mapping)
        if loss < 1e-15: break
    if best is None:
        raise ValueError('Cannot form grouped stratified splits with both classes and at least two groups per part; add data or reduce folds')
    return {str(s['sample_id']):best[1][s['group_id']] for s in samples}


def folds(samples, count, seed, task='regression'):
    groups = sorted({s['group_id'] for s in samples})
    if len(groups) < count * 2: raise ValueError('Each validation fold requires at least two independent structure groups')
    if task == 'classification': return stratified_groups(samples,[1/count]*count,seed)
    random.Random(seed).shuffle(groups)
    mapping = {group: index % count for index, group in enumerate(groups)}
    return {str(s['sample_id']): mapping[s['group_id']] for s in samples}


def partitions(samples, validation, task='regression'):
    groups = sorted({s['group_id'] for s in samples})
    if len(groups) < 12: raise ValueError('Training requires at least 12 distinct structure groups after preparation')
    if task == 'classification':
        assignment = stratified_groups(samples,[1-validation['test_fraction'],validation['test_fraction']],validation['seed'])
        test_groups = {s['group_id'] for s in samples if assignment[str(s['sample_id'])]==1}
    else:
        random.Random(validation['seed']).shuffle(groups)
        size = max(2, math.ceil(len(groups) * validation['test_fraction']))
        test_groups = set(groups[:size])
    train = [s for s in samples if s['group_id'] not in test_groups]
    test = [s for s in samples if s['group_id'] in test_groups]
    outer = folds(train, validation['outer_folds'], validation['seed'] + 1,task)
    inner = {}
    for fold in range(validation['outer_folds']):
        subset = [s for s in train if outer[str(s['sample_id'])] != fold]
        inner[str(fold)] = folds(subset, validation['inner_folds'], validation['seed'] + 100 + fold,task)
    result = {'train_ids': [s['sample_id'] for s in train], 'test_ids': [s['sample_id'] for s in test],
            'outer_folds': outer, 'inner_folds': inner,
            'final_inner_folds': folds(train, validation['inner_folds'], validation['seed'] + 200,task),
            'policy': 'seeded connectivity groups; stereoisomers stay together; no scaffold extrapolation claim'}
    if task == 'classification':
        result['allocation_method'] = 'grouped-stratification-v2-class-presence-fallback'
        result['policy'] = 'seeded grouped stratification; minimize class-count deviation; whole connectivity groups; ratios approximate when indivisible'
        result['class_distributions'] = {'prepared':class_distribution(samples),'train':class_distribution(train),'test':class_distribution(test)}
        maps = {'outer':outer,'final_inner':result['final_inner_folds'],**{'inner-'+k:m for k,m in inner.items()}}
        result['class_distributions']['folds'] = {name:{str(fold):class_distribution([s for s in train if mapping.get(str(s['sample_id']))==fold])
            for fold in sorted(set(mapping.values()))} for name,mapping in maps.items()}
    return result
