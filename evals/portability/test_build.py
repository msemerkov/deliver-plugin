"""Offline regression checks for #121. No runtime download is needed."""
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

import build


class Bundle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_bad_runtime_rejected_before_unpack(self):
        runtime = self.root / "python.tar.gz"
        runtime.write_bytes(b"not the selected build")
        output = self.root / "bundle.tar.gz"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            build.build(next(iter(build.RUNTIMES)), runtime, output)
        self.assertFalse(output.exists())

    def test_archive_boundary(self):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as archive:
            archive.addfile(tarfile.TarInfo("../outside"))
        raw.seek(0)
        with self.assertRaises(ValueError):
            build.unpack(raw, self.root)

    def test_offline_adapters(self):
        root = self.root / "copied plugin"
        source = subprocess.check_output(["git", "archive", build.REF, "bin", "hooks", "lib",
                                          "scripts", "agents", "adapters"], cwd=build.HERE.parents[1])
        build.unpack(io.BytesIO(source), root)
        build.adapt(root)
        for directory in ("scripts", "bin", "hooks"):
            for path in (root / directory).glob("*"):
                if path.suffix == ".sh" or path.name.startswith("deliver"):
                    subprocess.run(["bash", "-n", path], check=True)
                    self.assertNotRegex(path.read_text(), r"(?:^|\s)python3\s")
        manifest = json.loads((root / "hooks/hooks.json").read_text())
        cmd = manifest["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertIn('"${CLAUDE_PLUGIN_ROOT}/runtime/bin/python3.13" -IBS', cmd)
        self.assertEqual(sorted(p.name for p in (root / "agents").glob("*.md")),
                         sorted(p.name for p in (root / "adapters/antigravity/agents").glob("*.md")))
        self.assertNotIn(str(root), (root / "bin/deliver-engine").read_text())

    def test_deterministic_tar(self):
        folder = self.root / "input"
        folder.mkdir()
        (folder / "test").write_text("ok")
        first, second = self.root / "a.gz", self.root / "b.gz"
        build.pack(folder, first)
        (folder / "test").touch()
        build.pack(folder, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with self.assertRaises(FileExistsError):
            build.pack(folder, first)
