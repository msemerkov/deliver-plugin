"""Cold restore rehearsal. All paths, keys, profiles and worktrees are disposable."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clients123 as fixture
import test_update123 as update
from seal123 import bootstrap, pack, recovery, rotation, sign


class Restore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        source = cls.root / "source"
        source.mkdir()
        if "PROBE123" in os.environ:
            shutil.copy2(os.environ["PROBE123"], cls.root / "suite")
        else:
            subprocess.run(["rustc", "--edition", "2021", update.HERE / "probe123.rs",
                            "-o", cls.root / "suite"], check=True)
        with tempfile.TemporaryDirectory() as keys:
            a, b, rescue = [Path(keys) / name for name in ("a", "b", "rescue")]
            for key in (a, b, rescue):
                update.keypair(key)
            public, successor, recovery = [key.with_suffix(".der") for key in (a, b, rescue)]
            shutil.copy2(update.UPDATER, source / "deliver-update")
            (source / "bootstrap.kit").write_bytes(bootstrap(update.UPDATER, public, recovery, 1))
            proof = rotation(public, successor, 1, 2)
            sign(proof, a, source / "old.sig")
            sign(proof, b, source / "new.sig")
            update.seal(pack(update.PREVIOUS, 1), a, source / "one.bundle")
            payload = pack(update.CURRENT, 2)
            update.seal(payload, b, source / "two.bundle")
            # A different valid release with the same sequence must not be substituted.
            update.seal(dict(payload, files={**payload["files"], "plugin/extra.md": "YQ=="}),
                        b, cls.root / "other.bundle")
            cls.revoked = fixture.sha(public)
            backup = tempfile.TemporaryDirectory()
            cls.addClassCleanup(backup.cleanup)
            cls.backup = Path(backup.name) / "offline-rescue"
            shutil.copy2(rescue, cls.backup)
            # A separately approved post-incident lineage has no dependency on A or B.
            fresh = Path(keys) / "fresh"
            update.keypair(fresh)
            shutil.copy2(fresh.with_suffix(".der"), cls.root / "fresh.der")
            (cls.root / "fresh.kit").write_bytes(
                bootstrap(update.UPDATER, fresh.with_suffix(".der"), recovery, 3))
            update.seal(pack(update.CURRENT, 3), fresh, cls.root / "fresh.bundle")
        cls.inventory = {p.name: fixture.sha(p) for p in source.iterdir()}

    def setUp(self):
        self.base = self.root / self._testMethodName
        self.base.mkdir()
        self.addCleanup(update.writable, self.base)
        self.media = shutil.copytree(self.root / "source", self.base / "media")
        self.store = self.base / "offline store"

    def preflight(self):
        actual = {}
        for file in self.media.iterdir():
            if file.is_symlink() or not file.is_file():
                raise ValueError("unexpected media entry")
            actual[file.name] = fixture.sha(file)
        if actual != self.inventory:
            raise ValueError("inventory mismatch")

    def cli(self, op, *args, error=None):
        p = subprocess.run([self.media / "deliver-update", op, self.store, *args],
                           env={"HOME": str(self.base), "PATH": "/nonexistent"},
                           cwd=self.base, text=True, capture_output=True, timeout=30)
        if error is not None:
            self.assertEqual(p.returncode, 1, p)
            self.assertIn(error, p.stderr)
            return
        self.assertEqual(p.returncode, 0, p)
        if op in ("bootstrap", "trust"):
            return json.loads(p.stdout)
        return Path(p.stdout.strip()) if p.stdout else None

    def begin(self):
        self.preflight()
        self.cli("bootstrap", self.media / "bootstrap.kit", self.inventory["bootstrap.kit"])
        self.cli("install", self.media / "one.bundle")
        self.cli("profile", "one")
        self.cli("rotate", self.media / "old.sig", self.media / "new.sig")

    def finish(self):
        self.cli("install", self.media / "two.bundle")
        self.cli("profile", "two")
        self.cli("select", "1")
        self.assertEqual(self.cli("verify"), self.store / "releases/1")
        for name, seq in (("one", "1"), ("two", "2")):
            release = self.store / "releases" / seq
            self.assertEqual(self.cli("pin", name), release)
            home = self.cli("resume-profile", name)
            self.assertEqual((home / "plugin").resolve(), release / "plugin")
            self.assertEqual(fixture.sha(release / "signed.bundle"), self.inventory[name + ".bundle"])
            self.assertEqual((home / ".codex/hooks.json").read_bytes(),
                             (release / "codex/hooks.json").read_bytes())

    def test_loss_before_green(self):
        self.begin()
        self.finish()
        def registrations():
            return [(self.cli("resume-profile", name) / ".kimi-code/config.toml").read_bytes()
                    for name in ("one", "two")]

        before_hooks = registrations()
        self.assertNotEqual(*before_hooks)
        journal = (self.store / "key.der").read_bytes()
        repo = self.base / "repo"
        repo.mkdir()
        host = fixture.host

        def run(*cmd, **env):
            return subprocess.Popen(cmd, cwd=host.repo, stdin=-1, stdout=-1, stderr=-1,
                                    text=True, env=dict(HOME=str(self.base), PATH=str(tools),
                                    GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1", **env))

        tools = self.base / "tools"
        tools.mkdir()
        (tools / "git").symlink_to(shutil.which("git"))
        shutil.copy2(self.root / "suite", self.base / "suite")
        with patch.object(host, "run", run), patch.object(host, "repo", repo, create=True), \
                patch.object(host, "root", self.base, create=True):
            host.command("git", "init", "-qb", "main")
            (repo / "product").write_text("initial")
            (repo / ".gitignore").write_text(".agents/\n")
            host.command("git", "add", ".")
            host.command("git", "-c", "user.name=Fixture", "-c", "user.email=t@example.invalid",
                         "commit", "-qm", "seed")
            flow = fixture.Flow(self.cli("pin", "two"), "two", str(uuid.uuid4()), "claude")
            before, state = flow.files(), flow.state()
            update.writable(self.store)
            shutil.rmtree(self.store)
            self.begin()
            self.finish()
            self.assertEqual((self.store / "key.der").read_bytes(), journal)
            self.assertEqual(registrations(), before_hooks)
            self.assertEqual(flow.resume(), "green")
            self.assertEqual(flow.files(), before)
            event = flow.event("green")
            flow.call(*event)
            after = flow.state()
            self.assertEqual(after["revision"], state["revision"] + 1)
            self.assertEqual(after["journal"][:-1], state["journal"])
            saved = flow.path.read_bytes()
            self.assertTrue(flow.call(*event)["duplicate"])
            self.assertEqual(flow.path.read_bytes(), saved)
            flow.review()
            self.assertEqual(flow.resume(), "gate_b")

    def test_incomplete_or_substituted_media(self):
        for name in self.inventory:
            with self.subTest(name=name):
                path = self.media / name
                path.unlink()
                with self.assertRaises(ValueError):
                    self.preflight()
                path.symlink_to(self.root / "source" / name)
                with self.assertRaises(ValueError):
                    self.preflight()
                path.unlink()
                path.write_bytes(b"damaged")
                with self.assertRaises(ValueError):
                    self.preflight()
                shutil.copy2(self.root / "source" / name, path)
        # Prove the substitute actually passes the ordinary signature check.
        target = self.store
        self.store = self.base / "substitution-control"
        self.begin()
        self.cli("install", self.root / "other.bundle")
        self.assertEqual(self.cli("verify"), self.store / "releases/2")
        self.store = target
        shutil.copy2(self.root / "other.bundle", self.media / "two.bundle")
        with self.assertRaises(ValueError):
            self.begin()
        self.assertFalse(self.store.exists())

    def test_wrong_or_missing_binding(self):
        self.begin()
        self.finish()
        profile = self.cli("resume-profile", "two")
        registration = profile / ".codex/hooks.json"
        original = registration.read_bytes()
        pin = self.store / "pins/two"
        pin.unlink()
        self.cli("resume-profile", "two", error="deliver-update")
        self.assertFalse(pin.is_symlink())
        pin.symlink_to("../releases/1")
        self.cli("resume-profile", "two", error="profile link mismatch")
        self.assertEqual(registration.read_bytes(), original)
        pin.unlink()
        pin.symlink_to("../releases/2")
        self.assertEqual(self.cli("resume-profile", "two"), profile)

    def test_interrupted_after_rotation(self):
        self.begin()
        snapshot = self.cli("trust")
        self.cli("bootstrap", self.media / "bootstrap.kit", self.inventory["bootstrap.kit"],
                 error="deliver-update")
        self.assertEqual(self.cli("trust"), snapshot)
        self.cli("install", self.media / "one.bundle", error="signature")
        self.assertEqual(self.cli("verify"), self.store / "releases/1")
        self.preflight()
        self.finish()
        self.cli("install", self.media / "two.bundle", error="stale")

    def test_detached_recovery_after_loss_of_original_signers(self):
        self.begin()
        self.finish()
        self.cli("revoke", self.revoked)
        state = self.cli("trust")
        payload = recovery(state["challenge"], state["epoch"] + 1, 3,
                           self.root / "fresh.der")
        with tempfile.TemporaryDirectory() as offline:
            signer = Path(offline) / "restored"
            shutil.copy2(self.backup, signer)
            sign(payload, signer, self.base / "proof")
        self.assertFalse(signer.exists())
        self.preflight()
        self.cli("recover", self.base / "proof")
        self.cli("recover", self.base / "proof", error="deliver-update")
        trust = self.cli("trust")
        self.assertEqual(trust["epoch"], state["epoch"] + 1)
        self.assertEqual(trust["recovery_sha256"], state["recovery_sha256"])
        self.assertEqual(trust["spki_sha256"], fixture.sha(self.root / "fresh.der"))
        self.cli("resume-profile", "two", error="revoked")
        self.cli("install", self.media / "two.bundle", error="signature")
        self.cli("install", self.root / "fresh.bundle")
        self.assertEqual(self.cli("verify"), self.store / "releases/3")

    def test_revoked_media(self):
        self.begin()
        self.finish()
        self.cli("revoke", self.revoked)
        self.cli("verify", error="revoked")
        self.cli("bootstrap", self.media / "bootstrap.kit", self.inventory["bootstrap.kit"],
                 error="deliver-update")
        self.cli("resume-profile", "two", error="revoked")
        self.store = self.base / "clean"
        kit = self.root / "fresh.kit"
        self.cli("bootstrap", self.media / "bootstrap.kit", fixture.sha(kit), error="fingerprint")
        self.assertFalse(self.store.exists())
        self.cli("bootstrap", kit, fixture.sha(kit))
        for name in ("one.bundle", "two.bundle"):
            self.cli("install", self.media / name, error="signature")
        self.assertFalse((self.store / "current").exists())
        self.cli("install", self.root / "fresh.bundle")
        self.assertEqual(self.cli("verify"), self.store / "releases/3")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    unittest.main(verbosity=2)
