"""Cross-check release tooling, OpenSSL and the real Rust CLI on a disposable native store."""
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/release"))
from distribute import sign_index
import stage123
from test_update123 import bootstrap, keypair, pack, seal, writable

ENGINE = Path(os.environ.get("DELIVER_TEST_ENGINE", ROOT / "engine-rs/target/release/deliver-engine"))
UPDATE = Path(os.environ.get("DELIVER_TEST_UPDATER", ROOT / "updater-rs/target/release/deliver-update"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class NativeIndex(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = self.root / "signed store"
        self.addCleanup(writable, self.store)
        self.cli = self.root / "deliver"
        shutil.copy2(UPDATE, self.cli)
        self.env = dict(HOME=str(self.root), PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1",
                        GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
        os_name = {"darwin": "macos", "linux": "linux"}[sys.platform]
        cpu = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64"}[platform.machine()]
        self.target = f"{os_name}-{cpu}"
        self.key = self.root / "signing"
        rescue = self.root / "rescue"
        keypair(self.key)
        keypair(rescue)
        self.kit = self.root / "kit"
        self.kit.write_bytes(bootstrap(self.cli, self.key.with_suffix(".der"), rescue.with_suffix(".der"), 1))

    def verified_bytes(self, path):
        data = path.read_bytes()
        sig, raw = self.root / "signature", self.root / "payload"
        sig.write_bytes(data[:64])
        raw.write_bytes(data[64:])
        subprocess.run(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                        "-inkey", self.key.with_suffix(".der"), "-sigfile", sig, "-in", raw],
                       check=True, capture_output=True, timeout=30)
        return raw.read_bytes()

    def release(self, sequence):
        path = self.root / f"{sequence}.bundle"
        seal(pack(ENGINE, sequence), self.key, path)
        index = path.with_suffix(".index")
        sign_index({self.target: path}, sequence, self.key, index)
        version = stage123.VERSION
        expected = dict(sequence=sequence, version=version, bundles={self.target: sha(path)})
        canonical = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(self.verified_bytes(index), b"deliver-update-index-v1\0" + canonical)
        payload = json.loads(self.verified_bytes(path))
        self.assertEqual(payload["sequence"], sequence)
        self.assertEqual(payload["target"], self.target)
        files = payload["files"]
        for name, required in [("plugin/.claude-plugin/plugin.json", f"{version}+{sequence}"),
                               ("antigravity/plugin.json", version)]:
            self.assertEqual(json.loads(base64.b64decode(files[name], validate=True))["version"], required)
        self.assertEqual(base64.b64decode(files["plugin/bin/deliver-engine"], validate=True), ENGINE.read_bytes())
        return path, index, dict(sequence=sequence, version=version, sha256=sha(path))

    def command(self, *args, fail=False):
        result = subprocess.run([self.cli, *args, "--store", self.store], env=self.env,
                                cwd=self.root, text=True, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, int(fail), result)
        if fail:
            return result.stderr
        return json.loads(result.stdout.splitlines()[-1])

    def snapshot(self):
        return {p.relative_to(self.store): (p.lstat().st_mode, p.lstat().st_mtime_ns,
                os.readlink(p) if p.is_symlink() else sha(p) if p.is_file() else None)
                for p in self.store.rglob("*")}

    def test_native_round_trip(self):
        first, old_index, old = self.release(1)
        second, index, new = self.release(2)
        target = ["--target", "antigravity"]
        self.assertTrue(self.command("install", "--kit", self.kit, "--kit-sha256", sha(self.kit),
                                     "--bundle", first, "--index", old_index, *target)["ok"])
        self.assertEqual(self.command("version", "--json")["current"], old)
        before = self.snapshot()
        for additional in [[], ["--bundle", second]]:
            result = self.command("update", "--check", "--index", index, *additional)
            self.assertEqual(result, dict(current=old, candidate=new, platform=self.target,
                                          highest_sequence=1, status="available"))
            self.assertEqual(self.snapshot(), before)
        broken = self.root / "changed.index"
        broken.write_bytes(index.read_bytes() + b"\n")
        for bad, reason in [(broken, "invalid index signature"), (old_index, "index and bundle disagree")]:
            for args in [["--check"], target]:
                self.assertIn(reason, self.command("update", "--index", bad, "--bundle", second, *args, fail=True))
                self.assertEqual(self.snapshot(), before)
        self.assertTrue(self.command("update", "--bundle", second, "--index", index, *target)["ok"])
        self.assertEqual(self.command("version", "--json")["current"], new)
        self.assertEqual(self.command("update", "--check", "--index", index)["status"], "current")
        self.assertTrue(self.command("rollback", "--sequence", "1", *target)["ok"])
        self.assertEqual(self.command("version", "--json")["current"], old)
        self.assertEqual(self.command("update", "--check", "--index", index)["status"], "installed")
        self.assertEqual(sha(self.store / "releases/2/signed.bundle"), new["sha256"])


if __name__ == "__main__":
    unittest.main()
