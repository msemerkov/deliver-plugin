"""Offline cross-checks for archived release evidence."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit123 as audit


class Audit(unittest.TestCase):
    def setUp(self):
        self.release = audit.load(audit.HERE / "release123.json")
        self.restored = audit.load(audit.HERE / "restore123.json")

    def assess(self, index=0):
        return audit.assess(*audit.TARGETS[index], self.release, self.restored)

    def test_platforms(self):
        for i, (_, arch, client, recovery) in enumerate(audit.TARGETS):
            with self.subTest(client=client):
                record = self.assess(i)
                self.assertEqual(record["recovery_environment"], recovery)
                self.assertEqual(sum(record["p95"].values()), 16)
                self.assertEqual(arch == "arm64", client == recovery)

    def test_current_candidate(self):
        record = audit.candidate()
        self.assertIn("kimi/guard.json", record["guard"])
        audit.check_candidate(record)
        record["payload_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "candidate differs"):
            audit.check_candidate(record)

    def test_bad_kimi_registration(self):
        import base64
        import candidate123

        for value in (b'"wrong"', b'"/DELIVER_PREFIX/plugin/bin/deliver-engine guard-main-checkout kimi"'):
            payload = dict(files={"kimi/guard.json": base64.b64encode(value)})
            with patch.object(candidate123, "pack", return_value=payload):
                with self.assertRaisesRegex(ValueError, "Kimi registration"):
                    audit.candidate()

    def test_incomplete_matrix(self):
        with self.assertRaisesRegex(ValueError, "missing platform"):
            audit.verify_matrix(dict(platforms={}))

    def test_final_matrix(self):
        matrix = audit.load(audit.FINAL / "matrix.json")
        audit.verify_archived_matrix(matrix)
        first = matrix["platforms"]["macos-15"]
        first["candidate"]["payload_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "mixed manifest"):
            audit.verify_archived_matrix(matrix)

    def test_archive_cannot_qualify_new_sources(self):
        matrix = audit.load(audit.FINAL / "matrix.json")
        with patch.object(audit, "inputs", return_value="1" * 64):
            audit.verify_archived_matrix(matrix)
            with self.assertRaisesRegex(ValueError, "changed sources"):
                audit.verify_matrix(matrix)

    def test_wrong_measurement_binary(self):
        folder = audit.FINAL / "macos-15"
        manifest = audit.load(folder / "candidate.json")
        manifest["engine_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "mixed candidate"):
            audit.check_performance(folder, "macos", "arm64", manifest)

    def test_stale_sources(self):
        matrix = audit.load(audit.FINAL / "matrix.json")
        matrix["inputs"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "changed sources"):
            audit.verify_archived_matrix(matrix)

    def test_duplicate_route(self):
        names = self.release["macos_arm64"]["installed"]["scenarios"]
        names[0] = names[1]
        with self.assertRaisesRegex(ValueError, "missing installed route"):
            self.assess()

    def test_missing_restore(self):
        self.restored["macos-arm64"]["restore"].pop()
        with self.assertRaisesRegex(ValueError, "missing recovery case"):
            self.assess()

    def test_wrong_client_engine(self):
        cycle = audit.load(audit.HERE / "clients123/macos-arm64.json")
        cycle["rows"][1]["sha256"] = "0" * 64
        with patch.object(audit, "load", return_value=cycle):
            with self.assertRaisesRegex(ValueError, "client binary differs"):
                self.assess()


if __name__ == "__main__":
    unittest.main()
