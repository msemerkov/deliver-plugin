"""Offline release checks. The installer receives a local test signature only."""
import base64
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stage123 as stage
import seal123
import test_update123 as update


class ReleaseMetadata(unittest.TestCase):
    def test_codex_discovery_requires_exact_deliver_hook(self):
        import clients31

        with tempfile.TemporaryDirectory() as work:
            home = Path(work).resolve()
            release = home / "release with spaces"
            source = home / ".codex/hooks.json"
            source.parent.mkdir()
            manifest = stage.registrations(release)["codex/hooks.json"]
            # Pinned profiles present the signed file directly to Codex.
            self.assertEqual(set(manifest), {"description", "hooks"})
            self.assertIsInstance(manifest["description"], str)
            source.write_text(json.dumps(manifest))
            command = manifest["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
            hook = dict(enabled=True, eventName="userPromptSubmit", sourcePath=str(source),
                        command=command, trustStatus="untrusted")
            with patch.object(clients31.host, "home", home, create=True), \
                    patch.object(clients31.host, "rpc", return_value=hook) as rpc:
                self.assertEqual(clients31.discover("codex", None, release)["trust"], "untrusted")
                for change in (dict(sourcePath=str(home / "other.json")),
                               dict(command=command + " --changed"), dict(enabled=False)):
                    rpc.return_value = {**hook, **change}
                    with self.subTest(change=change), self.assertRaises(ValueError):
                        clients31.discover("codex", None, release)
                rpc.return_value = hook
                source.write_text("{}")
                with self.assertRaisesRegex(ValueError, "changed Codex registration"):
                    clients31.discover("codex", None, release)

    def test_native_manifests_are_templates_only(self):
        # Only a staged release may be discovered as a Claude plugin or marketplace.
        folder = stage.ROOT / ".claude-plugin"
        for name in ("plugin.json", "marketplace.json"):
            self.assertFalse(os.path.lexists(folder / name), name)
        market = json.loads((folder / "marketplace.json.in").read_bytes())
        entry, = market["plugins"]
        self.assertEqual(market["name"], "deliver-local")
        self.assertEqual(entry["source"], "./plugin")
        for item in [entry, *(json.loads((stage.ROOT / src).read_bytes())
                              for src in stage.MANIFESTS.values())]:
            self.assertEqual((item["name"], item["version"]), ("deliver", stage.VERSION))

    def test_rust_release_versions(self):
        for folder, name in (("engine-rs", "deliver-engine"), ("updater-rs", "deliver-update")):
            root = stage.ROOT / folder
            package = f'name = "{name}"\nversion = "{stage.VERSION}"\n'
            self.assertIn("[package]\n" + package, (root / "Cargo.toml").read_text())
            self.assertIn("[[package]]\n" + package, (root / "Cargo.lock").read_text())


class Package(unittest.TestCase):
    def test_native_architecture(self):
        import struct

        for system, cpu, machine in (("macos", 0x1000007, "x86_64"),
                                     ("macos", 0x100000c, "aarch64"),
                                     ("linux", 62, "x86_64"), ("linux", 183, "aarch64")):
            if system == "macos":
                header = struct.pack("<IIII16x", 0xfeedfacf, cpu, 0, 2)
            else:
                header = struct.pack("<7s9xHH44x", b"\x7fELF\x02\x01\x01", 3, cpu)
            self.assertEqual(stage.binary_target(header), system + "-" + machine)
        for invalid in (b"", b"#!/bin/sh", header[:19], header.replace(b"\x7fELF", b"FAKE"),
                        header[:18] + b"\0\0" + header[20:]):
            with self.assertRaises(ValueError):
                stage.binary_target(invalid)

    def test_foreign_engine_and_updater_refused(self):
        key, recovery = self.root / "release-key", self.root / "rescue-key"
        update.keypair(key)
        update.keypair(recovery)
        other = "arm64" if stage.platform.machine() == "x86_64" else "x86_64"
        with patch.object(stage.platform, "machine", return_value=other):
            with self.assertRaisesRegex(ValueError, "target mismatch"):
                seal123.pack(self.binary, 1)
            with self.assertRaisesRegex(ValueError, "target mismatch"):
                seal123.bootstrap(self.updater, key.with_suffix(".der"), recovery.with_suffix(".der"), 1)

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.binary = Path(os.environ.get("DELIVER_TEST_ENGINE", update.CURRENT)).resolve()
        cls.updater = Path(os.environ.get("DELIVER_TEST_UPDATER", update.UPDATER)).resolve()
        cls.payload = update.pack(cls.binary, 1)
        cls.files = {p: base64.b64decode(v) for p, v in cls.payload["files"].items()}

    def test_ready_instructions(self):
        self.assertIn(b"ready authorize", self.files["plugin/docs/autonomous.md"])
        for host in ("plugin", "codex", "kimi"):
            skill = f"{host}/skills/deliver"
            self.assertIn(b"references/ready.md", self.files[f"{skill}/SKILL.md"])
            self.assertIn(b"ready decide", self.files[f"{skill}/references/ready.md"])

    def test_native_manifests(self):
        claude = "plugin/.claude-plugin/plugin.json"
        self.assertEqual(json.loads(self.files[claude])["version"], stage.VERSION + "+1")
        self.assertEqual(json.loads(self.files["antigravity/plugin.json"])["version"], stage.VERSION)
        next_payload = update.pack(self.binary, 2)
        self.assertEqual(json.loads(base64.b64decode(next_payload["files"][claude]))["version"], stage.VERSION + "+2")
        with self.assertRaises(ValueError):
            stage.version_for(claude, True)
        self.assertIn("plugin/schemas/flow-state-v2.schema.json", self.files)
        self.assertNotIn("plugin/schemas/flow-state.schema.json", self.files)
        self.assertNotIn("plugin/docs/legacy-workflow.md", self.files)
        for path, data in self.files.items():
            if path == "plugin/bin/deliver-engine":
                continue
            with self.subTest(path=path):
                self.assertIn(Path(path).suffix, {".json", ".md"})
                self.assertNotRegex(data.lower(), rb"\blegacy\b|\bset-default\b|\.py\b|\bpython[0-9.]*\b|\.sh\b|\bjq\b")
        for host in ("codex", "kimi"):
            self.assertEqual(self.files[f"{host}/skills/deliver/SKILL.md"],
                             self.files["plugin/skills/deliver/SKILL.md"])

    def test_signed_registration_paths_and_links(self):
        key = self.root / "key"
        media = self.root / "release"
        store = self.root / "O'Brien $STORE(3)"
        self.addCleanup(update.writable, store)
        update.keypair(key)
        update.seal(self.payload, key, media)
        env = dict(PATH="/nonexistent", HOME=str(self.root))
        subprocess.check_call([self.updater, "init", store, key.with_suffix(".der")], env=env)
        output = subprocess.check_output([self.updater, "install", store, media], text=True, env=env)
        release = Path(output.strip())
        self.assertEqual(release, store / "releases/1")
        engine = release / "plugin/bin/deliver-engine"
        self.assertEqual(engine.read_bytes(), self.binary.read_bytes())
        self.assertEqual(json.loads(subprocess.check_output([engine, "mode"], cwd=self.root, env=env)),
                         {"mode": "enforce"})
        commands = json.loads(subprocess.check_output(
            [engine, "ready", "--help"], cwd=self.root, env=env))["ready"]
        self.assertIn("authorize --policy FILE", commands)
        self.assertFalse((self.root / ".config/deliver/ready").exists())
        for item in release.rglob("*"):
            if item.is_symlink():
                self.assertTrue(item.resolve(strict=True).is_relative_to(release / "plugin"))
            elif item.is_file() and item != engine and item.name != "signed.bundle":
                self.assertNotIn(b"/DELIVER_PREFIX", item.read_bytes())
                self.assertNotIn(str(stage.ROOT).encode(), item.read_bytes())
        stage.verify_tree(release, release, installed=True)
        with self.assertRaisesRegex(ValueError, "incorrect package metadata"):
            stage.verify_tree(release, release, sequence=2, installed=True)
        for file in ("plugin/hooks/hooks.json", "codex/hooks.json"):
            for groups in json.loads((release/file).read_bytes())["hooks"].values():
                for group in groups:
                    for command in group["hooks"]:
                        self.assertEqual(shlex.split(command["command"])[0], str(engine))

    def test_reject_stale_registration_and_extra_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp).resolve()/"build"
            stage.stage(self.binary, tree)
            hook = tree/"codex/hooks.json"
            original = hook.read_bytes()
            hook.write_bytes(original.replace(b"chat-gate codex", b"chat-gate claude"))
            with self.assertRaises(ValueError):
                stage.verify_tree(tree, tree)
            hook.write_bytes(original)
            bad = tree/"plugin/docs/extra.md"
            bad.write_text("run python3.13")
            with self.assertRaises(ValueError):
                stage.verify_tree(tree, tree)
            bad.write_text("unrelated local draft")
            with self.assertRaises(ValueError):
                stage.verify_tree(tree, tree)
            bad.unlink()
            target = tree/"kimi/skills/deliver/bin"
            target.unlink()
            target.symlink_to(tree/"plugin/bin")
            with self.assertRaises(ValueError):
                stage.verify_tree(tree, tree)


if __name__ == "__main__":
    unittest.main()
