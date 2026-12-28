"""Verify artifacts downloaded with gh run download. Keep compatibility and native evidence separate."""
import argparse
import hashlib
import json
from pathlib import Path
import re

import collect122

LABELS = {"linux-x86_64": "ubuntu-24.04", "darwin-arm64": "macos-26",
          "darwin-x86_64": "macos-15-intel"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_pair(folder, target, run, commit, attempt):
    doc = json.loads((folder / "pair.json").read_text())
    runner = doc["runner"]
    host = collect122.TARGETS[target]
    linux = target == "linux-x86_64"
    require(doc["target"] == target and doc["host"] == host, "host mismatch")
    require(runner["GITHUB_RUN_ID"] == run and runner["GITHUB_SHA"] == commit
            and runner["GITHUB_RUN_ATTEMPT"] == attempt, "foreign run")
    require(runner["RUNNER_ARCH"] == ("ARM64" if target.endswith("arm64") else "X64"), "architecture")
    require(doc["scope"] == ("native-container" if linux else "compatibility-only"), "scope")
    require(f"{doc['kit_sha256']}  deliver-122-{target}.tar" in
            (collect122.HERE / "native122.sha256").read_text().splitlines(), "wrong kit")
    require(len(doc["logs"]) == 2, "incomplete pair")
    for n in (1, 2):
        name = f"{target}-{n}.log"
        raw = (folder / name).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == doc["logs"][name], "log hash mismatch")
        if linux:
            require(re.fullmatch("sha256:[0-9a-f]{64}", doc["image"]), "Docker image")
            collect122.verify(target, doc["image"], f"linux-{n}", raw)
        else:
            lines = raw.decode().splitlines()
            baseline = json.loads((collect122.HERE / "results122.json").read_text())["mac"]["log"][1:]
            require(lines[0] == f"compatibility-only {host}" and
                    re.fullmatch(f"{host} uid=[1-9][0-9]*", lines[1]) and
                    lines[2:] == [*baseline, "exit=0"], "compatibility log")
    return doc


def verify(root, commit):
    meta = json.loads((root / "run.json").read_text())
    require(meta["head_sha"] == commit and meta["event"] == "push"
            and meta["head_branch"].startswith("lab/122/") and meta["conclusion"] == "success",
            "unexpected run")
    jobs = json.loads((root / "jobs.json").read_text())["jobs"]
    require(len(jobs) == 3, "missing jobs")
    run, attempt = str(meta["id"]), str(meta["run_attempt"])
    result = {}
    for target, label in LABELS.items():
        job, = [j for j in jobs if j["name"] == f"{target} (two runs)"]
        require(job["conclusion"] == "success" and job["labels"] == [label]
                and str(job["run_id"]) == run and job["head_sha"] == commit
                and str(job["run_attempt"]) == attempt, "wrong job")
        folder = root / f"evidence-{target}-{attempt}"
        result[target] = verify_pair(folder, target, run, commit, attempt)["scope"]
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("commit")
    args = cli.parse_args()
    print(json.dumps(verify(args.root, args.commit), indent=2))
