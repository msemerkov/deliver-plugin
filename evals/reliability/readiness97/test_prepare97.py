"""Offline baseline and reference checks. Never include these solutions in a pilot checkout."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare97 as pilot


def check(root, script, *args):
    return subprocess.run([sys.executable, "-ISB", script, *args], cwd=root,
                          capture_output=True, timeout=10)


def solution(root, pair):
    from model_fixture97 import solution as answer
    files = {f"deliver_engine/{mod}.py": (root/f"deliver_engine/{mod}.py").read_text()
             for mod in ("token_audit","metrics")}
    path, text, body = answer(files, pair)
    (root/f"test_{pair}.py").write_text(body)
    return root/path, text


def steps():
    text = (pilot.SOURCE / "workflow.txt").read_text()
    return ["\n".join(line[10:] for line in part.split("\n      - ",1)[0].splitlines())
            for part in text.split("        run: |\n")[1:]]


def shell(root, step, env):
    return subprocess.run(["bash","-eo","pipefail","-c",steps()[step]], cwd=root, env=env,
                          timeout=90, capture_output=True)


class Pair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "base"
        spec = pilot.manifest(self.root)
        self.assertEqual(spec, json.loads((pilot.SOURCE / "manifest.json").read_text()))
        self.assertEqual(pilot.git(self.root, "remote"), b"")
        self.base = spec["base"]

    def test_first(self):
        self.exercise("01")

    def test_second(self):
        self.exercise("02")

    def exercise(self, pair):
        root = self.root
        self.assertEqual(check(root, "checks.py").returncode, 0)
        oracle = root / "accept.py"
        oracle.write_bytes((pilot.SOURCE / "accept.py").read_bytes())
        red = check(root, oracle, pair)
        self.assertIn(b"AssertionError" if pair == "01" else b"OverflowError", red.stderr)
        path, text = solution(root, pair)
        test = f"test_{pair}.py"
        self.assertNotEqual(check(root, test).returncode, 0)
        def targeted(expected):
            files = [(str(p.relative_to(root)), p.read_bytes()) for p in
                     [*root.glob("deliver_engine/*.py"),root / test,root / "checks.py"]]
            files.append(("target.py", (pilot.SOURCE / "target.py").read_bytes()))
            if sys.platform == "darwin":
                import runner97
                self.assertEqual(runner97.run(tuple(sorted(files)), "target.py"), expected)
            else:
                target = root / "target.py"
                target.write_bytes(dict(files)["target.py"])
                self.assertEqual(check(root, target).returncode, expected)
                target.unlink()
        targeted(42)
        if __name__ == "__main__" and "--docker" in sys.argv:
            pilot.git(root, "add", "--", test)
            archive = pilot.git(root, "archive", pilot.git(root, "write-tree").decode().strip(),
                                "deliver_engine", "checks.py", test)
            (root.parent / "inputs.tar").write_bytes(archive)
            red_run = shell(root, 2, dict(os.environ, RUNNER_TEMP=str(root.parent)))
            self.assertNotEqual(red_run.returncode, 0)
            self.assertIn(b"FAILED (failures=1)", red_run.stderr)
        path.write_text(text)
        targeted(0)
        for args in [(test,), ("checks.py",), (oracle,pair)]:
            proc = check(root, *args)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        oracle.unlink()
        pilot.git(root, "add", "--", test, str(path.relative_to(root)))
        pilot.git(root, "commit", "-qm", "reference")
        import candidate97
        approved = ((str(path.relative_to(root)),text.encode()), (test,(root/test).read_bytes()))
        sha = pilot.git(root,"rev-parse","HEAD").decode().strip()
        self.assertEqual(candidate97.verify(root,pair,f"pilot97/{pair}-light",sha,approved),sha)
        env = dict(os.environ, GITHUB_REPOSITORY="fixture/pilot", HEAD_REPO="fixture/pilot",
                   DRAFT="true", GITHUB_HEAD_REF=f"pilot97/{pair}-light", BASE=self.base,
                   HEAD_SHA=pilot.git(root, "rev-parse","HEAD").decode().strip(),
                   RUNNER_TEMP=str(root.parent))
        for index in (0,1):
            proc = shell(root, index, env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotEqual(shell(root, 0, dict(env, GITHUB_HEAD_REF=f"pilot97/{pair}-full")).returncode, 0)
        self.assertNotEqual(shell(root, 1, dict(env, HEAD_SHA=self.base)).returncode, 0)
        self.assertNotEqual(shell(root, 0, dict(env, DRAFT="false")).returncode, 0)
        self.assertNotEqual(shell(root, 0, dict(env, HEAD_REPO="other/repo")).returncode, 0)
        wrong = "02" if pair == "01" else "01"
        self.assertNotEqual(shell(root, 1, dict(env, GITHUB_HEAD_REF=f"pilot97/{wrong}-light")).returncode, 0)
        if __name__ == "__main__" and "--docker" in sys.argv:
            proc = shell(root, 2, env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            print(pair, proc.stderr.decode().strip())


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
