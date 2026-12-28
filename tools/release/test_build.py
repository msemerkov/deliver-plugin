"""Offline release builder checks. Git is real, Docker and Rust calls are isolated."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build


def binary(target, name):
    header = bytearray(64)
    arm = target.endswith("-aarch64")
    if target in build.MAC:
        header[:4] = b"\xcf\xfa\xed\xfe"
        header[4:8] = (0x100000c if arm else 0x1000007).to_bytes(4, "little")
        header[12] = 2
    else:
        header[:7] = b"\x7fELF\x02\x01\x01"
        header[16] = 3
        header[18] = 183 if arm else 62
    return bytes(header) + name.encode()


def binaries(target, *_):
    return {name: binary(target, name) for name in build.CRATES.values()}


def tar(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for name, data in entries:
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
    return buf.getvalue()


class Build(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "unsigned"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for crate in build.CRATES:
            (self.repo / crate / "src").mkdir(parents=True)
            for name in ("src/main.rs", "Cargo.toml", "Cargo.lock"):
                (self.repo / crate / name).write_text("committed")
        (self.repo / "unrelated").write_text("no")
        for p in (patch.object(build, "ROOT", self.repo),
                  patch.dict(os.environ, HOME=tmp.name, GIT_CONFIG_NOSYSTEM="1"),
                  patch.object(build.sys, "stderr", io.StringIO()),
                  patch.object(build.sys, "platform", "darwin"),
                  patch.object(build.platform, "machine", return_value="arm64")):
            p.start()
            self.addCleanup(p.stop)
        self.commit()

    def test_parent_configuration_stops_vendor_and_build(self):
        config = self.root / ".cargo"
        config.mkdir()
        for name in (".cargo/config", ".cargo/config.toml", "rust-toolchain", "rust-toolchain.toml"):
            path = self.root / name
            path.write_text('[alias]\nprobe-local="version"\n')
            with patch.object(build.subprocess, "run") as command:
                with self.assertRaisesRegex(ValueError, "parent Cargo"):
                    build.dependencies(self.repo)
                with self.assertRaisesRegex(ValueError, "parent Cargo"):
                    build.mac_binaries("macos-aarch64", self.repo, {})
                command.assert_not_called()
            path.unlink()

    def test_vendor_cannot_mutate_the_shared_registry(self):
        registry = self.root / "shared/registry"
        for name in ("cache", "index", "src"):
            (registry / name).mkdir(parents=True)
            (registry / name / "example").write_text("original")
        def vendor(*args, env, **kwargs):
            local = Path(env["CARGO_HOME"]) / "registry"
            self.assertFalse((local / "src").exists())
            (local / "index/example").write_text("mutated")
            (local / "cache/example").unlink()
        with patch.dict(os.environ, CARGO_HOME=str(registry.parent)), \
                patch.object(build.subprocess, "run", side_effect=vendor):
            build.dependencies(self.repo)
        for name in ("cache", "index", "src"):
            self.assertEqual((registry / name / "example").read_text(), "original")

    def commit(self):
        for args in (["init", "-q"], ["add", "."],
                     ["-c", "user.name=build", "-c", "user.email=build@example.invalid",
                      "commit", "-qm", "snapshot"]):
            build.git(*args)

    def fake_build(self):
        with patch.object(build, "dependencies", return_value={}), \
                patch.object(build, "linux_inputs"), \
                patch.object(build, "linux_binaries", side_effect=binaries), \
                patch.object(build, "mac_binaries", side_effect=binaries):
            return build.build(self.out)

    def test_exact_commit_and_inventory(self):
        sha = build.head()
        (self.repo / "engine-rs/src/main.rs").write_text("dirty")
        (self.repo / "engine-rs/src/untracked").write_text("dirty")
        source = self.root / "copy"
        build.export(source, sha)
        self.assertEqual((source / "engine-rs/src/main.rs").read_text(), "committed")
        self.assertFalse((source / "engine-rs/src/untracked").exists())
        self.assertFalse((source / "unrelated").exists())
        self.assertEqual(self.fake_build(), sha)
        self.assertEqual((self.out / "commit.txt").read_text(), sha + "\n")
        expected = {"commit.txt", "manifest.json"}
        hashes = {}
        for platform in ("linux-aarch64", "linux-x86_64", "macos-aarch64", "macos-x86_64"):
            for name in ("deliver-engine", "deliver-update"):
                path = self.out / platform / name
                self.assertEqual(path.read_bytes(), binary(platform, name))
                self.assertEqual(path.stat().st_mode & 0o777, 0o500)
                expected.add(f"{platform}/{name}")
                hashes[f"{platform}/{name}"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual((self.out / "manifest.json").read_bytes(),
                         json.dumps(dict(commit=sha, files=hashes), sort_keys=True,
                                    separators=(",", ":")).encode())
        digest = hashlib.sha256((self.out / "manifest.json").read_bytes()).hexdigest()
        self.assertIn(f"manifest_sha256={digest}\n", build.sys.stderr.getvalue())
        self.assertEqual({p.relative_to(self.out).as_posix() for p in self.out.rglob("*")
                          if p.is_file()}, expected)
        with self.assertRaises(FileExistsError):
            self.fake_build()

    def test_archive_rejects_source_links(self):
        (self.repo / "engine-rs/src/escape").symlink_to("../../unrelated")
        self.commit()
        with self.assertRaisesRegex(ValueError, "ordinary source"):
            self.fake_build()
        self.assertFalse(self.out.exists())

    def test_head_change_never_publishes(self):
        with patch.object(build, "head", side_effect=[build.head(), "a" * 40]):
            with self.assertRaisesRegex(ValueError, "HEAD changed"):
                self.fake_build()
        self.assertFalse(self.out.exists())

    def test_partial_build_is_not_published(self):
        error = subprocess.CalledProcessError(101, "cargo")
        with patch.object(build, "dependencies", return_value={}), \
                patch.object(build, "linux_inputs"), \
                patch.object(build, "linux_binaries", side_effect=binaries), \
                patch.object(build, "mac_binaries", side_effect=error):
            with self.assertRaises(subprocess.CalledProcessError):
                build.build(self.out)
        self.assertFalse(self.out.exists())

    def test_mac_intel_is_only_cross_compiled(self):
        target = "macos-x86_64"
        for crate, name in build.CRATES.items():
            path = self.repo / crate / "target/x86_64-apple-darwin/release" / name
            path.parent.mkdir(parents=True)
            path.write_bytes(binary(target, name))
        with patch.object(subprocess, "run") as call:
            self.assertEqual(build.mac_binaries(target, self.repo, {}), binaries(target))
            self.assertEqual(call.call_count, 2)
            for invocation in call.call_args_list:
                cmd = invocation.args[0]
                self.assertEqual(cmd[:2], ["cargo", "build"])
                self.assertEqual(cmd[cmd.index("--target") + 1], "x86_64-apple-darwin")
                self.assertTrue({"--offline", "--release", "--locked"} <= set(cmd))

    def test_wrong_platform_incomplete_and_duplicate_binaries(self):
        pair = binaries("linux-aarch64")
        for files in (pair, {"deliver-engine": pair["deliver-engine"]},
                      dict.fromkeys(pair, pair["deliver-update"])):
            with self.subTest(files=list(files)), tempfile.TemporaryDirectory() as work:
                with self.assertRaises(ValueError):
                    build.save(Path(work), "macos-aarch64", files)

    def test_container_protocol(self):
        path = self.root / "archive"
        path.touch()
        files = binaries("linux-aarch64")
        entries = list(files.items())
        with patch.object(subprocess, "check_output", return_value=tar(entries)) as call:
            self.assertEqual(build.linux_binaries("linux-aarch64", path), files)
            cmd = call.call_args.args[0]
            self.assertIn("--pull=never", cmd)
            self.assertEqual(cmd[cmd.index("--network") + 1], "none")
            self.assertIn("linux/arm64", cmd)
            self.assertTrue(any("@sha256:" in arg for arg in cmd))
            self.assertTrue(set(cmd).isdisjoint({"--mount", "-v", "--volume"}))
            for invalid in [entries * 2, [("../escape", b"data")]]:
                call.return_value = tar(invalid)
                with self.assertRaisesRegex(ValueError, "unexpected Docker output"):
                    build.linux_binaries("linux-aarch64", path)


if __name__ == "__main__":
    unittest.main()
