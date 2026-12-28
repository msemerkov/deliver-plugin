"""Extract and check the native test evidence from one completed Actions job log."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import statistics

HERE = Path(__file__).resolve().parent
REFERENCE = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check_series(series):
    require(series["reference"] == REFERENCE, "wrong reference")
    rows = series["rows"]
    order = ["baseline", "rust", "control"]
    require(len(rows) == 60, "expected 20 triples")
    for pair in range(20):
        triple = rows[3 * pair : 3 * pair + 3]
        require(
            [r["variant"] for r in triple] == order[:: (-1) ** pair]
            and all(r["pair"] == pair for r in triple),
            "invalid order",
        )
    for name in order:
        times = sorted(r["ms"] for r in rows if r["variant"] == name)
        require(all(math.isfinite(x) and x > 0 for x in times), "invalid duration")
        require(
            series["ms"][name] == dict(median=statistics.median(times), p95=times[18]),
            "invalid summary",
        )
    for name in ("control", "rust"):
        for key in ("median", "p95"):
            ratio = series["ms"][name][key] / series["ms"]["baseline"][key]
            require(series["ratios"][name][key] == ratio, "invalid ratio")
    noisy = any(abs(r - 1) >= 0.05 for r in series["ratios"]["control"].values())
    require(series["noisy"] == noisy, "invalid control")


def clean(raw):
    return [
        re.sub(r"^\d{4}-\d\d-\d\dT\S+Z ", "", line)
        for line in raw.decode("utf-8-sig").splitlines()
    ]


def updater_count(lines):
    # Old archived jobs predate the three bootstrap checks.
    required = {"test_bootstrap", "test_bootstrap_bad_inputs", "test_bootstrap_no_overwrite"}
    names = {m[1] for line in lines if (m := re.fullmatch(
        r"(test_bootstrap\w*) \(__main__\.Update\.\1\) \.\.\. ok", line))}
    require(not names or names == required, "incomplete bootstrap checks")
    return 23 + len(names)


def verify_update(raw, host):
    lines = clean(raw)
    require(host in lines, "updater architecture mismatch")
    tests = {
        m[1] for line in lines
        if (m := re.fullmatch(r"(test_\w+) \(__main__\.Update\.\1\) \.\.\. ok", line))
    }
    require(len(tests) == updater_count(lines) and {
        "test_interrupted_release_move",
        "test_unrelated_move_cannot_repair_permissions",
    } <= tests, "missing updater tests")
    counts = [line for line in lines if line.startswith("Ran ")]
    require(lines.count("OK") == len(counts) == 1
            and re.fullmatch(rf"Ran {len(tests)} tests in [0-9.]+s", counts[0]),
            "updater suite failed")
    return dict(host=host, passed=len(tests), log_sha256=hashlib.sha256(raw).hexdigest())


def workflows(lines):
    expected = {"test_operator", "test_migrate"} | {
        f"test_{route}_{order}"
        for route in ("light", "spec", "contract_first", "prototype_first")
        for order in ("tests_first", "code_first")
    }
    names = [
        m[1] for line in lines
        if (m := re.fullmatch(r"(test_\w+) \(__main__\.Positive\.\1\) \.\.\. ok", line))
    ]
    require(len(names) == len(expected) and set(names) == expected, "missing release scenario")
    return sorted(names)


def verify_probes(lines):
    probe = [json.loads(line) for line in lines if line.startswith('{"profile":')]
    require(
        len(probe) == 4
        and {(p["profile"], p["sentinels"]) for p in probe}
        == {
            (name, flag)
            for name in ("junit", "python-script")
            for flag in (True, False)
        },
        "missing PATH probes",
    )
    commands = set(
        re.findall(
            r"`([a-z-]+)`",
            (HERE.parent / "maintenance108/worksheet.md")
            .read_text()
            .split("## Дополнительные")[0],
        )
    )
    require(len(commands) == 27, "wrong CLI inventory")
    commands.update("""
        chat-gate guard-main-checkout lint-spec merge-review-reports metrics
        notify-gate session-env statusline subagent-stop validate-review-json
        validate-state watch-pipeline
    """.split())
    for row in probe:
        require(row["attempts"] == [], "interpreter called")
        if row["profile"] == "junit":
            require(
                row["step"] == "gate_b" and commands <= set(row["commands"]),
                "incomplete CLI",
            )
        else:
            require(row["rejected_before_init"], "legacy profile accepted")
    return probe


def verify_release(raw, host):
    """Check the complete release job without using the legacy build."""
    lines = clean(raw)
    require(host in ("Linux x86_64", "Darwin x86_64") and host in lines, "unexpected host")
    hashes = [m[1] for line in lines if (m := re.fullmatch(
        r"([a-f0-9]{64})  engine-rs/target/release/deliver-engine", line))]
    require(len(hashes) == 1, "missing release hash")
    suites = json.loads((HERE / "native123.json").read_text())["per_platform"]["legacy_compat"]["suites_passed"]
    counts = [int(m[1]) for line in lines
              if (m := re.fullmatch(r"Ran (\d+) tests? in [0-9.]+s", line))]
    updater = updater_count(lines)
    expected = [10, 6, 3, 1, *suites.values(), updater]
    if host.startswith("Linux"):
        expected.append(2)
        for forge in ("github", "gitlab"):
            require(f"test_{forge} (__main__.Receipts.test_{forge}) ... ok" in lines, "missing receipt")
    require(counts == expected and lines.count("OK") == len(expected), f"unexpected suites {counts}")
    require(sum(line.startswith("test result: ok. 7 passed; 0 failed; 5 ignored")
                for line in lines) == 2, "wrong Rust results")
    return dict(host=host, log_sha256=hashlib.sha256(raw).hexdigest(),
                binary_sha256=hashes[0], cli_contract=6, rust=7,
                differential=sum(suites.values()), project=4, updater=updater,
                receipts=2 if host.startswith("Linux") else 0,
                installed=workflows(lines), path=verify_probes(lines))


def verify(raw, retry=None):
    lines = clean(raw)
    probe = verify_probes(lines)
    counts = [
        int(m[1])
        for line in lines
        if (m := re.fullmatch(r"Ran (\d+) tests? in [0-9.]+s", line))
    ]
    suites = json.loads((HERE / "native123.json").read_text())["per_platform"][
        "legacy_compat"
    ]["suites_passed"]
    ok = lines.count("OK")
    extra = {}
    if counts[:1] == [10]:
        extra["workflows"] = workflows(lines)
        counts.pop(0)
        ok -= 1
    if retry is not None:
        require("Darwin x86_64" in lines and lines.count("FAILED (failures=21)") == 1
                and sum("publish release: Permission denied" in line for line in lines) == 21,
                "unexpected original failure")
    require(
        counts in ([6, 21, *suites.values()], [6, updater_count(lines), *suites.values()])
        and ok == len(counts) - int(retry is not None)
        and (retry is None or counts[1] == 21),
        f"incomplete unittest suites {counts}",
    )
    require(
        sum(
            line.startswith("test result: ok. 7 passed; 0 failed; 5 ignored")
            for line in lines
        )
        == 2,
        "Rust suites",
    )
    (series,) = [
        json.loads(line) for line in lines if line.startswith('[{"reference":')
    ]
    require(len(series) == 1 + int(series[0]["noisy"]), "missing repeat")
    for sample in series:
        check_series(sample)
        require(f"{sample['host']} {sample['arch']}" in lines, "architecture mismatch")
    return dict(
        log_sha256=hashlib.sha256(raw).hexdigest(),
        cli_contract=counts[0],
        updater=counts[1] if retry is None else dict(
            original_failed=21, retry=verify_update(retry, "Darwin x86_64")
        ),
        differential=sum(counts[2:]),
        path=probe,
        next=series,
        **extra,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--intel-retry", type=Path)
    parser.add_argument("--release-host", choices=["Linux x86_64", "Darwin x86_64"])
    args = parser.parse_args()
    raw = args.log.read_bytes()
    if args.release_host:
        print(json.dumps(verify_release(raw, args.release_host), indent=2))
    else:
        print(json.dumps(verify(raw, args.intel_retry and args.intel_retry.read_bytes()), indent=2))
