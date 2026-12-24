"""Offline preflight of the revised metrics control. Never update historical scores."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

from replay import HERE, MUTATIONS, detected, product, regress, run_tests, work
from fixtures import frozen_file


def check(root, *names):
    result = run_tests(root, *names)
    try:
        return detected(result)
    except ValueError as exc:
        raise ValueError(result.stderr[-1200:]) from exc


def verify(case, archive, candidates):
    target = product(case)
    source = frozen_file(target).decode()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "control"
        shutil.copytree(archive / case / "input", root)
        module = root / target
        suite = root / "tests/engine"
        module.write_text(source)
        shutil.copyfile(archive / case / "acceptance.py", suite / "acceptance.py")
        checks = "checks" + case
        shutil.copyfile(HERE.parent / "experiment93" / (checks + ".py"), suite / (checks + ".py"))
        (suite / "current.py").write_bytes(frozen_file("tests/engine/test_metrics.py"))
        if check(root, "acceptance", checks, "current"):
            raise ValueError("control failed acceptance")
        probes = [("original_bug", regress(case, source))]
        for label, old, new in MUTATIONS[case]:
            if label == "ignore_sha":
                old = 'evidence.get("sha") == pushed_sha'
            if source.count(old) != 1:
                raise ValueError("mutation drift: " + label)
            probes.append((label, source.replace(old, new)))
        hits = {}
        for variant in ["base", *candidates]:
            if variant != "base":
                for previous in suite.glob("test*.py"):
                    previous.unlink()
                tests = work(archive, case + "-" + variant) / "tests/engine"
                for path in tests.glob("test*.py"):
                    shutil.copyfile(path, suite / path.name)
            module.write_text(source)
            if check(root, "discover"):
                raise ValueError("failed on clean control: " + variant)
            hits[variant] = []
            for name, code in probes:
                module.write_text(code)
                if check(root, "discover"):
                    hits[variant].append(name)
                if variant == "base" and not check(root, checks):
                    raise ValueError("independent checks missed " + name)
        expected = [name for name, _ in probes]
        baseline = ["ignore_sha"] if case == "13" else []
        if hits["base"] != baseline or hits[candidates[-1]] != expected:
            raise ValueError(f"unexpected control sensitivity: {hits}")
        return dict(sha256=hashlib.sha256(source.encode()).hexdigest(), hits=hits)


if __name__ == "__main__":
    block13, series93 = map(Path, sys.argv[1:])
    print(json.dumps({"13": verify("13", block13, list("ABCD")),
                      "17": verify("17", series93, ["plain", "light", "full"])}, indent=2))
