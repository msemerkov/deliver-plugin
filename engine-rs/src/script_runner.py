import json, os, runpy, sys
from pathlib import Path
path = Path(sys.argv[1])
sys.argv = sys.argv[1:]
sys.path[0] = str(path.resolve().parent)
def record(outcome, message):
    Path(os.environ['DELIVER_TEST_REPORT']).write_text(json.dumps([outcome, message]))
try:
    runpy.run_path(str(path), run_name='__main__')
except AssertionError as exc:
    tb = exc.__traceback__
    while tb.tb_next:
        tb = tb.tb_next
    if Path(tb.tb_frame.f_code.co_filename).resolve() == path.resolve():
        record('failed', [tb.tb_lineno, str(exc)])
    raise
else:
    if __debug__:
        record('passed', '')
