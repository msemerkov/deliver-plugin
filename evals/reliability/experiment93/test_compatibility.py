"""Offline compatibility of the #93 runtime and #96 reference with frozen inputs."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import fixtures
import host


class Compatibility(unittest.TestCase):
    def test_worker_uses_frozen_phase_support_and_task_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            name = "14-full"
            runtime = host.runtime(base, name)
            runtime.parent.mkdir(parents=True)
            product = fixtures.product("14")
            source = base / "14/input" / product
            source.parent.mkdir(parents=True)
            source.write_bytes(b"fixture only")
            host.prepare_runtime(base, name)
            self.assertEqual((runtime / product).read_bytes(), source.read_bytes())
            for module, expected in {
                "checks.py": "c5e9558d037e725e34ddf6c774da079e3d619f633604c5117e3f9f1792e7e900",
                "regression.py": "d8ebc972470225f3b26ac21c49886bdaf92c2ab935220b80f72a69b98f26f7d9",
            }.items():
                with self.subTest(module=module):
                    data = (runtime / "lib/deliver_engine" / module).read_bytes()
                    self.assertEqual(hashlib.sha256(data).hexdigest(), expected)

    def test_reference_supports_historical_mutations(self):
        results = json.loads((Path(__file__).resolve().parents[1] / "stages96/control_results.json").read_text())
        for case in ("13", "14", "17"):
            with self.subTest(case=case):
                data = fixtures.frozen_file(fixtures.product(case))
                self.assertEqual(hashlib.sha256(data).hexdigest(), results["17" if case == "14" else case]["sha256"])
                self.assertNotEqual(data.decode(), fixtures.regress(case, data.decode()))
