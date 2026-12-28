"""Offline release assembly and audit with ephemeral keys and inert package bytes."""
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_build import binaries
import distribute as dist

COMMIT = "e" * 40
SEQUENCE = 17


def keypair(key):
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", key], check=True)
    subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER",
                    "-out", key.with_suffix(".der")], check=True)


def fixtures(build, public, rescue, sequence):
    for target in dist.TARGETS:
        updater = ("inert updater " + target).encode()
        kit = public.read_bytes() + rescue.read_bytes() + updater
        payload = dist.seal.encode(dict(target=target, sequence=sequence,
                                        engine="inert engine " + target))
        yield target, payload, {"deliver": updater, "deliver-update": updater,
                                "bootstrap.kit": kit, "install.sh": b"inert installer"}


class Provenance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.build = self.root / "unsigned"
        self.build.mkdir()
        (self.build / "commit.txt").write_text(COMMIT + "\n")
        for target in dist.TARGETS:
            dest = self.build / target
            dest.mkdir()
            for name, data in binaries(target).items():
                path = dest / name
                path.write_bytes(data)
                path.chmod(0o755)
        self.engine = self.build / "linux-aarch64/deliver-engine"
        self.update = self.engine.with_name("deliver-update")
        self.pin = self.write_manifest()

    def write_manifest(self):
        files = {path.relative_to(self.build).as_posix(): dist.sha(path.read_bytes())
                 for path in self.build.glob("*/deliver-*")}
        raw = dist.seal.encode({"commit": COMMIT, "files": files})
        (self.build / "manifest.json").write_bytes(raw)
        return dist.sha(raw)

    def test_verify_before_use_and_reject_wrong_commit_or_pin(self):
        dist.verify_build(self.build, COMMIT, self.pin)
        with self.assertRaises(ValueError):
            dist.verify_build(self.build, "b" * 40, self.pin)
        with self.assertRaises(ValueError):
            dist.verify_build(self.build, COMMIT, "f" * 64)

    def test_same_target_different_role_even_with_rewritten_manifest(self):
        engine, updater = self.engine.read_bytes(), self.update.read_bytes()
        self.engine.write_bytes(updater)
        self.update.write_bytes(engine)
        with self.assertRaises(ValueError):
            dist.verify_build(self.build, COMMIT, self.pin)
        self.assertNotEqual(self.write_manifest(), self.pin)
        with self.assertRaises(ValueError):
            dist.verify_build(self.build, COMMIT, self.pin)

    def test_bad_pin_blocks_assembly_and_verification_before_staging(self):
        opts = ["--build", str(self.build), "--out", str(self.root / "signed"),
                "--public", "public", "--rescue", "rescue", "--sequence", "17",
                "--manifest-sha256", "0" * 64]
        for action in (["assemble", "--key", "dummy"], ["verify"]):
            with patch.object(dist, "revision", return_value=COMMIT), \
                    patch.object(dist, "contents") as stage, \
                    patch.object(sys, "argv", ["distribute", *action, *opts]):
                with self.assertRaises(ValueError):
                    dist.main()
                stage.assert_not_called()
        self.assertFalse((self.root / "signed").exists())

    def test_cli_stages_only_the_verified_private_snapshot(self):
        opts = ["distribute", "verify", "--build", str(self.build), "--out", "unused",
                "--public", "public", "--rescue", "rescue", "--sequence", "17",
                "--manifest-sha256", self.pin]
        original = self.engine.read_bytes()

        def verify_snapshot(snapshot, *_):
            self.assertNotEqual(snapshot, self.build)
            self.engine.write_bytes(b"replaced after verification")
            self.assertEqual((snapshot / self.engine.relative_to(self.build)).read_bytes(), original)
            self.assertTrue((snapshot / "macos-aarch64/deliver-engine").stat().st_mode & 0o100)
            raise RuntimeError("verified snapshot")

        with patch.object(dist, "revision", return_value=COMMIT), \
                patch.object(dist, "audit", side_effect=verify_snapshot) as audit, \
                patch.object(sys, "argv", opts):
            with self.assertRaisesRegex(RuntimeError, "verified snapshot"):
                dist.main()
            self.assertFalse(audit.call_args.args[0].exists())

    def test_identical_bytes_through_symlink_rejected(self):
        for path in (self.engine, self.update.parent, self.build / "manifest.json"):
            copy = self.root / path.name
            path.rename(copy)
            path.symlink_to(copy)
            with self.assertRaises(ValueError):
                dist.verify_build(self.build, COMMIT, self.pin)
            path.unlink()
            copy.rename(path)


class Distribution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.build = self.root / "build"
        self.out = self.root / "signed"
        self.key = self.root / "sign"
        self.other = self.root / "other"
        keypair(self.key)
        keypair(self.other)
        self.public = self.key.with_suffix(".der")
        self.rescue = self.other.with_suffix(".der")
        self.args = (self.build, self.out, self.public, self.rescue, SEQUENCE)
        for mock in (patch.object(dist, "revision", return_value=COMMIT),
                     patch.object(dist, "contents", side_effect=fixtures)):
            mock.start()
            self.addCleanup(mock.stop)

    def assemble(self):
        dist.assemble(*self.args, self.key)

    def resign_inventory(self):
        sums = dist.checksums(self.out)
        (self.out / "SHA256SUMS").write_bytes(sums)
        with tempfile.TemporaryDirectory() as work:
            signed = Path(work) / "sums"
            dist.seal.sign(sums, self.key, signed)
            (self.out / "SHA256SUMS.sig").write_bytes(signed.read_bytes()[:64])

    def test_round_trip_target_binding_and_detached_signature(self):
        self.assemble()
        self.assertEqual(dist.audit(*self.args), COMMIT)
        self.assertEqual(len(list(self.out.iterdir())), 9)
        self.assertEqual((self.out / "SHA256SUMS.sig").stat().st_size, 64)
        index = (self.out / "update.index").read_bytes()[64:]
        self.assertTrue(index.startswith(dist.DOMAIN))
        doc = json.loads(index[len(dist.DOMAIN):])
        self.assertEqual(doc["sequence"], SEQUENCE)
        self.assertEqual(doc["version"], dist.stage.VERSION)
        self.assertEqual(set(doc["bundles"]), set(dist.TARGETS))
        for target in dist.TARGETS:
            with tarfile.open(self.out / dist.archive(target)) as tar:
                bundle = tar.extractfile("release.bundle").read()
                self.assertEqual(doc["bundles"][target], dist.sha(bundle))
                self.assertEqual(json.loads(bundle[64:])["target"], target)
                self.assertEqual(tar.getmember("deliver").mode, 0o755)
                self.assertEqual(tar.getmember("bootstrap.kit").mode, 0o644)
        with self.assertRaises(FileExistsError):
            self.assemble()
        self.assertEqual(dist.audit(*self.args), COMMIT)

    def test_failed_assembly_does_not_leave_partial_release(self):
        before = set(self.root.iterdir())
        with self.assertRaises(subprocess.CalledProcessError):
            dist.assemble(*self.args, self.other)
        self.assertEqual(set(self.root.iterdir()), before)
        with patch.object(dist, "write_archive", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.assemble()
        self.assertEqual(set(self.root.iterdir()), before)

    def test_reject_inventory_and_link_to_identical_bytes(self):
        self.assemble()
        link = self.root / "alias"
        link.symlink_to(self.out)
        with self.assertRaises(ValueError):
            dist.audit(self.build, link, *self.args[2:])
        extra = self.out / "unexpected"
        extra.write_bytes(b"")
        with self.assertRaises(ValueError):
            dist.audit(*self.args)
        extra.unlink()
        item = self.out / "release.der"
        item.unlink()
        with self.assertRaises(ValueError):
            dist.audit(*self.args)
        item.symlink_to(self.public)
        with self.assertRaises(ValueError):
            dist.audit(*self.args)

    def test_reject_changed_commit_sequence_and_recovery_key(self):
        self.assemble()
        with patch.object(dist, "revision", return_value="a" * 40):
            with self.assertRaises(ValueError):
                dist.audit(*self.args)
        for rescue, sequence in [(self.rescue, SEQUENCE + 1), (self.public, SEQUENCE)]:
            with self.assertRaises(ValueError):
                dist.audit(self.build, self.out, self.public, rescue, sequence)

    def test_reject_checksums_or_signature_changed(self):
        self.assemble()
        for name, error in [("SHA256SUMS", ValueError),
                            ("SHA256SUMS.sig", subprocess.CalledProcessError)]:
            path = self.out / name
            original = path.read_bytes()
            path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
            with self.assertRaises(error):
                dist.audit(*self.args)
            path.write_bytes(original)

    def test_reject_swapped_archives_even_with_signed_inventory(self):
        self.assemble()
        a, b = [self.out / dist.archive(t) for t in dist.TARGETS[:2]]
        a.write_bytes(b.read_bytes())
        self.resign_inventory()
        with self.assertRaises(ValueError):
            dist.audit(*self.args)

    def test_reject_wrong_or_mis_signed_index_even_with_signed_inventory(self):
        self.assemble()
        index = self.out / "update.index"
        raw = index.read_bytes()[64:]
        for data, key, error in [(raw, self.other, subprocess.CalledProcessError),
                                 (raw + b" ", self.key, ValueError)]:
            index.unlink()
            dist.seal.sign(data, key, index)
            self.resign_inventory()
            with self.assertRaises(error):
                dist.audit(*self.args)

    def test_reject_missing_extra_or_corrupt_archive_members(self):
        self.assemble()
        path = self.out / dist.archive(dist.TARGETS[0])
        with tarfile.open(path) as tar:
            files = {m.name: tar.extractfile(m).read() for m in tar}
        signed = files["release.bundle"]
        for change, error in [({"install.sh": b"changed"}, ValueError),
                              ({"extra": b"x"}, ValueError),
                              ({"deliver": None}, ValueError),
                              ({"release.bundle": signed[:-1]}, ValueError),
                              ({"release.bundle": bytes(64) + signed[64:]},
                               subprocess.CalledProcessError)]:
            path.unlink()
            dist.write_archive(path, {k: v for k, v in (files | change).items() if v is not None})
            self.resign_inventory()
            with self.assertRaises(error):
                dist.audit(*self.args)


if __name__ == "__main__":
    unittest.main()
