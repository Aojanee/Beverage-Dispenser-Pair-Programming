"""Run each test directory in a fresh interpreter; fail on missing/empty groups."""
import json
from pathlib import Path
import subprocess
import sys


GROUPS = (
    'ingredient_service/tests', 'tests/data_maintenance', 'tests/machine',
    'tests/integration', 'tests/sales', 'tests/gui_contract', 'GUI/tests',
)
CHILD = r'''
import json, sys, unittest
from pathlib import Path
# Preserve the GUI author's original `from backend import DemoBackend` test import.
if sys.argv[1] == 'GUI/tests':
    sys.path.insert(0, str(Path('GUI').resolve()))
suite = unittest.defaultTestLoader.discover(sys.argv[1])
count = suite.countTestCases()
if count == 0:
    raise SystemExit('No tests discovered: ' + sys.argv[1])
result = unittest.TextTestRunner(verbosity=2).run(suite)
print('VERIFY_RESULT=' + json.dumps(dict(discovered=count, run=result.testsRun,
    failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped))))
raise SystemExit(0 if result.wasSuccessful() and not result.skipped else 1)
'''


def main():
    root = Path(__file__).resolve().parents[1]
    results = []
    for group in GROUPS:
        print('\nRunning ' + group, flush=True)
        run = subprocess.run([sys.executable, '-c', CHILD, group], cwd=root,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(run.stdout, end='', flush=True)
        markers = [line.removeprefix('VERIFY_RESULT=') for line in run.stdout.splitlines()
                   if line.startswith('VERIFY_RESULT=')]
        counts = json.loads(markers[0]) if len(markers) == 1 else {}
        results.append(dict(group=group, exit_code=run.returncode, **counts))
    passed = all(r['exit_code'] == 0 and r.get('run', 0) == r.get('discovered', -1)
                 and r.get('run', 0) > 0 for r in results)
    print('VERIFY_SUMMARY=' + json.dumps(dict(python=sys.version.split()[0], groups=results,
                                            total=sum(r.get('run', 0) for r in results), passed=passed)))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
