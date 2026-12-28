"""One approved file per light phase, single trusted controller."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from transfer97 import transfer, LIMIT

PIN = hashlib.sha256(b"fixed").hexdigest()


class Transfer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.worker, self.controller = root / "work", root / "private"
        self.worker.mkdir()
        self.controller.mkdir()
        self.src = self.worker / "product"
        self.dst = self.controller / "product"
        self.dst.write_bytes(b"initial")
        self.src.write_bytes(b"fixed")

    def move(self, action="implement"):
        transfer(self.worker, self.controller, action, PIN)

    def test_move(self):
        (self.worker / ".git").write_text("never copy")
        self.src.chmod(0o755)
        self.move()
        self.src.write_text("changed")
        self.assertEqual(self.dst.read_bytes(), b"fixed")
        self.assertFalse(self.dst.stat().st_mode & 0o111)
        self.assertEqual(list(self.controller.iterdir()), [self.dst])
        with self.assertRaises(ValueError):
            self.move()

    def test_new(self):
        (self.worker / "test.txt").write_bytes(b"fixed")
        self.move("red")
        with self.assertRaises(ValueError):
            self.move("tests")

    def test_unapproved(self):
        for action in ("../product", ".git/config", ".agents/deliver/state.json", "green"):
            with self.assertRaises(ValueError):
                self.move(action)
        for data in (b"", b"bad", b"fixed\0", b"x" * (LIMIT + 1)):
            self.src.write_bytes(data)
            with self.assertRaises(ValueError):
                self.move()
        self.assertEqual(self.dst.read_bytes(), b"initial")

    def test_links_and_fifo(self):
        target = self.worker / "target"
        target.write_bytes(b"fixed")
        for create in (lambda: self.src.symlink_to(target), lambda: os.link(target, self.src),
                       lambda: os.mkfifo(self.src), self.src.mkdir):
            self.src.unlink()
            create()
            with self.assertRaises((ValueError, OSError)):
                self.move()
        self.assertEqual(self.dst.read_bytes(), b"initial")

    def test_redirected_parent_and_destination(self):
        alias = self.worker.parent / "alias"
        alias.symlink_to(self.worker)
        with self.assertRaises(ValueError):
            transfer(alias, self.controller, "implement", PIN)
        self.dst.unlink()
        self.dst.symlink_to(self.src)
        with self.assertRaises((ValueError, OSError)):
            self.move()
        self.assertTrue(self.dst.is_symlink())

    def test_drift_and_interruption(self):
        self.dst.write_bytes(b"other")
        with self.assertRaises(ValueError):
            self.move()
        self.assertEqual(self.dst.read_bytes(), b"other")
        self.dst.write_bytes(b"initial")
        with patch("os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.move()
        self.assertEqual(list(self.controller.iterdir()), [self.dst])
        self.assertEqual(self.dst.read_bytes(), b"initial")

    def test_swap_during_open(self):
        real_open = os.open

        def swap(path, flags):
            other = self.worker / "other"
            other.write_bytes(b"fixed")
            os.replace(other, path)
            return real_open(path, flags)

        with patch("os.open", side_effect=swap):
            with self.assertRaisesRegex(ValueError, "replaced input"):
                self.move()
        self.assertEqual(self.dst.read_bytes(), b"initial")

    def test_independent_approval(self):
        content = b"reviewed text\n"
        self.src.write_bytes(content)
        with self.assertRaises(ValueError):
            self.move()
        transfer(self.worker, self.controller, "implement", hashlib.sha256(content).hexdigest())
        self.assertEqual(self.dst.read_bytes(), content)


class ReceiptEvidence(unittest.TestCase):
    def test_wrong_profile_or_link(self):
        import verify97
        for i, key, value in [(0, "result", "approved_once"), (1, "account", False),
                              (1, "links", 2), (1, "engine", "unverified")]:
            with self.subTest(key=key):
                rows = verify97.receipts()
                rows[i][key] = value
                with self.assertRaises(ValueError):
                    verify97.verify_receipts(rows)

    def test_wrong_import(self):
        import verify97
        rows = verify97.isolated()
        rows[1]["imports"] = {"implement": "unknown"}
        with self.assertRaises(ValueError):
            verify97.verify_isolated(rows, verify97.load())
