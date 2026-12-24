"""Reproduce the offline reference checks for backlog item 93."""
import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
REFERENCE = "487fdd917c477c323d9fa52f589e774f2c1fc2e0"
BASES = {
    "2.1": "f3ab8705ef2694a1fe4dd825f67d4e41b26de1de",
    "2.2": "2fa972962136bd75083b2c3429b4b8d47b785bdc",
    "2.3": "f56323f77d19df1b20f24ed37e012d7246592a4f",
}


def tasks(data):
    rows = list(csv.DictReader(io.StringIO(data.decode()), delimiter="\t"))
    if not 30 <= len(rows) <= 50:
        raise ValueError("expected 30–50 tasks")
    for key in ("id", "test"):
        if len({r[key] for r in rows}) != len(rows):
            raise ValueError("duplicate " + key)
    for row in rows:
        if (None in row or not all(row.values()) or row["base"] not in BASES
                or row["size"] not in ("S", "M", "L")
                or (row["light"] == "yes" and row["size"] != "S")):
            raise ValueError(row)
    return rows


class Results(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = set()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.add(test.id())


def main():
    data = (HERE / "tasks.tsv").read_bytes()
    rows = tasks(data)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        archive = root / "reference.tar"
        subprocess.run(["git", "archive", "--format=tar", "-o", archive, REFERENCE],
                       cwd=HERE.parents[2], check=True)
        subprocess.run(["tar", "-xf", archive], cwd=root, check=True)
        sys.path.insert(0, str(root / "tests/engine"))
        suite = unittest.defaultTestLoader.loadTestsFromNames([r["test"] for r in rows])
        result = unittest.TextTestRunner(resultclass=Results).run(suite)
        if not result.wasSuccessful() or result.passed != {r["test"] for r in rows}:
            return 1
    print(json.dumps({
        "reference": REFERENCE, "bases": BASES,
        "tasks_sha256": hashlib.sha256(data).hexdigest(),
        "offline_passed": [r["id"] for r in rows],
        "agent_runs": [],
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
