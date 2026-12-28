"""Offline checks for the two native Claude admission records."""
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_claude123 import verify


class AdmissionEvidence(unittest.TestCase):
    def setUp(self):
        self.linux = json.loads((HERE / "claude123/linux-x86_64.json").read_bytes())

    def test_native_records(self):
        mac = json.loads((HERE / "claude123/macos-intel.json").read_bytes())
        verify(mac, "Darwin")
        verify(self.linux, "Linux")
        self.assertEqual(self.linux["cases"], mac["cases"])

    def test_wrong_architecture(self):
        self.linux["arch"] = "aarch64"
        with self.assertRaisesRegex(ValueError, "platform"):
            verify(self.linux, "Linux")

    def test_missing_role(self):
        self.linux["cases"]["second-invalid"]["hooks"] = [[2, 0]]
        with self.assertRaisesRegex(ValueError, "second-invalid"):
            verify(self.linux, "Linux")

    def test_consumer_launched_on_failure(self):
        self.linux["cases"]["malformed"]["launched"] = True
        with self.assertRaisesRegex(ValueError, "malformed"):
            verify(self.linux, "Linux")


if __name__ == "__main__":
    unittest.main()
