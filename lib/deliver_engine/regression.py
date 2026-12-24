"""Bind one assertion to a fresh runner result and the complete test scope."""
import json
from pathlib import Path
import re

from .workspace import digest, safe, under


def _single_script(argv):
    return (len(argv) in (2, 3) and argv[1:-1] in ([], ["-B"])
            and re.fullmatch(r"python(?:3(?:\.\d+)?)?", Path(argv[0]).name)
            and argv[-1].endswith(".py"))


def validate(cfg, required):
    if "regression" not in cfg:
        if required:
            if not _single_script(cfg["test"]) or not under(cfg["test"][-1], cfg["tests"]):
                raise ValueError("regression_report_required")
            safe(cfg["test"][-1])
        return
    value = cfg["regression"]
    if (not isinstance(value, dict) or value.get("format") not in ("junit", "pytest", "jest")
            or not isinstance(value.get("id"), str) or not value["id"].strip()
            or not isinstance(value.get("path"), str) or not under(value["path"], cfg["tests"])):
        raise ValueError("invalid_regression")
    if "targeted" in value and (type(value["targeted"]) is not bool
                                or value["targeted"] and (not required or value["format"] != "junit")):
        raise ValueError("invalid_targeted_regression")
    if "baseline_skips" in value:
        skips = value["baseline_skips"]
        if (not value.get("targeted") or not isinstance(skips, list)
                or any(not isinstance(name, str) or not name.strip() for name in skips)
                or len(set(skips)) != len(skips) or value["id"] in skips):
            raise ValueError("invalid_baseline_skips")
    safe(value["path"])
    if value["format"] == "pytest" and value["id"].split("::")[0] != value["path"]:
        raise ValueError("regression_path_mismatch")


def files(cfg, snapshot):
    return {name: value for name, value in snapshot.items() if under(name, cfg["tests"])}


def binding(cfg, tests):
    spec = cfg.get("regression", {})
    path = spec.get("path", cfg["test"][-1])
    fingerprint = tests.get(path, "")
    return dict(test_id=spec.get("id", path), test_path=path,
                test_hash=digest(tests), test_sha256=fingerprint.partition(":")[2]
                if not fingerprint.startswith("link:") else "")


# A zero exit alone cannot distinguish normal completion from sys.exit(0).
# Support the existing one-script profile only for a single final assert.
SCRIPT = """import json, os, runpy, sys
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
"""


def command(cfg, tests):
    argv = cfg["test"]
    if "regression" in cfg:
        return argv
    if _single_script(argv) and argv[-1] in tests:
        return [*argv[:-1], "-c", SCRIPT, argv[-1]]
    return argv


def _script(path, report, marker, red):
    import ast
    tree = ast.parse(path.read_bytes())
    assertions = [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
    if len(assertions) != 1 or assertions[0] is not tree.body[-1]:
        return False
    if len(tree.body) > 1 and tree.body[-2].end_lineno == assertions[0].lineno:
        return False
    status, detail = json.loads(report)
    if red:
        return status == "failed" and detail[0] == assertions[0].lineno and marker in detail[1]
    return status == "passed"


ASSERTION_TYPE = r"(?:[\w.]+\.)?(?:AssertionError|AssertionFailedError|JestAssertionError)"


def _junit(data):
    from xml.etree import ElementTree as ET
    root = ET.fromstring(data)
    if root.tag not in ("testsuites", "testsuite"):
        raise ValueError
    for suite in root.iter():
        if suite.tag not in ("testsuite", "testsuites"):
            continue
        cases = list(suite.iter("testcase"))
        counts = dict(tests=len(cases), failures=0, skipped=0, errors=0)
        for case in cases:
            if case.find("failure") is not None:
                counts["failures"] += 1
            if case.find("skipped") is not None or case.get("status") == "skipped":
                counts["skipped"] += 1
        if any(key in suite.attrib and int(suite.get(key)) != n for key, n in counts.items()):
            raise ValueError
    for test in root.iter("testcase"):
        name = ".".join(filter(None, (test.get("classname"), test.attrib["name"])))
        source = test.get("file")
        failures = test.findall("failure")
        if test.find("error") is not None or len(failures) > 1:
            raise ValueError
        status = test.get("status", "run")
        skipped = test.find("skipped") is not None or status not in ("run", "passed", "failed")
        if (failures and (skipped or status == "passed")) or (skipped and status in ("passed", "failed")):
            raise ValueError
        if skipped:
            yield name, "skipped", "", source
        elif failures:
            f = failures[0]
            # An explicit exception type takes precedence over nested tracebacks.
            if "type" in f.attrib:
                if not re.fullmatch(ASSERTION_TYPE, f.get("type")):
                    raise ValueError
            else:
                diagnostic = f.get("message", "").strip() or (f.text or "").strip()
                if not re.match(rf"{ASSERTION_TYPE}\b", diagnostic):
                    raise ValueError
            yield name, "failed", "\n".join((f.get("type", ""), f.get("message", ""), f.text or "")), source
        elif test.get("status") == "failed":
            raise ValueError
        else:
            yield name, "passed", "", source


def _pytest(data):
    doc = json.loads(data)
    summary = doc.get("summary", {})
    if summary.get("total") == 0 or summary.get("error") or summary.get("errors"):
        raise ValueError
    for test in doc["tests"]:
        status = test["outcome"]
        call = test.get("call", {})
        if status != "skipped" and (call.get("outcome") != status or any(
                test.get(phase, {}).get("outcome", "passed") != "passed" for phase in ("setup", "teardown"))):
            raise ValueError
        message = call.get("crash", {}).get("message") or call.get("longrepr", "")
        yield test["nodeid"], status, message, test["nodeid"].split("::")[0]


def _jest(data):
    doc = json.loads(data)
    if doc.get("numTotalTests") == 0 or doc.get("numRuntimeErrorTestSuites"):
        raise ValueError
    for suite in doc["testResults"]:
        source = suite.get("name")
        if not isinstance(source, str) or not source.strip():
            raise ValueError
        for test in suite["assertionResults"]:
            message = "\n".join(test.get("failureMessages", []))
            if any(isinstance(d, dict) and d.get("matcherResult") for d in test.get("failureDetails", [])):
                message = "AssertionError " + message
            yield test["fullName"], test["status"], message, source


# ElementTree.ParseError is a SyntaxError. Load XML support only for JUnit.
REPORT_ERRORS = (ValueError, KeyError, TypeError, IndexError, AttributeError,
                 OSError, SyntaxError, LookupError, RecursionError)


def rows(fmt, report, cwd, target=None, tests=None):
    reader = {"junit": _junit, "pytest": _pytest, "jest": _jest}[fmt]
    for name, status, message, source in reader(report):
        if source and (tests is not None or (target and target.get("path") and name == target["id"])):
            path = (cwd / source).resolve()
            if target and name == target["id"] and path != cwd / target["path"]:
                raise ValueError
            if tests is not None and (not path.is_relative_to(cwd) or str(path.relative_to(cwd)) not in tests):
                status = "missing"
        yield name, status, message


def inventory(report, binding, red, previous):
    """Check the opt-in JUnit discovery manifest against actual cases and prior RED."""
    from xml.etree import ElementTree as ET
    try:
        root = ET.fromstring(report)
        ids = [node.attrib["id"] for node in root.findall("./discovery/test")]
        cases = list(_junit(report))
        names = [name for name, *_ in cases]
        target = binding["test_id"]
        if (not all(ids) or len(set(ids)) != len(ids) or target not in ids
                or (previous and not set(previous["discovered"]).issubset(ids))
                or (not red and not previous)
                or sorted(names) != ([target] if red else sorted(ids))
                or any(name == target and path != binding["test_path"] for name, _, _, path in cases)):
            return []
        return sorted(ids)
    except REPORT_ERRORS:
        return []


def verified(cfg, cwd, report, red):
    """Runner output is untrusted. Missing, ambiguous or malformed evidence fails closed."""
    marker = cfg["expected_failure"]
    try:
        if "regression" not in cfg:
            return _script(cwd / cfg["test"][-1], report, marker, red)
        spec = cfg["regression"]
        cases = list(rows(spec["format"], report, cwd, spec))
        if spec.get("targeted"):
            allowed = set(spec.get("baseline_skips", ()))
            if any(status == "skipped" and name not in allowed for name, status, _ in cases):
                return False
        if any(status not in ("passed", "skipped", "pending", "todo", "disabled")
               for name, status, _ in cases if name != spec["id"]):
            return False
        (status, message), = [(status, msg) for name, status, msg in cases if name == spec["id"]]
        if not red:
            return status == "passed"
        assertion = rf"^{ASSERTION_TYPE}\b|^Error: expect\("
        return status == "failed" and marker in message and bool(re.search(assertion, message, re.M))
    except REPORT_ERRORS:
        return False
