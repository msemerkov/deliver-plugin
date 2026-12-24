"""Use unittest discovery with machine-readable assertion evidence for Deliver."""
import hashlib
import io
import shutil
import subprocess
import tempfile
import os
import sys
from pathlib import Path
import unittest
from xml.etree import ElementTree as ET


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.xml = ET.Element("testsuite")
        self.problems = None
        self.incomplete = False

    def startTest(self, test):
        super().startTest(test)
        self.problems = []

    def record(self, test, kind, exc, message):
        if self.problems is None:
            # Class and module fixtures can fail outside startTest/stopTest.
            self.incomplete = True
            return
        self.problems.append((kind, exc, message, test.id()))

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            kind = "failure" if issubclass(err[0], test.failureException) else "error"
            self.record(subtest, kind, err[0].__name__, str(err[1]))

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.record(test, "failure", err[0].__name__, str(err[1]))

    def addError(self, test, err):
        super().addError(test, err)
        self.record(test, "error", err[0].__name__, str(err[1]))

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.record(test, "skipped", "SkipTest", reason)

    def stopTest(self, test):
        super().stopTest(test)
        # Deliver binds RED and GREEN to the method, not to individual parameters.
        name, _, method = test.id().rpartition(".")
        path = "tests/engine/" + type(test).__module__.replace(".", "/") + ".py"
        case = ET.SubElement(self.xml, "testcase", classname=name, name=method, file=path)
        problems, self.problems = self.problems, None
        if not problems:
            return
        priority = {"skipped": 0, "failure": 1, "error": 2}
        kind, exc, message, _ = max(problems, key=lambda row: priority[row[0]])
        if kind == "failure" and len(problems) > 1:
            # Ambiguous RED must not qualify as a single matching assertion.
            exc = "MultipleOutcomes"
            message = f"{len(problems)} outcomes, see system-out"
        ET.SubElement(case, kind, type=exc, message=message)
        # Never let a parameter label supply the assertion marker.
        if len(problems) > 1 or problems[0][3] != test.id():
            ET.SubElement(case, "system-out").text = "\n".join(
                f"{identity}: {typ}: {msg}" for _, typ, msg, identity in problems)


PLAIN_ID = "test_regression93.Regression.test_target"
PLAIN_PATH = "tests/engine/test_regression93.py"
PLAIN_MARKER = "regression 93"
BASELINE = Path(__file__).resolve().with_name("baseline.xml")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def files_hash(root, folder):
    digest = hashlib.sha256()
    for path in sorted((root/folder).rglob("*")):
        require(not path.is_symlink(), "unexpected symlink")
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(str(path.relative_to(root)).encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def cases(xml):
    return {f'{row.attrib["classname"]}.{row.attrib["name"]}': row for row in xml.findall("testcase")}


def check_baseline(xml, baseline):
    old = cases(baseline)
    ids = [node.attrib["id"] for node in xml.findall("./discovery/test")]
    require(old and set(old).issubset(ids), "baseline test removed")
    for name, row in cases(xml).items():
        if row.find("skipped") is not None:
            require(name in old and old[name].find("skipped") is not None, "new skip")


def plain_red(xml):
    require(list(cases(xml)) == [PLAIN_ID], "wrong RED target")
    failure = cases(xml)[PLAIN_ID].find("failure")
    require(failure is not None and failure.get("type") == "AssertionError"
            and PLAIN_MARKER in failure.get("message", ""), "expected assertion missing")


def plain_recheck(directory, tests):
    # Re-run in a separate process to avoid reusing modules from the fixed tree.
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp)
        shutil.copytree(BASELINE.parent/"original", root, dirs_exist_ok=True)
        shutil.copytree("tests/engine", root/"tests/engine")
        with (directory/"recheck.log").open("wb") as log:
            result = subprocess.run([sys.executable, "-B", Path(__file__).resolve(), "--plain-red"],
                                    cwd=root, stdout=log, stderr=subprocess.STDOUT, timeout=60)
        require(result.returncode == 1, "RED recheck failed")
        report = root/".p93/red.xml"
        xml = ET.parse(report).getroot()
        plain_red(xml)
        require(xml.get("tests_sha256") == tests, "changed during recheck")
        report.replace(directory/"recheck.xml")


def run(mode):
    phase = target = path = None
    plain = mode in ("--plain-red", "--plain-green")
    if mode == "--phased":
        phase = os.environ.get("DELIVER_TEST_PHASE")
        target = os.environ.get("DELIVER_TEST_ID")
        path = os.environ.get("DELIVER_TEST_PATH")
        require(phase in ("red", "green") and target and path, "missing engine phase or target")
    elif plain:
        phase = mode.removeprefix("--plain-")
        target, path = PLAIN_ID, PLAIN_PATH
    else:
        require(mode in ("", "--baseline"), "unknown runner mode")

    if plain:
        directory = Path(".p93")
        require(not directory.is_symlink(), "redirected evidence")
        directory.mkdir(exist_ok=True)
        report = directory/(phase+".xml")
    else:
        report = Path(os.environ["DELIVER_TEST_REPORT"])
    if plain and phase == "green":
        report.unlink(missing_ok=True)
        red = ET.parse(directory/"red.xml").getroot()
        plain_red(red)
        tests = files_hash(Path.cwd(), "tests/engine")
        if tests != red.get("tests_sha256"):
            plain_recheck(directory, tests)
    if mode:
        require(not report.exists() and not report.is_symlink(), "report already exists")

    loader = unittest.TestLoader()
    suite = loader.discover("tests/engine")
    if mode:
        require(not loader.errors, "test discovery failed: " + "\n".join(loader.errors))
    methods = list(flatten(suite))
    ids = [test.id() for test in methods]
    if mode:
        require(len(set(ids)) == len(ids), "duplicate test ID")
    if phase:
        baseline = ET.parse(BASELINE).getroot()
        require(target in ids, "target not discovered")
        test = methods[ids.index(target)]
        require(Path(sys.modules[type(test).__module__].__file__).resolve() == Path(path).absolute(),
                "target path mismatch")
        if phase == "red":
            suite = unittest.TestSuite([test])
        if plain and phase == "red":
            require(files_hash(Path.cwd(), "lib") == baseline.get("product"), "product changed before RED")

    stream = io.StringIO() if plain else sys.stderr
    result = unittest.TextTestRunner(stream=stream, resultclass=Result, verbosity=2).run(suite)
    if plain:
        log = directory/(phase+".log")
        require(not log.is_symlink(), "redirected test log")
        log.write_text(stream.getvalue())
        sys.stderr.write(stream.getvalue())
    if (not result.testsRun or result.incomplete or len(result.xml) != result.testsRun
            or result.unexpectedSuccesses or result.expectedFailures):
        raise ValueError("incomplete test run")
    xml = result.xml
    if mode:
        executed = cases(xml)
        expected = [target] if phase == "red" else ids
        require(len(executed) == len(expected) and set(executed) == set(expected), "incomplete discovery")
        discovery = ET.SubElement(xml, "discovery")
        for identity in sorted(ids):
            ET.SubElement(discovery, "test", id=identity)
        if mode == "--baseline" or plain:
            xml.set("product", files_hash(Path.cwd(), "lib"))
            xml.set("tests_sha256", files_hash(Path.cwd(), "tests/engine"))
        if phase:
            check_baseline(xml, baseline)
            require(executed[target].find("skipped") is None, "target skipped")
            if plain and phase == "red":
                plain_red(xml)
            if plain and phase == "green":
                require(tests == xml.get("tests_sha256"), "changed during GREEN")
                require(all(node.get("id") in executed for node in red.findall("./discovery/test")),
                        "test removed since RED")
    ET.ElementTree(xml).write(report, encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    try:
        require(len(sys.argv) <= 2, "unexpected arguments")
        mode = sys.argv[1] if len(sys.argv) == 2 else ""
        # Plain runs already execute inside the CLI sandbox. Host-side grading
        # must confine imports as well as test methods and their subprocesses.
        cli = BASELINE.with_name("cli-sandbox").is_file()
        if mode in ("--plain-red", "--plain-green") or (cli and mode == "--phased"):
            raise SystemExit(run(mode))
        from isolation import isolated
        runner = Path(__file__).resolve()
        child = "import runpy,sys; sys.exit(runpy.run_path(sys.argv[1])['run'](sys.argv[2]))"
        result = isolated(Path.cwd(), ["-c", child, runner, mode], runner=runner,
                          report=Path(os.environ["DELIVER_TEST_REPORT"]), replace=not mode)
        sys.stderr.write(result.stderr)
        sys.stdout.write(result.stdout)
        raise SystemExit(result.returncode)
    except (ValueError, KeyError, OSError, ET.ParseError, subprocess.TimeoutExpired) as error:
        print(f"Invalid test evidence: {error}", file=sys.stderr)
        raise SystemExit(2)
