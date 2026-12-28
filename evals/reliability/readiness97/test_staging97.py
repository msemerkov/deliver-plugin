import os
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import staging97 as staging
from test_gate97 import Fixture
from prepare97 import git


class Staging(Fixture, unittest.TestCase):
    def setup_pair(self, pair="01"):
        self.checkout(pair, commit=False)
        self.pin = self.root.parent / "private"
        self.pin.mkdir(mode=0o700)

    def test_restart_both_pairs(self):
        for pair in ("01","02"):
            self.setup_pair(pair)
            old = git(self.root,"rev-parse","HEAD")
            pin = staging.freeze(self.root,self.pin,self.binding)
            self.assertEqual(git(self.root,"rev-parse","HEAD"),old)
            code = """
from pathlib import Path
import sys
import staging97
root, private, sha, digest = sys.argv[1:]
with staging97.restore(Path(root), Path(private), staging97.Pin(sha,digest)) as candidate:
    print(candidate.preflight(lambda: None))
"""
            result = subprocess.check_output([sys.executable,"-B","-c",code,self.root,self.pin,pin.head,pin.digest],
                                             cwd=staging.HERE,text=True)
            self.assertEqual(result.strip(),pin.head)
            self.assertEqual([p.name for p in self.pin.iterdir()],["binding.json"])

    def test_does_not_replace_pin(self):
        self.setup_pair()
        staging.freeze(self.root,self.pin,self.binding)
        with self.assertRaises(FileExistsError):
            staging.freeze(self.root,self.pin,self.binding)

    def test_mismatch_before_restore(self):
        self.setup_pair()
        pin = staging.freeze(self.root,self.pin,self.binding)
        self.state["revision"] += 1
        self.save()
        with self.assertRaises(ValueError), staging.restore(self.root,self.pin,pin):
            self.fail()

    def test_independent_repo(self):
        self.setup_pair()
        pin = staging.freeze(self.root,self.pin,self.binding)
        with staging.restore(self.root,self.pin,pin) as staged:
            self.assertFalse((staged.root/".agents").exists())
            self.assertEqual(git(staged.root,"remote"),b"")
            self.assertEqual(git(staged.root,"rev-list","--count","HEAD"),b"2\n")
            self.assertNotEqual(staged.root,self.root)
            with self.assertRaises(ValueError):
                staged.preflight(lambda:self.product.write_text("changed"))
        self.assertFalse(staged.root.exists())

    def test_staged_file_changed(self):
        self.setup_pair()
        pin = staging.freeze(self.root,self.pin,self.binding)
        with staging.restore(self.root,self.pin,pin) as staged:
            (staged.root/"checks.py").write_text("changed")
            remote = Mock()
            with self.assertRaises(ValueError):
                staged.preflight(remote)
            remote.assert_not_called()

    def test_pin_changed(self):
        self.setup_pair()
        pin = staging.freeze(self.root,self.pin,self.binding)
        with staging.restore(self.root,self.pin,pin) as staged:
            with self.assertRaises(ValueError):
                staged.preflight(lambda:(self.pin/"binding.json").write_text("{}"))
        with self.assertRaises(ValueError), staging.restore(self.root,self.pin,pin):
            self.fail()

    def test_foreign_head(self):
        self.setup_pair()
        pin = staging.freeze(self.root,self.pin,self.binding)
        with self.assertRaises(ValueError), staging.restore(self.root,self.pin,staging.Pin("0"*40,pin.digest)):
            self.fail()

    def test_before_durable_install(self):
        self.setup_pair()
        with patch.object(os,"link",side_effect=OSError("interrupted")), self.assertRaises(OSError):
            staging.freeze(self.root,self.pin,self.binding)
        self.assertEqual(list(self.pin.iterdir()),[])

    def test_unsafe_storage(self):
        self.setup_pair()
        self.pin.chmod(0o755)
        with self.assertRaises(ValueError):
            staging.freeze(self.root,self.pin,self.binding)
        with self.assertRaises(ValueError):
            staging.freeze(self.root,self.root,self.binding)

    def test_same_commit_different_state(self):
        self.setup_pair()
        saved = staging.freeze(self.root,self.pin,self.binding)
        self.state["session_id"] = "other"
        self.save()
        other = staging.gate97.capture(self.root,"01","flow",1)
        (self.pin/"binding.json").write_bytes(staging.encode(other,saved.head))
        with self.assertRaises(ValueError), staging.restore(self.root,self.pin,saved):
            self.fail()

    def test_rebuild_after_process_death(self):
        self.setup_pair("02")
        pin = staging.freeze(self.root,self.pin,self.binding)
        code = """
import os, signal, sys
from pathlib import Path
import staging97
root, private, sha, digest = sys.argv[1:]
with staging97.restore(Path(root),Path(private),staging97.Pin(sha,digest)) as candidate:
    print(candidate.root,flush=True)
    os.kill(os.getpid(),signal.SIGKILL)
"""
        import signal
        result = subprocess.run([sys.executable,"-B","-c",code,self.root,self.pin,pin.head,pin.digest],
                                cwd=staging.HERE,text=True,capture_output=True,timeout=30)
        self.assertEqual(result.returncode,-signal.SIGKILL,result.stderr)
        with staging.restore(self.root,self.pin,pin) as rebuilt:
            self.assertNotEqual(str(rebuilt.root),result.stdout.strip())
            self.assertEqual(rebuilt.preflight(lambda:None),pin.head)

    def registered(self):
        self.setup_pair()
        self.journal = self.pin.parent/"journal"
        self.journal.mkdir(mode=0o700)
        self.args = (self.root,self.pin,self.journal)
        return staging.register(*self.args,self.binding)

    def test_controller_restart(self):
        pin = self.registered()
        code = """
from pathlib import Path
import sys
import staging97
with staging97.resume(*map(Path,sys.argv[1:]),"01","flow",1) as candidate:
    print(candidate.preflight(lambda: None))
"""
        output = subprocess.check_output([sys.executable,"-B","-c",code,*self.args],
                                         cwd=staging.HERE,text=True)
        self.assertEqual(output.strip(),pin.head)

    def test_controller_record_lost_during_check(self):
        self.registered()
        with staging.resume(*self.args,"01","flow",1) as candidate:
            with self.assertRaises(ValueError):
                candidate.preflight(lambda:(self.journal/"01-light.json").unlink())

    def test_no_inferred_authority_from_pin_file(self):
        self.registered()
        (self.journal/"01-light.json").unlink()
        with self.assertRaises(ValueError), staging.resume(*self.args,"01","flow",1):
            self.fail()
        with self.assertRaises(FileExistsError):
            staging.register(*self.args,self.binding)

    def test_mixed_flow_or_storage(self):
        self.registered()
        with self.assertRaises(ValueError), staging.resume(*self.args,"01","other",1):
            self.fail()
        with self.assertRaises(ValueError):
            staging.register(self.root,self.pin,self.pin,self.binding)
