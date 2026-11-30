"""English application text; legacy inputs and user-authored text stay intact."""
import ast
import csv
import io
import json
from pathlib import Path
import re

from test_analysis_documents import analysis_input

from src.reporting import pareto_csv
from src.reporting.combined import generate_combined_report,build_combined_data
from src.analysis.smaa_workflow import run_smaa

ROOT=Path(__file__).resolve().parents[1]
CYRILLIC=re.compile('[А-Яа-яЁё]')


def test_all_application_strings_are_english_except_supported_input_aliases():
    aliases={'да','д','нет','н','все','всё','ввести','ввод','название',
             *pareto_csv.LEGACY_HEADERS,*[k for k in pareto_csv.ROLES if CYRILLIC.search(k)],
             *[k for k in pareto_csv.DIRECTIONS if CYRILLIC.search(k)]}
    files=[ROOT/'main.py',*(ROOT/'src').rglob('*.py'),*(ROOT/'scripts').rglob('*.py')]
    remaining=[]
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node,ast.Constant) and isinstance(node.value,str) and CYRILLIC.search(node.value) and node.value not in aliases:
                remaining.append((str(path.relative_to(ROOT)),node.lineno,node.value[:100]))
    assert not remaining,remaining


def test_old_and_new_criteria_have_identical_numeric_semantics():
    legacy='Параметр;Использование;Направление;Не ниже;Не выше;Цель от;Цель до;Пояснение\nDILI;сравнивать;минимум;;0.5;;;Пользовательская заметка\n'
    current='Parameter;Use;Direction;Minimum;Maximum;Target from;Target to;Notes\nDILI;objective;min;;0.5;;;User note\n'
    assert pareto_csv.read_criteria(legacy.encode('utf-8'),{'DILI':{}})==pareto_csv.read_criteria(current.encode('utf-8'),{'DILI':{}})


def test_generated_reports_summaries_and_templates_are_english(analysis_input):
    from src.reporting.admet import report_context
    from src.reporting.docking import ReportGenerator
    root,run,criteria,settings=analysis_input
    combined=generate_combined_report(root,run)
    selected=pareto_csv.run_pareto(root,run,criteria,target='R')
    analysis=run_smaa(root,run,criteria,settings,target='R')
    standalone=run_smaa(root,run,criteria,settings,target='R',include_pareto=False)
    data=build_combined_data(root,run)
    template=root/'english.csv';pareto_csv.write_criteria_template(data,template)
    assert not CYRILLIC.search(template.read_text(encoding='utf-8-sig'))
    assert pareto_csv.read_criteria(template.read_bytes(),data['endpoints'])
    rows=json.loads((run/'preparation.json').read_text(encoding='utf-8'))
    results=json.loads((run/'results.json').read_text(encoding='utf-8'))
    for row in rows:
        for value in results[row['label']].values():value.update(smiles=row['smiles'],input_name=row['name'],selection_row_id=row['row_id'])
    report=ReportGenerator(root).generate_html_report(results,output_file=root/'docking-admet.html',admet=report_context(root,run))
    files=[combined,Path(selected['directory'])/'report.html',Path(analysis['directory'])/'report.html',
           Path(standalone['directory'])/'report.html',Path(analysis['directory'])/'SUMMARY.txt',report]
    for path in files:
        text=path.read_text(encoding='utf-8')
        assert not CYRILLIC.search(text),path
        if path.suffix=='.html':assert 'lang="en"' in text


def test_russian_candidate_names_are_preserved_as_user_data():
    row={'row_id':1,'name':'Молекула А','smiles':'CCO','values':{'DILI':.2},'admet_status':'success'}
    text=pareto_csv._candidate_dossier(row)
    assert 'Молекула А' in text and 'liver injury' in text
    assert 'Exact value: 0.2' in text
