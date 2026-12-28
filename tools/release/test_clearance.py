import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import distribute as dist


class Clearance(unittest.TestCase):
    def test_require_both_workflows(self):
        for run, perf in [(True, False), (False, True), (True, True)]:
            with patch.object(dist.ci, "check", side_effect=[(run, {}), (perf, {})]) as fetch:
                if run and perf:
                    dist.clearance("abc", 55, 66)
                    self.assertEqual(fetch.call_args_list[1].kwargs, {"performance": True})
                else:
                    with self.assertRaises(ValueError):
                        dist.clearance("abc", 55, 66)

    def test_publication_requires_exact_approval_and_unused_tag(self):
        with tempfile.TemporaryDirectory() as work, patch.object(dist.subprocess, "run") as upload, \
                patch.object(dist.subprocess, "check_output") as remote:
            folder = Path(work)
            (folder / "SHA256SUMS").write_bytes(b"list")
            tag = f"deliver--v{dist.stage.VERSION}"
            commit = "a" * 40
            approval = f"{tag}@{commit}@{dist.sha(b'list')}"
            for value in (None, "", "approve", approval[:-1], approval.upper()):
                with self.assertRaises(ValueError):
                    dist.publish(folder, commit, value)
            remote.assert_not_called()
            remote.side_effect = subprocess.CalledProcessError(1, ["gh"])
            with self.assertRaises(subprocess.CalledProcessError):
                dist.publish(folder, commit, approval)
            upload.assert_not_called()
            good = json.dumps(dict(ref="refs/tags/" + tag, object=dict(type="commit", sha=commit)))
            remote.side_effect = [good, good.replace(commit, "b" * 40)]
            with self.assertRaises(ValueError):
                dist.publish(folder, commit, approval)
            upload.assert_not_called()
            remote.side_effect = [good, good]
            dist.publish(folder, commit, approval)
            upload.assert_called_once()
            command = upload.call_args.args[0]
            self.assertEqual(command[:4], ["gh", "release", "create", tag])
            self.assertIn("--verify-tag", command)


class PinnedSources(unittest.TestCase):
    def test_hidden_worktree_change_and_alternate_git_dir(self):
        import os
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "source"
            source.mkdir()
            for root in ("agents", "docs", "scripts", "schemas", ".claude-plugin", "adapters", "skills"):
                (source / root).mkdir()
                (source / root / "example").write_text("committed")
            def git(*args):
                return subprocess.check_output(["git", "-C", source, *args])
            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                "-c", "commit.gpgSign=false", "commit", "-qm", "example")
            commit = git("rev-parse", "HEAD").decode().strip()
            (folder / "commit.txt").write_text(commit + "\n")
            git("update-index", "--assume-unchanged", "scripts/example")
            (source / "scripts/example").write_text("changed")
            with patch.object(dist.builder, "ROOT", source), patch.dict(
                    os.environ, GIT_DIR=str(folder / "other"), GIT_WORK_TREE=str(folder / "elsewhere")):
                with self.assertRaises(ValueError):
                    dist.revision(folder)
                dist.sources(folder / "snapshot", commit)
                self.assertEqual((folder / "snapshot/scripts/example").read_text(), "committed")
