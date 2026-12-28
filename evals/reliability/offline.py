"""Run archived reliability tests with current experiment files and frozen support."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
# This revision includes the native client harness and #123 archive reader for #97.
SUPPORT = "c040edcc92287ecdc5b69946277cacbecb33a68e"
REFERENCE = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"  # deliver--v2.8.0
INPUTS = (
    "487fdd917c477c323d9fa52f589e774f2c1fc2e0",  # pilot93
    "80384a31e652f36f03aa5c36101b4ca60c9fb9cb",  # experiment93
    "69f182b8fca43fa93b1e5886800216c4c74b598e",  # phase adapter
    REFERENCE,
)
SUITES = {
    "93": ("pilot93", "experiment93"),
    "94": ("review94", "review94/control"),
    "96": ("stages96",),
    "97": ("readiness97",),
}

# Discover in a fresh interpreter for each directory. A skipped class or
# skipped subtest is not one-to-one with testsRun, so count actual successes.
RUN_SUITE = """
import unittest

class Result(unittest.TextTestResult):
    passed = 0

    def addSuccess(self, test):
        self.passed += 1
        super().addSuccess(test)

    def wasSuccessful(self):
        return self.passed > 0 and super().wasSuccessful()

suite = unittest.defaultTestLoader.discover(".")
result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
if not result.passed and not (result.errors or result.failures or result.unexpectedSuccesses):
    raise SystemExit("offline suite has no passing tests (empty or all skipped)")
if not result.wasSuccessful():
    raise SystemExit(1)
"""


def run_suite(directory, env, **options):
    return subprocess.run([sys.executable, "-IB", "-c", RUN_SUITE],
                          cwd=directory, env=env, check=True, **options)


def environment(home):
    home.mkdir()
    # Do not forward API keys, host session ids, Git overrides or CLI opt-ins.
    return dict(PATH=os.environ["PATH"], HOME=str(home), TMPDIR=str(home),
                GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
                GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1")


def prepare(repo, env):
    def git(*args, cwd=repo):
        return subprocess.check_output(["git", *args], cwd=cwd, env=env)

    repo.mkdir()
    if git("rev-parse", "--is-shallow-repository", cwd=PROJECT).strip() != b"false":
        raise RuntimeError("offline experiments need a complete Git checkout (fetch-depth: 0)")
    # A local fetch into an empty repository transfers the required ancestors,
    # without sharing refs, config, worktrees, hooks or writable object storage.
    git("init", "--quiet", "--template=")
    git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
        "--no-write-fetch-head", str(PROJECT), SUPPORT)
    for commit in INPUTS:
        git("cat-file", "-e", commit + "^{commit}")
    git("checkout", "--quiet", SUPPORT, "--", "engine-rs", "evals/portability", "evals/performance")
    git("checkout", "--quiet", REFERENCE, "--", "lib", "bin", "scripts", "tests/engine",
        "agents", "docs", "skills", "schemas", "hooks", ".claude-plugin", "evals/fixtures")

    # Overlay only this checkout's experiment files, including uncommitted changes.
    # No checkout of an older reliability tree: deleted files cannot reappear.
    files = git("ls-files", "-z", "--cached", "--others", "--exclude-standard",
                "--", ".", cwd=HERE)
    for name in filter(None, files.split(b"\0")):
        path = Path(os.fsdecode(name))
        src = HERE / path
        if not src.exists() and not src.is_symlink():
            continue
        if not src.is_file() or src.resolve() != src:
            raise ValueError(f"expected regular file in experiment tree: {path}")
        target = repo / "evals/reliability" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        shutil.copymode(src, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", action="append", choices=SUITES,
                        help="experiment number, repeatable (default: all)")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="deliver-offline-") as tmp:
        base = Path(tmp).resolve()
        repo = base / "archive"
        env = environment(base / "home")
        prepare(repo, env)
        for number in args.suite or SUITES:
            for folder in SUITES[number]:
                print(f"Running #{number} / {folder}", flush=True)
                run_suite(repo / "evals/reliability" / folder, env)


if __name__ == "__main__":
    main()
