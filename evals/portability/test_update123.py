"""Offline release/rollback tests. Signing keys and repositories never leave the fixture."""

import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clients123 as fixture
from seal123 import pack, encode, sign, rotation, recovery, bootstrap


def seal(payload, key, dest):
    sign(encode(payload), key, dest)


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
UPDATER = REPO / "updater-rs/target/release/deliver-update"
CURRENT = REPO / "engine-rs/target/release/deliver-engine"
PREVIOUS = Path(os.environ.get("PREVIOUS_ENGINE", CURRENT))


def keypair(path):
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", path], check=True
    )
    subprocess.run(
        [
            "openssl",
            "pkey",
            "-in",
            path,
            "-pubout",
            "-outform",
            "DER",
            "-out",
            path.with_suffix(".der"),
        ],
        check=True,
    )


def writable(tree):
    for directory, _, _ in os.walk(tree):
        Path(directory).chmod(0o700)


class Update(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.key = cls.root / "key"
        keypair(cls.key)
        keypair(cls.root / "other")
        cls.first = cls.root / "a"
        cls.second = cls.root / "b"
        seal(pack(PREVIOUS, 1), cls.key, cls.first)
        cls.payload = pack(CURRENT, 2)
        seal(cls.payload, cls.key, cls.second)
        if "PROBE123" in os.environ:
            shutil.copy2(os.environ["PROBE123"], cls.root / "suite")
        else:
            subprocess.run(
                [
                    "rustc",
                    "--edition",
                    "2021",
                    HERE / "probe123.rs",
                    "-o",
                    cls.root / "suite",
                ],
                check=True,
            )

    def cli(self, cmd, *args, error=None):
        p = subprocess.run(
            [UPDATER, cmd, self.store, *args],
            text=True,
            capture_output=True,
            env=dict(PATH="/nonexistent", HOME=str(self.root)),
            timeout=30,
        )
        if error is not None:
            self.assertEqual(p.returncode, 1, p)
            self.assertIn(error, p.stderr)
            return
        self.assertEqual(p.returncode, 0, p)
        if cmd in ("trust", "bootstrap"):
            return json.loads(p.stdout)
        return Path(p.stdout.strip()) if p.stdout else None

    def setUp(self):
        self.store = self.root / ("operator's files " + self._testMethodName)
        self.addCleanup(writable, self.store)
        self.cli("init", self.key.with_suffix(".der"))
        self.a = self.cli("install", self.first)
        self.assertEqual(self.a, self.store / "releases/1")

    def transition(self, epoch=1, first=2, reverse=False):
        a, b = self.key, self.root / "other"
        if reverse:
            a, b = b, a
        raw = rotation(a.with_suffix(".der"), b.with_suffix(".der"), epoch, first)
        files = [self.store / (str(uuid.uuid4()) + suffix) for suffix in ("a", "b")]
        for path, key in zip(files, (a, b)):
            sign(raw, key, path)
        return files

    def protect(self):
        self.rescue = self.store / "rescue"
        keypair(self.rescue)
        der = self.rescue.with_suffix(".der")
        self.cli("protect", der, fixture.sha(der))
        return der

    def proof(self, new, first, signer=None, challenge=None, epoch=None):
        state = self.cli("trust")
        body = recovery(
            challenge or state["challenge"],
            epoch or state["epoch"] + 1,
            first,
            new.with_suffix(".der"),
        )
        path = self.store / str(uuid.uuid4())
        sign(body, signer or self.rescue, path)
        return path

    def kit(self, minimum=2):
        self.rescue = self.store / "rescue"
        keypair(self.rescue)
        release = self.key.with_suffix(".der")
        rescue = self.rescue.with_suffix(".der")
        kit = self.store / "kit"
        kit.write_bytes(bootstrap(UPDATER, release, rescue, minimum))
        self.store = self.store / "new"
        self.addCleanup(writable, self.store)
        return kit, fixture.sha(kit), release, rescue

    def test_bootstrap(self):
        kit, pin, release, rescue = self.kit()
        generated = self.store.parent / "generated.kit"
        report = json.loads(subprocess.check_output([
            sys.executable, "-IB", HERE / "seal123.py", "bootstrap", UPDATER,
            release, rescue, "2", generated,
        ]))
        self.assertEqual(generated.read_bytes(), kit.read_bytes())
        self.assertEqual(report, dict(updater_sha256=fixture.sha(UPDATER), kit_sha256=pin,
                         release_sha256=fixture.sha(release), recovery_sha256=fixture.sha(rescue),
                         minimum=2))
        receipt = self.cli("bootstrap", kit, pin)
        self.assertEqual(receipt, self.cli("trust"))
        self.assertEqual(receipt, dict(epoch=0, first=2,
                         spki_sha256=fixture.sha(release), recovery_sha256=fixture.sha(rescue)))
        self.cli("install", self.first, error="stale")
        self.cli("install", self.second)
        self.cli("protect", rescue, fixture.sha(rescue), error="invalid trust")
        self.cli("rotate", *self.transition(first=3))
        self.cli("revoke", fixture.sha(release))
        self.cli("verify", error="revoked")
        new = self.store / "fresh"
        keypair(new)
        self.cli("recover", self.proof(new, 4))
        self.assertEqual(self.cli("trust")["first"], 4)
        self.assertEqual(self.cli("trust")["recovery_sha256"], fixture.sha(rescue))

    def test_bootstrap_bad_inputs(self):
        kit, pin, release, rescue = self.kit()
        raw = kit.read_bytes()
        for swapped in (bootstrap(UPDATER, rescue, release, 2),
                        bootstrap(UPDATER, release, rescue, 1)):
            kit.write_bytes(swapped)
            self.cli("bootstrap", kit, pin, error="bootstrap fingerprint")
            self.assertFalse(self.store.exists())
        for change in (raw[:-1], raw + b"x",
                       raw[:-96] + bytes(8) + raw[-88:], raw[:-44] + raw[-88:-44],
                       raw[:-44] + bytes(44), bytes(len(raw))):
            kit.write_bytes(change)
            self.cli("bootstrap", kit, pin, error="file too large" if len(change) > len(raw) else "bootstrap")
            self.cli("bootstrap", kit, fixture.sha(kit), error="deliver-update")
            self.assertFalse(self.store.exists())
        kit.write_bytes(bootstrap(self.first, release, rescue, 2))
        self.cli("bootstrap", kit, fixture.sha(kit), error="updater")
        kit.write_bytes(raw)
        self.cli("bootstrap", kit, "", error="bootstrap")
        link = kit.with_suffix(".link")
        link.symlink_to(kit)
        self.cli("bootstrap", link, pin, error="deliver-update")
        self.assertFalse(self.store.exists())
        for minimum in [0, -1, 2**64]:
            with self.assertRaises(ValueError):
                bootstrap(UPDATER, release, rescue, minimum)
        with self.assertRaises(ValueError):
            bootstrap(UPDATER, release, release, 1)

    def test_bootstrap_no_overwrite(self):
        kit, pin, _, _ = self.kit()
        self.store.mkdir()
        self.cli("bootstrap", kit, pin, error="deliver-update")
        self.assertEqual(list(self.store.iterdir()), [])
        self.store.rmdir()
        args = [UPDATER, "bootstrap", self.store, kit, pin]
        jobs = [subprocess.Popen(args, stdout=-1, stderr=-1) for _ in range(2)]
        for job in jobs:
            job.communicate(timeout=10)
        self.assertEqual(sorted(job.returncode for job in jobs), [0, 1])
        self.cli("install", self.second)
        self.cli("pin", "fixture")
        before = (self.store / "key.der").read_bytes()
        self.cli("bootstrap", kit, pin, error="deliver-update")
        self.assertEqual((self.store / "key.der").read_bytes(), before)
        self.assertEqual(self.cli("pin", "fixture"), self.cli("verify"))

    def test_revoke_recover(self):
        home = self.cli("profile", "unsafe")
        hooks = (home / ".codex/hooks.json").read_bytes()
        self.protect()
        fp = fixture.sha(self.root / "key.der")
        self.cli("revoke", fp)
        self.assertFalse((home / "plugin/bin/deliver-engine").exists())
        for args in [
            ("pin", "unsafe"),
            ("pin", "fresh"),
            ("profile", "unsafe"),
            ("resume-profile", "unsafe"),
            ("select", "1"),
            ("verify",),
            ("install", self.second),
            ("rotate", *self.transition()),
        ]:
            self.cli(*args, error="revoked")
        self.assertFalse((self.store / "pins/fresh").exists())
        old = self.cli("trust")
        self.cli("revoke", fp, error="revoked")
        new = self.root / "other"
        for proof in [
            self.proof(new, 2, self.key),
            self.proof(new, 2, new),
            self.proof(new, 2, challenge="00" * 32),
            self.proof(new, 2, epoch=3),
            self.proof(self.key, 2),
            self.proof(self.rescue, 2),
            self.proof(new, 1),
        ]:
            self.cli("recover", proof, error="")
            self.assertEqual(self.cli("trust"), old)
        proof = self.proof(new, 2)
        self.cli("recover", proof)
        self.cli("recover", proof, error="")
        self.cli("install", self.second, error="invalid signature")
        self.cli("verify", error="revoked")
        second = self.store / "safe"
        seal(self.payload, new, second)
        self.cli("install", second)
        self.cli("resume-profile", "unsafe", error="revoked")
        self.cli("select", "1", error="revoked")
        self.assertEqual((home / ".codex/hooks.json").read_bytes(), hooks)
        self.assertTrue(
            (self.cli("profile", "fresh") / "plugin/bin/deliver-engine").exists()
        )
        self.cli("revoke", fixture.sha(new.with_suffix(".der")))
        self.cli("recover", proof, error="")
        third = self.store / "third"
        keypair(third)
        self.cli("recover", self.proof(third, 3))
        self.assertEqual(self.cli("trust")["epoch"], 2)

    def test_revocation_scope(self):
        one = self.cli("profile", "one")
        self.cli("rotate", *self.transition())
        second = self.store / "second"
        seal(pack(CURRENT, 4), self.root / "other", second)
        self.cli("install", second)
        self.cli("profile", "two")
        self.cli("revoke", fixture.sha(self.root / "other.der"))
        self.assertEqual(self.cli("resume-profile", "one"), one)
        self.assertEqual(self.cli("select", "1"), self.a)
        self.cli("resume-profile", "two", error="revoked")
        self.protect()
        third = self.store / "third"
        keypair(third)
        self.cli("recover", self.proof(third, 4), error="stale")
        self.cli("recover", self.proof(third, 5))
        self.cli("revoke", fixture.sha(self.root / "key.der"))
        self.cli("select", "1", error="revoked")
        safe = self.store / "safe"
        seal(pack(CURRENT, 5), third, safe)
        self.cli("install", safe)

    def test_revoked_descendants(self):
        self.cli("rotate", *self.transition())
        self.protect()
        self.cli("revoke", fixture.sha(self.root / "key.der"))
        self.assertEqual(len(self.cli("trust")["revoked"]), 2)
        self.cli("install", self.second, error="revoked")
        self.cli("recover", self.proof(self.root / "other", 3), error="")
        # A crash after committing revocation may leave an old path in place.
        hidden = self.store / "releases/.revoked-1"
        hidden.chmod(0o700)
        hidden.rename(self.a)
        self.a.chmod(0o500)
        self.cli("trust")
        self.assertFalse(self.a.exists())
        self.assertTrue(hidden.is_dir())

    def test_independent_authority(self):
        der = self.root / "key.der"
        self.cli("protect", der, fixture.sha(der), error="")
        self.cli("protect", der, "00" * 32, error="")
        authority = self.protect()
        self.cli("protect", authority, fixture.sha(authority), error="")
        self.cli("revoke", "00" * 32, error="")
        a, b = self.store / "a", self.store / "b"
        body = rotation(der, authority, 1, 2)
        sign(body, self.key, a)
        sign(body, self.rescue, b)
        self.cli("rotate", a, b, error="")
        self.assertEqual(self.cli("verify"), self.a)

    def test_recover_legacy_chain(self):
        outgoing, incoming = self.transition()
        anchor = self.store / "key.der"
        initial = anchor.read_bytes()
        v1 = (
            b"deliver-chain-v1\0\x01"
            + initial
            + outgoing.read_bytes()[:64]
            + incoming.read_bytes()
        )
        anchor.chmod(0o600)
        anchor.write_bytes(v1)
        anchor.chmod(0o400)
        self.assertEqual(self.cli("trust")["epoch"], 1)
        self.assertEqual(self.cli("verify"), self.a)
        self.protect()
        self.cli("revoke", fixture.sha(self.root / "other.der"))
        successor = self.store / "successor"
        keypair(successor)
        self.cli("recover", self.proof(successor, 3))
        self.assertEqual(self.cli("verify"), self.a)
        next_key = self.store / "next"
        keypair(next_key)
        body = rotation(
            successor.with_suffix(".der"), next_key.with_suffix(".der"), 3, 4
        )
        pair = [self.store / "out", self.store / "in"]
        sign(body, successor, pair[0])
        sign(body, next_key, pair[1])
        self.cli("rotate", *pair)
        self.assertEqual(self.cli("trust")["epoch"], 3)
        self.assertEqual(self.cli("verify"), self.a)

    def test_recovery_replay_across_stores(self):
        der = self.protect()
        old = fixture.sha(self.root / "key.der")
        self.cli("revoke", old)
        proof = self.proof(self.root / "other", 2)
        self.store = self.root / "another"
        self.addCleanup(writable, self.store)
        self.cli("init", self.root / "key.der")
        self.cli("protect", der, fixture.sha(der))
        self.cli("revoke", old)
        self.cli("recover", proof, error="challenge")
        self.assertTrue(self.cli("trust")["blocked"])

    def test_rotation(self):
        old = self.cli("profile", "one")
        pair = self.transition()
        self.cli("rotate", *pair)
        self.cli("rotate", *pair, error="transition")
        self.cli("install", self.second, error="invalid signature")
        second = self.store / "new"
        seal(self.payload, self.root / "other", second)
        b = self.cli("install", second)
        self.cli("rotate", *self.transition(2, 3, True), error="transition")
        home = self.cli("profile", "two")
        self.assertEqual(self.cli("select", "1"), self.a)
        self.assertEqual(self.cli("resume-profile", "one"), old)
        self.assertEqual(self.cli("resume-profile", "two"), home)
        self.assertEqual(self.cli("pin", "two"), b)
        self.cli("install", second, error="stale")
        self.assertEqual(self.cli("select", "2"), b)

    def test_successive_rotations(self):
        self.cli("rotate", *self.transition())
        third = self.store / "third"
        keypair(third)
        raw = rotation(self.root / "other.der", third.with_suffix(".der"), 2, 4)
        pair = [self.store / "outgoing", self.store / "incoming"]
        for path, key in zip(pair, [self.root / "other", third]):
            sign(raw, key, path)
        self.cli("rotate", *pair)
        fourth = self.store / "fourth"
        seal(pack(CURRENT, 4), third, fourth)
        self.assertEqual(self.cli("install", fourth), self.store / "releases/4")
        self.assertEqual(self.cli("select", "1"), self.a)
        self.cli("install", fourth, error="stale")

    def test_chain_boundaries(self):
        self.cli("rotate", *self.transition())
        self.assertEqual(
            self.cli("trust"),
            dict(epoch=1, first=2, spki_sha256=fixture.sha(self.root / "other.der")),
        )
        anchor = self.store / "key.der"
        data = anchor.read_bytes()
        anchor.chmod(0o600)
        anchor.write_bytes(data[:44])
        anchor.chmod(0o400)
        self.cli("verify", error="chain")
        anchor.chmod(0o600)
        anchor.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        anchor.chmod(0o400)
        self.cli("verify", error="transition")

    def test_rotation_reject(self):
        anchor = self.store / "key.der"
        original = anchor.read_bytes()
        a, b = self.transition()
        for args in [
            (a, a),
            (b, b),
            (a, self.transition(1, 3)[1]),
            self.transition(2),
            self.transition(1, 1),
        ]:
            self.cli("rotate", *args, error="")
            self.assertEqual(anchor.read_bytes(), original)
        (self.store / ".stage-interrupted").write_bytes(b"partial")
        self.cli("rotate", *self.transition(1, 3))
        low = self.store / "low"
        seal(self.payload, self.root / "other", low)
        self.cli("install", low, error="stale")
        self.assertEqual(self.cli("verify"), self.a)
        anchor.chmod(0o600)
        anchor.write_bytes(anchor.read_bytes()[:-1])
        anchor.chmod(0o400)
        self.cli("verify", error="chain")

    def test_launch(self):
        home = self.cli("profile", "one")
        self.cli("install", self.second)
        script = self.store / "client with spaces"
        script.write_text("""#!/bin/sh
printf '%s\\n' "$HOME" "$CODEX_HOME" "$CLAUDE_CONFIG_DIR" "$XDG_CONFIG_HOME" "$CLAUDE_PLUGIN_ROOT" "$@"
exit 37
""")
        script.chmod(0o700)
        for host in ("claude", "codex", "kimi", "antigravity"):
            args = ["literal $HOME ; touch unexpected", "two words", ""]
            p = subprocess.run(
                [UPDATER, "launch", self.store, "one", host, script, "--", *args],
                env=dict(
                    HOME="/wrong",
                    CODEX_HOME="/wrong",
                    CLAUDE_CONFIG_DIR="/wrong",
                    CLAUDE_PLUGIN_ROOT="/wrong",
                    XDG_CONFIG_HOME="/wrong",
                    PATH="/nonexistent",
                ),
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(p.returncode, 37, p)
            expected = [home, home / ".codex", home / ".claude", home / ".config", ""]
            if host == "claude":
                expected += ["--plugin-dir", self.a / "plugin"]
            self.assertEqual(p.stdout.splitlines(), list(map(str, expected)) + args)
        self.assertEqual(self.cli("pin", "one"), self.a)

    def test_launch_reject(self):
        self.cli("launch", "missing", "codex", "/bin/echo", "--", error="")
        self.assertFalse((self.store / "pins/missing").exists())
        home = self.cli("profile", "one")
        for host, cmd, args in [
            ("bad", "/bin/echo", ["--"]),
            ("kimi", "echo", ["--"]),
            ("claude", "/bin/echo", ["--", "--plugin-dir=/wrong"]),
            ("codex", "/bin/echo", []),
        ]:
            self.cli("launch", "one", host, cmd, *args, error="")
        hooks = home / ".codex/hooks.json"
        hooks.chmod(0o600)
        self.cli("launch", "one", "codex", "/bin/echo", "--", error="profile")
        hooks.chmod(0o400)
        self.cli("revoke", fixture.sha(self.root / "key.der"))
        self.cli("launch", "one", "kimi", "/bin/echo", "--", error="revoked")

    def test_launch_does_not_hold_lock(self):
        home = self.cli("profile", "one")
        with subprocess.Popen(
            [
                UPDATER,
                "launch",
                self.store,
                "one",
                "codex",
                "/bin/sh",
                "--",
                "-c",
                'echo ready; read line; echo "$HOME"',
            ],
            text=True,
            stdin=-1,
            stdout=-1,
        ) as child:
            try:
                self.assertEqual(child.stdout.readline(), "ready\n")
                self.cli("install", self.second)
                self.cli("select", "1")
                self.assertIsNone(child.poll())
                self.assertEqual(
                    child.communicate("done\n", timeout=10)[0].strip(), str(home)
                )
            finally:
                if child.poll() is None:
                    child.kill()

    def test_profile(self):
        self.cli("resume-profile", "one", error="")
        self.assertFalse((self.store / "pins/one").exists())
        home = self.cli("profile", "one")
        conf = home / ".codex/config.toml"
        conf.write_text("# operator settings")
        self.cli("install", self.second)
        self.assertEqual(self.cli("profile", "one"), home)
        self.assertEqual(conf.read_text(), "# operator settings")
        for link, target in [
            (".codex/skills", "codex/skills"),
            (".kimi-code/skills", "kimi/skills"),
            (".gemini/config/plugins/deliver", "antigravity"),
            ("plugin", "plugin"),
        ]:
            self.assertEqual((home / link).resolve(), self.a / target)
        hooks = home / ".codex/hooks.json"
        hooks.chmod(0o600)
        hooks.write_text("changed")
        self.cli("resume-profile", "one", error="profile")
        self.assertEqual(hooks.read_text(), "changed")
        self.cli("profile", "../bad", error="invalid pin")
        home2 = self.cli("profile", "two")
        link = home2 / ".codex/skills"
        link.unlink()
        link.symlink_to(self.a / "codex/skills")
        self.cli("profile", "two", error="profile")

    def test_interrupted_profile(self):
        self.cli("pin", "one")
        self.cli("install", self.second)
        home = self.cli("profile", "one")
        self.assertEqual((home / "plugin").resolve(), self.a / "plugin")
        (self.store / "pins/one").unlink()
        self.cli("profile", "one", error="")
        self.assertFalse((self.store / "pins/one").exists())
        outside = self.store / "outside"
        outside.mkdir(mode=0o700)
        (home.parent / "two").symlink_to(outside)
        self.cli("pin", "two")
        self.cli("profile", "two", error="unsafe directory")
        self.assertFalse(list(outside.iterdir()))

    def test_signature_and_format(self):
        bad = self.root / "bad"
        raw = self.second.read_bytes()
        for data in [
            b"",
            raw[:63],
            bytes([raw[0] ^ 1]) + raw[1:],
            raw[:-1] + b"!",
            raw + b" ",
        ]:
            bad.write_bytes(data)
            self.cli(
                "install",
                bad,
                error="truncated" if len(data) < 64 else "invalid signature",
            )
        self.cli("init", self.root / "other.der", error="exists")
        for i, (payload, key, reason) in enumerate(
            [
                (self.payload, self.root / "other", "invalid signature"),
                (dict(self.payload, target="other"), self.key, "wrong format"),
                # A valid signature over a renumbered package must not reuse Claude's cache.
                (dict(self.payload, sequence=3), self.key, "invalid Deliver version or sequence"),
                (
                    dict(
                        self.payload,
                        files={
                            **self.payload["files"],
                            "plugin/../../outside.md": "YQ==",
                        },
                    ),
                    self.key,
                    "unsafe file name",
                ),
                (
                    dict(
                        self.payload,
                        files={
                            **self.payload["files"],
                            "antigravity/bin/payload.md": "YQ==",
                        },
                    ),
                    self.key,
                    "used as directory",
                ),
                (dict(self.payload, files={}), self.key, "missing"),
            ]
        ):
            file = self.root / f"attack{i}"
            seal(payload, key, file)
            self.cli("install", file, error=reason)
        self.assertEqual(self.cli("verify"), self.a)
        self.assertEqual(list((self.store / "releases").iterdir()), [self.a])

    def test_reverify_rollback(self):
        b = self.cli("install", self.second)
        for name in [
            "plugin/bin/deliver-engine",
            "plugin/hooks/hooks.json",
            "codex/skills/deliver/SKILL.md",
            "signed.bundle",
        ]:
            file = self.a / name
            original = file.read_bytes()
            mode = file.stat().st_mode & 0o777
            for data in [original[:-1] + bytes([original[-1] ^ 1]), original]:
                file.chmod(0o600)
                file.write_bytes(data)
                file.chmod(mode)
                if data != original:
                    self.cli(
                        "select",
                        "1",
                        error="signature" if name == "signed.bundle" else "modified",
                    )
                    self.assertEqual(self.cli("verify"), b)
        folder = self.a / "antigravity"
        folder.chmod(0o700)
        link = folder / "bin"
        link.unlink()
        link.symlink_to("/tmp")
        folder.chmod(0o500)
        self.cli("select", "1", error="modified")
        folder.chmod(0o700)
        link.unlink()
        link.symlink_to("../plugin/bin")
        (folder / "extra").touch()
        folder.chmod(0o500)
        self.cli("select", "1", error="unexpected file")
        self.assertEqual(self.cli("verify"), b)

    def test_interrupted_release_move(self):
        # The directory rename completed but the owner write bit is still set.
        def interrupt(directory, number):
            meta = directory.stat()
            marker = self.store / ".moving"
            marker.write_text(f"{number}:{meta.st_ino}")
            marker.chmod(0o400)
            directory.chmod(0o700)
            return marker

        b = self.cli("install", self.second)
        self.cli("select", "1")
        marker = interrupt(b, 2)
        self.assertEqual(self.cli("verify"), self.a)
        self.assertFalse(marker.exists())
        self.assertEqual(b.stat().st_mode & 0o777, 0o500)
        self.assertEqual(self.cli("select", "2"), b)
        self.cli("revoke", fixture.sha(self.root / "key.der"))
        hidden = self.store / "releases/.revoked-2"
        marker = interrupt(hidden, 2)
        self.cli("verify", error="revoked")
        self.assertFalse(marker.exists())
        self.assertEqual(hidden.stat().st_mode & 0o777, 0o500)

    def test_unrelated_move_cannot_repair_permissions(self):
        marker = self.store / ".moving"
        marker.write_text("1:0")
        marker.chmod(0o400)
        self.a.chmod(0o700)
        self.cli("verify", error="")
        self.assertEqual(self.a.stat().st_mode & 0o777, 0o700)

    def test_recovery_before_activation(self):
        # A committed release exists, but the last pointer rename did not persist.
        b = self.cli("install", self.second)
        current = self.store / "current"
        (self.store / "old").symlink_to("releases/1")
        os.replace(self.store / "old", current)
        self.assertEqual(self.cli("verify"), self.a)
        self.cli("install", self.second, error="stale")
        self.assertEqual(self.cli("select", "2"), b)
        self.assertEqual(self.cli("verify"), b)
        # A modified active installation must not prevent a verified rollback.
        binary = b / "plugin/bin/deliver-engine"
        binary.chmod(0o700)
        self.cli("verify", error="modified")
        self.cli("pin", "new", error="modified")
        self.assertFalse((self.store / "pins/new").exists())
        self.assertEqual(self.cli("select", "1"), self.a)
        self.assertTrue(b.is_dir())

    def test_trust_and_links(self):
        key = self.store / "key.der"
        key.chmod(0o600)
        self.cli("verify", error="unsafe trust anchor")
        key.chmod(0o400)
        self.assertEqual(self.cli("verify"), self.a)
        link = self.store / "outside"
        link.symlink_to(self.second)
        self.cli("install", link, error="")
        self.assertEqual(self.cli("verify"), self.a)
        pin = self.store / "pins/unsafe"
        pin.symlink_to("../../other")
        self.cli("pin", "unsafe", error="")
        self.assertEqual(self.cli("verify"), self.a)

    def test_lock_and_replay(self):
        fd = os.open(self.store, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.cli("install", self.second, error="busy")
        finally:
            os.close(fd)
        self.cli("pin", "../x", error="invalid pin")
        self.cli("select", "9", error="No such file")
        self.cli("install", self.first, error="stale")
        self.assertEqual(self.cli("verify"), self.a)
        # Simulate interruption before publishing a version, then before pointer rename.
        (self.store / "releases/.stage-abandoned").mkdir()
        b = self.cli("install", self.second)
        (self.store / ".stage-pointer").symlink_to("releases/1")
        self.assertEqual(self.cli("verify"), b)
        self.assertEqual(self.cli("select", "1"), self.a)
        self.cli("install", self.second, error="stale")
        self.assertEqual(self.cli("select", "2"), b)
        self.assertEqual(self.cli("verify"), b)

    def test_live_green(self):
        host = fixture.host
        host.root = self.root
        host.repo = self.root / "main"
        host.repo.mkdir()
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "git").symlink_to(shutil.which("git"))

        def run(*cmd, **extra):
            return subprocess.Popen(
                cmd,
                cwd=host.repo,
                text=True,
                stdin=-1,
                stdout=-1,
                stderr=-1,
                env=dict(
                    HOME=str(self.root),
                    PATH=str(tools),
                    GIT_CONFIG_NOSYSTEM="1",
                    GIT_ALLOW_PROTOCOL="file",
                    GIT_TERMINAL_PROMPT="0",
                    **extra,
                ),
            )

        with patch.object(host, "run", run):
            host.command("git", "init", "-qb", "main")
            (host.repo / "product").write_text("initial")
            (host.repo / ".gitignore").write_text(".agents/\n")
            host.command("git", "add", ".")
            host.command(
                "git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "-qm",
                "seed",
            )
            active = self.store / "current"
            flows = []
            pair = self.transition()
            successor = self.store / "successor"
            seal(self.payload, self.root / "other", successor)
            for name, digest, op, arg, target in [
                ("one", fixture.sha(CURRENT), "install", successor, "2"),
                ("two", fixture.sha(PREVIOUS), "select", "1", "1"),
            ]:
                profile = self.cli("profile", name)
                release = self.cli("pin", name)
                engine = release / "plugin/bin/deliver-engine"
                hook = json.loads((release / "codex/hooks.json").read_bytes())["hooks"][
                    "UserPromptSubmit"
                ][0]["hooks"][0]
                self.assertEqual(
                    shlex.split(hook["command"]), [str(engine), "chat-gate", "codex"]
                )
                self.assertTrue(
                    json.loads(
                        host.command(
                            engine,
                            "doctor",
                            CLAUDE_PLUGIN_ROOT=str(release / "plugin"),
                            DELIVER_SESSION_ID="fixture",
                        )
                    )["client_ready"]
                )
                flows.append(fixture.Flow(release, name, str(uuid.uuid4()), "claude"))

                def activate():
                    if op == "install":
                        self.cli("rotate", *pair)
                    self.assertEqual(
                        self.cli(op, arg), self.store / "releases" / target
                    )
                    self.assertEqual(self.cli("pin", name), release)
                    self.assertEqual(self.cli("resume-profile", name), profile)

                steps = fixture.switch(active, None, flows, digest, activate=activate)
                self.assertEqual(steps, ["gate_b"] * (len(flows) - 1) + ["review"])
                flows[-1].review()
            self.assertEqual([f.resume() for f in flows], ["gate_b", "gate_b"])
            self.assertEqual(self.cli("pin", "one"), self.a)
            self.assertEqual(self.cli("pin", "two"), self.store / "releases/2")
            self.assertEqual(self.cli("verify"), self.a)
            self.assertFalse(host.command("git", "status", "--porcelain"))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    unittest.main(verbosity=2)
