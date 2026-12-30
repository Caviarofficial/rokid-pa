"""Strictly merge completed scenario identities after a verified controller exit."""
import json
from datetime import datetime, timezone
from pathlib import Path

names=['broad-v1','broad-resume-s4','broad-repeat-a','broad-repeat-b','broad-repeat-c']
parts={name:json.loads(Path('reports/'+name+'.json').read_text()) for name in names}
first=parts['broad-v1']
interruption=json.loads(Path('reports/broad-v1-interruption.json').read_text())
assert interruption['verified_process_terminal'] and interruption['controller_exit_code']==143
cases=[];provenance=[]
for name,data in parts.items():
    assert data['code_sha256']==first['code_sha256'] and data['definition_sha256']==first['definition_sha256']
    assert data['suite_sha256']==first['suite_sha256']
    if name!='broad-v1':assert data['status']=='completed'
    complete=[c for c in data['cases'] if c['status']=='completed']
    provenance.append({'report':'reports/'+name+'.json','status':data['status'],'completed_cases':len(complete),
                       'evaluator_sha256':data['evaluator_sha256']})
    cases += [{**c,'raw_report':'reports/'+name+'.json'} for c in complete]
suite=json.loads(Path('tests/fixtures/broad_pa_v1.json').read_text())
expected={(c['id'],0) for c in suite['cases']} | {(i,t) for i in suite['repeat_ids'] for t in (1,2)}
actual=[(c['id'],c['trial']) for c in cases]
assert len(actual)==len(set(actual))==72 and set(actual)==expected, 'Missing or duplicate completed scenario identity'
out={**first,'status':'completed','cases':cases,'executions':len(cases),'expected_executions':72,
     'passed_checks':sum(c['passed_checks'] for c in cases),
     'reported_tokens':sum(s.get('usage',{}).get('total_tokens',0) for c in cases for s in c['steps']),
     'finished_at':datetime.now(timezone.utc).isoformat(),'evaluator_sha256':'multiple frozen recorders; see source_parts',
     'source_parts':provenance,'controller_interruption':interruption,
     'interrupted_case_not_scored':[c for c in first['cases'] if c['status']!='completed']}
Path('reports/broad-v1-complete.json').write_text(json.dumps(out,ensure_ascii=False,indent=2))
print('Merged',len(cases),'completed executions; interrupted raw attempt retained separately.')
