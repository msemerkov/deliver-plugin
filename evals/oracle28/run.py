"""Replay a pinned historical oracle outside the working copy. Python 3.12+."""
import argparse
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

if sys.version_info < (3, 12):
    raise SystemExit("The historical oracle requires Python 3.12 or later")
import tomllib

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine-rs"
MAPS = ENGINE / "tests/contracts"
BASE = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"
HARNESS = "c040edcc92287ecdc5b69946277cacbecb33a68e"
FLAGS = ["--full-next", "--with-resume", "--with-sync-chat"]
PYTHON = [sys.executable, "-IB"]


def archive(dest, revision, *paths):
    with tempfile.TemporaryFile() as raw:
        subprocess.run(["git", "--no-replace-objects", "archive", "--format=tar", revision, "--", *paths],
                       cwd=ROOT, stdout=raw, check=True, env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="file"))
        raw.seek(0)
        with tarfile.open(fileobj=raw) as tar:
            tar.extractall(dest, filter="data")


def prepare(dest):
    archive(dest, HARNESS, ":(glob)engine-rs/*.py", "evals/rust/compare.py",
            "evals/rust/smoke.sh", "evals/rust/src/steps.json",
            "evals/portability/review_stop.py", "evals/portability/admission122.py",
            "evals/portability/test_admission122.py")
    work = dest / "engine-rs"
    (work / "src").mkdir()
    shutil.copyfile(ENGINE / "src/guidance.json", work / "src/guidance.json")
    shutil.copyfile(ENGINE / "src/steps.json", work / "src/steps.json")
    # Adapt the temporary comparison driver only. Never edit the reference engine.
    version = tomllib.loads((ENGINE / "Cargo.toml").read_text())["package"]["version"]
    fixture = work / "release_fixture.py"
    source = fixture.read_text()
    marker = '"3.0.0" if native'
    if source.count(marker) != 1:
        raise ValueError("unexpected version check in frozen harness")
    fixture.write_text(source.replace(marker, f"{version!r} if native"))
    # 3.1.1 adds one diagnostic to the refusal and the rejected check.
    # Extend the expected tuple only. Compare the entire native result as before.
    checks = work / "checks_contract.py"
    source = checks.read_text()
    marker = "        expected = invoke(PY)\n"
    if source.count(marker) != 1:
        raise ValueError("unexpected paired check driver")
    checks.write_text(source.replace(marker, marker + '''
        if error == "expected_failure_missing":
            details = {
                "test_migrated_project": ["report_missing", "marker_missing", "wrong_exit", "report_missing"],
                "test_pytest": ["invalid_report"],
                "test_jest": ["target_path_mismatch"],
                "test_conflicting_junit": ["invalid_report"] * 3 + ["import_error"],
                "test_inventory_survives_invalidation": ["inventory_mismatch"],
            }
            diagnostic = expected[0]["diagnostic"]
            attempt = diagnostic["attempt"]
            detail = details[self._testMethodName][attempt - 1]
            diagnostic["detail"] = detail
            expected[2][Path(str(attempt)) / "test.json"]["detail"] = detail
'''))
    doctor = work / "read_contract.py"
    source = doctor.read_text()
    changes = {
        'p = subprocess.run([binary, *args],': (
            'env = dict(env, ORACLE_RUNTIME="native" if binary == RUST else "reference")\n'
            '            p = subprocess.run([binary, *args],'),
        'test "$*" = "auth status" &&': (
            'expected="auth status"\\n'
            'if test "$ORACLE_RUNTIME" = native; then expected="auth status --hostname '
            '\' + host + \'.com"; fi\\n'
            'test "$*" = "$expected" &&'),
    }
    for old, new in changes.items():
        if source.count(old) != 1:
            raise ValueError("unexpected authentication fixture")
        source = source.replace(old, new)
    doctor.write_text(source)
    client = work / "client_contract.py"
    source = client.read_text()
    # Doctor now reports the registered command, which on macOS contains
    # /private/var. Use a distinct canary in every secret and its assertion.
    if source.count("private") != 4 or source.count('"auth status"') != 1:
        raise ValueError("unexpected client fixture")
    client.write_text(source.replace("private", "oracle-secret-31")
                      .replace('"auth status"', '"auth status --hostname github.com"'))
    return work


def collect(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from collect(case)
        else:
            yield type(case).__name__ + "." + case._testMethodName


def inspect_suite(name):
    # Every collection process has fresh imports and no project on sys.path.
    if not re.fullmatch(r"[a-z_]+\.py", name):
        raise ValueError("invalid test module")
    work = Path.cwd()
    src = (work.parent / "evals/rust" if name == "compare.py" else work) / name
    sys.argv = [str(src)]
    if name == "compare.py":
        sys.argv.extend([str(work.parent), sys.executable, *FLAGS])
    spec = importlib.util.spec_from_file_location(src.stem, src)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    print(json.dumps(list(collect(unittest.defaultTestLoader.loadTestsFromModule(module)))))


def inventory(work, env):
    rows = (MAPS / "baseline.tsv").read_text().splitlines()
    suites = {}
    for row in rows[1:]:
        name, cls, method = row.split("\t")
        suites.setdefault(name, []).append(f"{cls}.{method}")
    if (len(rows) != 527 or len(set(rows)) != len(rows) or len(suites) != 25 or
            rows[0] != "suite\tclass\tmethod"):
        raise ValueError("invalid inventory")
    for name, methods in suites.items():
        cmd = PYTHON + [str(Path(__file__).resolve()), "--collect", name]
        got = subprocess.check_output(cmd, cwd=work, env=env, text=True)
        if json.loads(got) != methods:
            raise ValueError(f"{name}: frozen test inventory changed")
    print(f"{len(suites)} suites, {len(rows)-1} methods", flush=True)
    return suites


def build(work):
    target = work / "target/debug"
    target.mkdir(parents=True)
    for test, name in [(False, "deliver-engine"), (True, "crash-test")]:
        cmd = ["cargo", "test" if test else "build", "--release", "--locked",
               "--no-default-features", "--bin", "deliver-engine", "--message-format=json"]
        if test:
            cmd.append("--no-run")
        lines = subprocess.check_output(cmd, cwd=ENGINE, text=True).splitlines()
        files = [r["executable"] for r in map(json.loads, lines)
                 if r.get("executable") and r["profile"]["test"] == test]
        [binary] = files
        shutil.copy2(binary, target / name)
    return target


def residual(suites):
    complete = set()
    # Only use maps that the native checker actually consumes.
    source = (ENGINE / "tools/coverage.rs").read_text()
    names = re.findall(r'include_str!\("\.\./tests/contracts/([a-z]+\.tsv)"\)', source)
    for name in set(names) - {"baseline.tsv", "partial.tsv"}:
        path = MAPS / name
        for row in path.read_text().splitlines():
            name, cls, method, _ = row.split("\t")
            complete.add((name, f"{cls}.{method}"))
    all_methods = {(name, method) for name, methods in suites.items() for method in methods}
    if not complete.issubset(all_methods) or len(complete) != 484:
        raise ValueError("check native contract maps before selecting residual tests")
    selected = {name: [m for m in methods if (name, m) not in complete]
                for name, methods in suites.items()}
    if selected["compare.py"]:
        raise ValueError("compare.py only supports an entire replay")
    return selected


def package_checks(dest, work, env):
    # The driver imports historical test helpers. Stage today's package inputs.
    for folder in ("docs", "agents", "skills", "schemas", ".claude-plugin", "adapters"):
        target = dest / folder
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(ROOT / folder, target, symlinks=True)
    for file in ("scripts/render-antigravity-agents.sh", "evals/portability/stage123.py",
                 "evals/portability/positive123.py", "evals/portability/runtime123.py"):
        shutil.copy2(ROOT / file, dest / file)
    binary = build(work) / "deliver-engine"
    probe = dest / "probe"
    subprocess.run(["rustc", "--edition", "2021", ROOT / "evals/portability/probe123.rs",
                    "-o", probe], check=True)
    for script, extra in [("runtime123.py", []), ("positive123.py", ["Positive"])]:
        subprocess.run(PYTHON + [dest / "evals/portability" / script, binary, probe, *extra],
                       env=env, cwd=dest, check=True)
    subprocess.run(PYTHON + ["-m", "unittest", "discover", "-s", "tests/engine",
                             "-p", "test_cli_contract.py"], cwd=dest,
                   env=dict(env, DELIVER_TEST_CLI=str(binary)), check=True)


def run(dest, mode):
    archive(dest, BASE)
    home = dest / "home"
    home.mkdir()
    path = [str(Path(sys.executable).parent)]
    path.extend(item for item in os.get_exec_path() if Path(item).is_absolute())
    env = dict(PATH=os.pathsep.join(path), PYTHONNOUSERSITE="1",
               HOME=str(home), RELEASE_CONTRACT="1", GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1")
    subprocess.run(PYTHON + ["-c", "from jsonschema import Draft202012Validator; "
                             "from referencing import Registry, Resource"], cwd=dest, env=env, check=True)
    if mode == "reference":
        # Historical Python-only checks never import anything from the current tree.
        def reference(cmd, cwd=dest):
            subprocess.run(cmd, env=dict(env, PYTHONPATH=str(dest / "lib")), cwd=cwd, check=True)
        if sys.platform == "darwin":
            reference(["bash", "tests/test-hooks-and-statusline.sh"])
        reference([sys.executable, "-B", "evals/audit/test_audit.py"])
        reference([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests/engine"])
        reference([sys.executable, "-B", "-m", "unittest", "test_bench.Benchmark.test_instruction_footprint",
                   "test_bench.Benchmark.test_flow", "test_bench.Benchmark.test_cli_process_budget"],
                  dest / "evals/performance")
        return
    work = prepare(dest)
    if mode == "package":
        package_checks(dest, work, env)
        return
    suites = inventory(work, env)
    if mode == "inventory":
        print(sum(map(len, residual(suites).values())), "residual tests")
        return
    target = build(work)
    env["RUST_TEST_EXE"] = str(target / "crash-test")
    reader = target / "deliver-engine"

    def check(cmd):
        subprocess.run(cmd, cwd=work, env=env, check=True)

    check(PYTHON + ["guidance_table.py", "--check"])
    report = subprocess.check_output([reader, "doctor"], cwd=work, env=env)
    if json.loads(report)["runtime"] != "rust":
        raise RuntimeError("wrong runtime")
    selected = suites if mode == "full" else residual(suites)
    for name, methods in selected.items():
        if not methods:
            continue
        print(name, len(methods), flush=True)
        if name == "compare.py":
            check(PYTHON + ["../evals/rust/compare.py", str(dest), reader, *FLAGS])
        else:
            check(PYTHON + [name, *methods])
    if mode == "full":
        check(["bash", "../evals/rust/smoke.sh", reader, "../tests/engine/fixture-v2-270.json"])
    print("Oracle replay complete", sum(map(len, selected.values())))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--collect":
        inspect_suite(sys.argv[2])
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("mode", choices=["inventory", "residual", "full", "reference", "package"])
        args = parser.parse_args()
        with tempfile.TemporaryDirectory(prefix="deliver-oracle-") as directory:
            run(Path(directory).resolve(), args.mode)
