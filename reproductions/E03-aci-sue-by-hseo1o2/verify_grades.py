"""Extract only public diagnostic outcomes from two completed SWE-bench controls."""
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
public = {}
for name in ('negative', 'gold'):
    evaluation = root/name/'evaluation'
    run = f'e03-{name}-control'
    summary = json.loads((evaluation/f'{name}.{run}.json').read_text())
    if summary['completed_instances'] != 5 or summary['error_instances'] or summary['empty_patch_instances']:
        raise ValueError(f'Incomplete {name} evaluation')
    results = {}
    for instance in summary['completed_ids']:
        source = evaluation/'logs/run_evaluation'/run/name/instance/'report.json'
        report = json.loads(source.read_text())[instance]
        status = report['tests_status']['FAIL_TO_PASS']
        if not report['patch_successfully_applied'] or not (status['success'] or status['failure']):
            raise ValueError(f'Unverified control {name} {instance}')
        if report['resolved'] != (instance in summary['resolved_ids']):
            raise ValueError('inconsistent reports')
        results[instance] = {'applied':True, 'resolved':report['resolved'],
                             'fail_to_pass_success':len(status['success']),
                             'fail_to_pass_failure':len(status['failure'])}
    public[name] = results
if public['negative'].keys() != public['gold'].keys():
    raise ValueError('Different task sets')
print(json.dumps(public,indent=2,sort_keys=True))
