"""Validate the signed real-client cycle against the original macOS arm64 contract."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def verify(result):
    if "mentions" in result:
        check_mentions(result["mentions"])
    reference = json.loads(Path(__file__).with_name("launch123.json").read_text())
    if set(result["versions"]) != set(reference["versions"]) or not all(result["versions"].values()):
        raise ValueError("missing client versions")
    first, second, last = result["rows"]
    if first["sha256"] != last["sha256"] or first["sha256"] == second["sha256"]:
        raise ValueError("wrong engine after switch")
    for d in (first["sha256"], second["sha256"], result["signed"]["updater_sha256"], result["kimi_sha256"]):
        if not re.fullmatch("[0-9a-f]{64}", d):
            raise ValueError("bad digest")
    names = set()
    for actual, expected in zip(result["rows"], reference["rows"], strict=True):
        expected["sha256"] = actual["sha256"]
        for a, e in [(actual, expected)] + [(actual["launched"][name], item)
                                           for name, item in expected["launched"].items()]:
            name = a["clients"]["codex"]["name"]
            names.add(name)
            e["clients"]["codex"]["name"] = name
        if actual != expected:
            raise ValueError("incomplete or inconsistent " + expected["phase"])
    if names != {"deliver"}:
        raise ValueError("unexpected skill name")
    reference["signed"]["updater_sha256"] = result["signed"]["updater_sha256"]
    if result["signed"] != reference["signed"]:
        raise ValueError("signature checks failed")


def extract(raw):
    marker = '{"versions":'
    line, = [line for line in raw.decode().splitlines() if marker in line]
    result = json.loads(line[line.index(marker):])
    verify(result)
    return dict(result, log_sha256=hashlib.sha256(raw).hexdigest())


def mentions(raw):
    marker = '{"linked":'
    rows = [json.loads(line[line.index(marker):]) for line in raw.decode().splitlines() if marker in line]
    return check_mentions(rows)


def check_mentions(rows):
    expected = {"control": False, "$deliver": True, "$deliver:deliver": False}
    if rows != [dict(linked=value, expanded=expected) for value in (True, False)]:
        raise ValueError("unexpected explicit skill invocation")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--linux", action="store_true", help="also require both explicit invocation probes")
    args = parser.parse_args()
    raw = args.log.read_bytes()
    result = extract(raw)
    if args.linux:
        result["mentions"] = mentions(raw)
    print(json.dumps(result, indent=2))
