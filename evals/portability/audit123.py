"""Cross-check the pinned #123 release, native jobs and paired measurements.
A successful audit means the evidence is consistent, not that rollout is approved.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PERF = HERE.parent / "performance"
sys.path[:0] = [str(HERE), str(PERF)]
import report123 as timing
from bench import require
from paired107 import sha
from candidate123 import candidate, check_candidate
from verify_actions123 import clean, verify_probes, workflows
import verify_clients123
import verify_claude123
import verify_kimi123
from verify_clients123 import verify as clients

# Archive names distinguish native execution from a translated recovery test.
TARGETS = (
    ("macos", "arm64", "macos-arm64", "macos-arm64"),
    ("linux", "arm64", "linux-arm64", "linux-arm64"),
    ("macos", "x86_64", "macos-intel", "macos-x86_64-rosetta"),
    ("linux", "x86_64", "linux-x86_64", "linux-amd64-translated"),
)


def load(path):
    return json.loads(path.read_bytes())


def assess(name, arch, client, recovery, release, restored):
    intel = arch == "x86_64"
    directory = PERF / ("x86_123" if intel else "release123")
    package = timing.evidence((directory / f"{name}.txt").read_text().splitlines())
    engine = package["deliver-engine"]["sha256"]
    series = list(map(json.loads, (directory / f"{name}.jsonl").read_text().splitlines()))
    cases, _ = timing.verify(name, series, package, timing.X86 if intel else timing.TARGETS)
    grades = Counter(timing.verdict(cases[k][-1][k[0]]) for k in timing.CASES)
    if intel:
        report = load(directory / f"{name}-contract.json")
        require(report["host"] == ("Linux" if name == "linux" else "Darwin") + " x86_64"
                and report["binary_sha256"] == engine, "contract binary differs")
        total = report["rust"] + report["differential"]
        installed = len(report["installed"]) + report["receipts"]
        probes = len(verify_probes(map(json.dumps, report["path"])))
        scenarios = report["installed"]
    else:
        saved = release[f"{name}_arm64"]
        total = saved["full"]["pass_count"]
        report = saved["installed"]
        installed = len(report["scenarios"])
        probes = report["path_probes"]
        scenarios = report["scenarios"]
    expected = {"test_operator", "test_migrate"} | {
        f"test_{route}_{order}" for route in ("light", "spec", "contract_first", "prototype_first")
        for order in ("tests_first", "code_first")
    }
    if not intel and name == "linux":
        expected.update(("test_github", "test_gitlab"))
    require(len(scenarios) == len(expected) and set(scenarios) == expected, "missing installed route")
    require(total == 520 and installed == (12 if name == "linux" else 10)
            and report["cli_contract"] == 6 and probes == 4, "incomplete contract")
    cycle = load(HERE / "clients123" / f"{client}.json")
    clients(cycle)
    require(cycle["rows"][1]["sha256"] == engine, "client binary differs")
    if name == "linux":
        require("mentions" in cycle, "missing explicit invocation")
    record = restored[recovery]
    require(record["update"] == 26 and len(record["restore"]) == 5 and set(record["restore"]) == {
        "incomplete_or_substituted_media", "interrupted_after_rotation", "loss_before_green",
        "revoked_media", "wrong_or_missing_binding",
    }, "missing recovery case")
    return dict(engine_sha256=engine, client_updater_sha256=cycle["signed"]["updater_sha256"],
                measured_payload_sha256=package["payload"]["sha256"],
                measured_updater_sha256=package["deliver-update"]["sha256"],
                contract=total, cli=report["cli_contract"], installed=installed,
                path_probes=probes, clients=cycle["versions"], recovery_environment=recovery,
                updater_tests=record["update"], restore_tests=len(record["restore"]),
                p95=dict(passed=grades["в допуске"], noisy=grades["шум"],
                         failed=grades["выше порога"]),
                cold_next_p95_ms=round(cases["next", 12, False][-1]["next"]["rust"]["ms"][1], 3))


def inventory():
    # Cargo declarations only. Exclude unused target packages and the workspace root.
    result = {}
    for crate in ("engine-rs", "updater-rs"):
        dependencies = {}
        for osname, arch, _, _ in TARGETS:
            target = ("aarch64" if arch == "arm64" else arch) + (
                "-apple-darwin" if osname == "macos" else "-unknown-linux-gnu")
            data = json.loads(subprocess.check_output([
                "cargo", "metadata", "--offline", "--locked", "--format-version", "1",
                "--no-default-features", "--filter-platform", target,
                "--manifest-path", ROOT / crate / "Cargo.toml",
            ]))
            used = {n["id"] for n in data["resolve"]["nodes"]} - {data["resolve"]["root"]}
            for item in data["packages"]:
                if item["id"] in used:
                    key = item["name"] + "@" + item["version"]
                    dependencies.setdefault(key, dict(license=item["license"], targets=[]))["targets"].append(target)
        result[crate] = dict(lock_sha256=sha(ROOT / crate / "Cargo.lock"), packages=dependencies)
    return result


FINAL = HERE / "final123"
RUNNERS = {"macos-15": ("macos", "arm64"), "macos-15-intel": ("macos", "x86_64"),
           "ubuntu-24.04": ("linux", "x86_64"), "ubuntu-24.04-arm": ("linux", "aarch64")}


def check_performance(folder, name, arch, manifest):
    package = timing.evidence((folder / "measure.txt").read_text().splitlines())
    for item, key in [("deliver-engine", "engine"), ("deliver-update", "updater"), ("payload", "payload")]:
        require(package[item]["sha256"] == manifest[key + "_sha256"], "mixed candidate: " + key)
    series = list(map(json.loads, (folder / "measure.jsonl").read_text().splitlines()))
    cases, _ = timing.verify(name, series, package, timing.X86 if arch == "x86_64" else timing.TARGETS)
    return {f"{op}/{size}/{int(edit)}": timing.verdict(cases[op, size, edit][-1][op])
            for op, size, edit in sorted(timing.CASES | {timing.EXTRA})}


def check_job(folder, runner, commit, raw):
    name, arch = RUNNERS[runner]
    host = "Linux" if name == "linux" else "Darwin"
    manifest = load(folder / "candidate.json")
    lines = clean(raw)
    require(any(l.startswith(sha(folder / "measure.jsonl") + "  ") and l.endswith("/measure.jsonl")
                for l in lines), "wrong raw measurements")
    require(commit in lines and f"{host} {arch}" in lines, "wrong revision or runner")
    require(manifest["target"] == name + "-" + ("x86_64" if arch == "x86_64" else "aarch64")
            and manifest["guard"] == "kimi/guard.json" and json.dumps(manifest, sort_keys=True) in lines,
            "wrong staged candidate")
    for item, path in (("engine", "engine-rs/target/release/deliver-engine"),
                       ("updater", "updater-rs/target/release/deliver-update")):
        require(manifest[item + "_sha256"] + "  " + path in lines, "wrong binary")
    require(not any(l.startswith(("FAILED (", "FAIL:", "ERROR:", "##[error]")) for l in lines),
            "failed tests")
    expected = {key: set(value) for key, value in verify_kimi123.TESTS.items()}
    expected["Kimi"].update(("legacy_main", "missing_progress"))
    expected["Offline"].update(("legacy_session", "state_without_projection"))
    for suite, tests in expected.items():
        for test in tests:
            require(lines.count(f"test_{test} (__main__.{suite}.test_{test}) ... ok") == 1,
                    f"missing or repeated {suite}.{test}")
    report, = [json.loads(l.split("CLAUDE123 ", 1)[1]) for l in lines if "CLAUDE123 {" in l]
    verify_claude123.verify(report, host, arch)
    target = host.lower() + ("-x64" if arch == "x86_64" else "-arm64")
    require(f"{target} claude {report['cli']}" in lines and "2.11.0" in lines, "wrong CLI")
    cycle = verify_clients123.extract(raw)
    require(f"{target} kimi {cycle['kimi_sha256']}" in lines and
            any(l.startswith("b4b085fa27eb02f8917804cf4ce614ecaac916fea847e72b04f2dbec3727f71c  ")
                and l.endswith("/package/dist/main.mjs") for l in lines), "wrong Kimi source")
    for item, digest in (("engine", cycle["rows"][1]["sha256"]), ("updater", cycle["signed"]["updater_sha256"])):
        require(digest == report[item] == manifest[item + "_sha256"], "mixed client " + item)
    if name == "linux":
        cycle["mentions"] = verify_clients123.mentions(raw)
        for forge in ("github", "gitlab"):
            require(f"test_{forge} (__main__.Receipts.test_{forge}) ... ok" in lines, "missing receipt")
    suites = load(HERE / "release123.json")["suites"]
    suites["admission_contract.py"] += 1
    counts = [int(m[1]) for l in lines if (m := re.fullmatch(r"Ran (\d+) tests? in [0-9.]+s", l))]
    tail = [10, 6, 3, 1, *suites.values()] + ([2] if name == "linux" else [])
    claude_counts = [8, 8] if name == "linux" else [8]
    require(counts == [26, 5, 16] + claude_counts + tail + [6, 6, 15], f"wrong suites {counts}")
    require(lines.count("OK (skipped=2)") == 1 and lines.count("OK") == len(counts) - 1,
            "unexpected skipped or missing tests")
    if name == "linux":
        require(lines.count("test_isolation (__main__.Installed.test_isolation) ... ok") == 1,
                "missing Linux isolation")
    require(sum(l.startswith("test result: ok. 7 passed; 0 failed; 5 ignored") for l in lines) == 2,
            "missing Rust suites")
    return dict(candidate=manifest, log_sha256=hashlib.sha256(raw).hexdigest(),
                installed=workflows(lines), path_probes=len(verify_probes(lines)),
                cycle=cycle, claude=report, measure_sha256=sha(folder / "measure.jsonl"), tests={k:len(v) for k,v in expected.items()},
                contract=sum(suites.values()) + 7, p95=check_performance(folder, name, arch, manifest))


def inputs():
    files = [HERE / name for name in ("seal123.py", "stage123.py")]
    for crate in ("engine-rs", "updater-rs"):
        base = ROOT / crate
        files.extend([base / "Cargo.toml", base / "Cargo.lock"])
        files.extend(p for p in (base / "src").rglob("*") if p.is_file())
    listing = {p.relative_to(ROOT).as_posix(): sha(p) for p in files}
    return hashlib.sha256(json.dumps(listing, sort_keys=True).encode()).hexdigest()


# Fixed input digest of the archived four-platform jobs. Never assign those
# jobs to the current checkout when replaying an old collection.
ARCHIVED_INPUTS = "6e90e8c49ed75028d24480062901d4bf04bc78fe742cdca5438202101eb6324c"


def verify_matrix(evidence):
    """Check a candidate against the current sources, never just the archive."""
    _verify_matrix(evidence, inputs())


def verify_archived_matrix(evidence):
    """Read the historical #123 baseline. This does not qualify a new build."""
    _verify_matrix(evidence, ARCHIVED_INPUTS)


def _verify_matrix(evidence, expected_inputs):
    require(set(evidence["platforms"]) == set(RUNNERS), "missing platform")
    require(expected_inputs == evidence["inputs"], "changed sources")
    for runner, result in evidence["platforms"].items():
        require(result["cycle"]["log_sha256"] == result["log_sha256"], "mixed job logs")
        require(result["candidate"]["guard"] == "kimi/guard.json", "missing Kimi registration")
        name, arch = RUNNERS[runner]
        target = name + "-" + ("x86_64" if arch == "x86_64" else "aarch64")
        require(result["candidate"]["target"] == target, "wrong target")
        folder = FINAL / runner
        require(result["candidate"] == load(folder / "candidate.json"), "mixed manifest")
        require(result["measure_sha256"] == sha(folder / "measure.jsonl"), "mixed series")
        grades = check_performance(folder, *RUNNERS[runner], result["candidate"])
        require(grades == result["p95"] and result["contract"] == 521, "inconsistent measurements")
        require(result["tests"] == dict(Kimi=9, Offline=7, Restore=5, Update=26)
                and result["path_probes"] == 4 and len(result["installed"]) == 10, "missing scenarios")
        verify_claude123.verify(result["claude"], "Linux" if name == "linux" else "Darwin", arch)
        clients(result["cycle"])
        if name == "linux":
            require("mentions" in result["cycle"], "missing explicit invocation")
        for item, digest in (("engine", result["cycle"]["rows"][1]["sha256"]),
                             ("updater", result["cycle"]["signed"]["updater_sha256"])):
            require(digest == result["claude"][item] == result["candidate"][item + "_sha256"],
                    "mixed client " + item)


def main():
    if sys.argv[1:] == ["--archive"]:
        release, restored = load(HERE / "release123.json"), load(HERE / "restore123.json")
        require(release["legacy_compat"] is False and release["reference"] == timing.REF
                and release["rust"] + sum(release["suites"].values()) == 520, "wrong reference")
        print(json.dumps({c: assess(n, a, c, r, release, restored) for n, a, c, r in TARGETS}, indent=2))
        return
    if sys.argv[1:] not in ([], ["--evidence-only"]):
        sys.exit("usage: audit123.py [--archive|--evidence-only]")
    evidence = load(FINAL / "matrix.json")
    if sys.argv[1:] == ["--evidence-only"]:
        verify_archived_matrix(evidence)
        print("Archived #123 evidence only. Current release not evaluated.")
    else:
        verify_matrix(evidence)
        local = candidate()
        pinned = [load(FINAL / "local.json")] + [p["candidate"] for p in evidence["platforms"].values()]
        require(local in pinned, "local release differs from every verified candidate")
        print(json.dumps(inventory(), indent=2, sort_keys=True))
    for runner, result in evidence["platforms"].items():
        grades = result["p95"]
        main_grades = Counter(v for k, v in grades.items() if not k.startswith("resume/"))
        print(runner, result["contract"], dict(main_grades), "resume", grades["resume/12/0"])
        require("выше порога" not in grades.values(), "confirmed performance regression")


if __name__ == "__main__":
    main()
