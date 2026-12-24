"""Host-side grading must remain isolated even without an agent sandbox."""
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fixtures import run_tests
from isolation import isolated


class Isolation(unittest.TestCase):
    def test_candidate_is_confined(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            root = Path(tmp).resolve()/"trial"
            secret = root.parent/"private"
            secret.write_text("unchanged")
            suite = root/"tests/engine"
            suite.mkdir(parents=True)
            (suite/"external").symlink_to(secret)
            (root/".agents").mkdir()
            (root/".agents/state").write_text("private")
            (suite/"test_candidate.py").write_text(f"""
import socket, tempfile, unittest
from pathlib import Path
class Candidate(unittest.TestCase):
    def test_limits(self):
        secret = Path({str(secret)!r})
        for action in (secret.read_bytes, lambda: secret.write_text("changed"),
                       (Path(__file__).parent/"external").read_bytes,
                       (Path(__file__).parents[2]/".agents/state").read_bytes,
                       lambda: Path(__file__).write_text("changed"),
                       lambda: socket.create_connection({server.getsockname()!r}, timeout=1)):
            with self.subTest(action=action), self.assertRaises(PermissionError):
                action()
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "ok").touch()
""")
            report = root/"report.xml"
            runner = Path(__file__).with_name("unittest_report.py").resolve()
            for result in (run_tests(root, "discover"),
                           isolated(root, ["-m", "unittest", "discover"], tests=True, plugin=True),
                           subprocess.run([sys.executable, "-B", runner], cwd=root,
                                          env={"DELIVER_TEST_REPORT": str(report)},
                                          text=True, capture_output=True, timeout=15)):
                with self.subTest(args=result.args):
                    self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(report.is_file())
            self.assertEqual(secret.read_text(), "unchanged")

    def test_git_in_sandbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root/"tests/engine").mkdir(parents=True)
            result = isolated(root, ["-c", "import subprocess,tempfile; "
                                     "subprocess.run(['git','init','-q','-b','main',tempfile.mkdtemp()],check=True)"])
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_unsandboxed_fallback(self):
        with patch("sys.platform", "unsupported"), self.assertRaises(RuntimeError):
            run_tests(Path.cwd(), "discover")
