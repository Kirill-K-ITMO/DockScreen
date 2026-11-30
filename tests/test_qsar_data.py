import copy
import csv
import math
from pathlib import Path

import pytest

from src.qsar.data import DEFAULT, config, prepare, partitions, library


def settings(**data):
    value = copy.deepcopy(DEFAULT)
    value['data'].update(endpoint='IC50',units='nM',confirm_single_endpoint=True)
    value['data'].update(data)
    return value


def dataset(path, rows, headers=('name','smiles','activity')):
    with path.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)
    return path


@pytest.mark.parametrize('units,value,expected',[('nM','10',8),('uM','0.1',7),('M','1e-6',6),('pM','1000',9)])
def test_only_explicit_pactivity_conversion(tmp_path, units, value, expected):
    file=dataset(tmp_path/'in.csv',[('a','CCO',value)])
    _,rows,samples,_=prepare(file,settings(units=units,transform='pActivity'))
    assert samples[0]['target']==pytest.approx(expected)
    assert rows[0]['activity']==float(value)
    _,_,raw,_=prepare(file,settings(units=units,transform='none'))
    assert raw[0]['target']==float(value)


@pytest.mark.parametrize('activity',['>10','<1','~2','1_000','NaN','inf','','0','-1'])
def test_censored_missing_nonfinite_and_nonpositive_are_not_exact(tmp_path, activity):
    file=dataset(tmp_path/'in.csv',[('a','CCO',activity)])
    _,rows,samples,_=prepare(file,settings())
    assert not samples and rows[0]['status']=='excluded' and rows[0]['reasons']


def test_endpoint_units_and_relations_excluded_with_original_row_ids(tmp_path):
    file=dataset(tmp_path/'in.csv',[
        ('same','CCO','10','IC50','nM','='),('same','CCN','10','Ki','nM','='),
        ('same','CCC','10','IC50','uM','='),('same','CCF','10','IC50','nM','>')],
        ('name','smiles','activity','endpoint','units','relation'))
    _,rows,samples,_=prepare(file,settings(endpoint_column='endpoint',units_column='units',relation_column='relation'))
    assert [r['row_id'] for r in rows]==[1,2,3,4]
    assert len(samples)==1 and all(r['reasons'] for r in rows[1:])
    assert [r['name'] for r in rows]==['same']*4


@pytest.mark.parametrize('policy,expected',[('reject_conflicts',None),('mean',15),('median',15)])
def test_conflicting_duplicates_and_exact_replicates(tmp_path, policy, expected):
    file=dataset(tmp_path/'in.csv',[('a','CCO',10),('b','OCC',20),('c','CCN',12),('d','NCC',12)])
    _,rows,samples,_=prepare(file,settings(duplicate_policy=policy))
    if expected is None:
        assert len(samples)==1 and all(r['status']=='excluded' for r in rows[:2])
    else:
        assert len(samples)==2 and samples[0]['target']==expected
        assert samples[0]['source_row_ids']==[1,2]
    assert rows[-1]['status']=='duplicate_collapsed'


def test_mean_duplicates_is_explicitly_in_transformed_space(tmp_path):
    file=dataset(tmp_path/'in.csv',[('a','CCO',10),('b','OCC',1000)])
    _,_,samples,_=prepare(file,settings(duplicate_policy='mean',transform='pActivity'))
    assert samples[0]['target']==pytest.approx(7.0)


def test_exact_structures_and_stereoisomers_do_not_cross_any_split(tmp_path):
    records=[(f'row{i}','C'*i,i+1) for i in range(1,24)]
    records += [('left','C[C@H](O)F',10),('right','C[C@@H](O)F',20),('dup','C',2)]
    _,rows,samples,cfg=prepare(dataset(tmp_path/'in.csv',records),settings())
    first=partitions(samples,cfg['validation'])
    assert first==partitions(samples,cfg['validation'])
    by_id={s['sample_id']:s for s in samples}
    a={by_id[i]['group_id'] for i in first['train_ids']}
    b={by_id[i]['group_id'] for i in first['test_ids']}
    assert not a & b
    for mapping in (first['outer_folds'],first['final_inner_folds'],*first['inner_folds'].values()):
        groups={}
        for key,fold in mapping.items():
            group=by_id[int(key)]['group_id']
            assert group not in groups or groups[group]==fold
            groups[group]=fold
    assert len({s['structure_id'] for s in samples})==len(samples)


@pytest.mark.parametrize('update',[{'data':{'confirm_single_endpoint':False}}, {'data':{'units':'mg/mL'}},
    {'data':{'units':'pIC50','transform':'pActivity'}}, {'validation':{'seed':True}},
    {'search':{'models':['MadeUpModel']}}, {'search':{'models':['Ridge','Ridge']}},
    {'data':{'smiles_column':None}}, {'schema':True}, {'oops':1}])
def test_bad_settings_fail_before_computation(update):
    value=settings()
    for key,item in update.items():
        if isinstance(item,dict): value[key].update(item)
        else: value[key]=item
    with pytest.raises(ValueError): config(value)


def test_invalid_graphs_preserved_and_source_ids_inherited(tmp_path):
    file=dataset(tmp_path/'in.csv',[(91,'=formula','not smiles'),(92,'same','CCO'),(93,'same','CCO.Cl')],('row_id','name','smiles'))
    _,rows=library(file)
    assert [r['source_id'] for r in rows]==['91','92','93']
    assert [r['status'] for r in rows]==['excluded','valid','excluded']


def test_malformed_and_empty_csv_rejected(tmp_path):
    for content in ('name,smiles,smiles\na,CCO,CCO\n','name,smiles\na,CCO,extra\n','name,smiles\n'):
        file=tmp_path/'bad.csv'
        file.write_text(content,encoding='utf-8')
        with pytest.raises(ValueError): library(file)
