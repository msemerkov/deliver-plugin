"""Cross-check published instructions against the CLI and the actual write guard."""
from pathlib import Path
import re
import shlex
import unittest

from deliver_engine import cli, core, instructions, workspace
from test_core import start, until

ROOT = workspace.ROOT
REFS = ROOT / "skills/deliver/references"
# Nested reserved roots exercise precedence over otherwise writable directories.
SCOPE = dict(product=["app"], tests=["app/tests"], specs=["app/spec"], contracts=["app/tests/api"])
CASES = {
    "product": "app/package-lock.json",
    "tests": "app/tests/package.json",
    "specs": "app/spec/requirements.txt",
    "contracts": "app/tests/api/go.sum",
    "outside": "app-old/poetry.lock",
}


def permissions(text):
    _, marker, section = text.partition("## Enforce write scope\n")
    if not marker:
        raise ValueError("missing enforce write scope")
    rows = re.findall(r"^\| `(\w+)` \| (allow|deny) \|$", section.split("\n## ", 1)[0], re.M)
    if len(rows) != len(CASES) or dict(rows).keys() != CASES.keys():
        raise ValueError("missing or duplicate enforce scope")
    return dict(rows)


def compare_scope(step, text):
    before = dict(head="base", index="clean", files={})
    state = dict(before=before, config=SCOPE)
    for scope, decision in permissions(text).items():
        path = CASES[scope]
        try:
            workspace.guard(state, dict(before, files={path: "updated"}), step)
            actual = "allow"
        except ValueError as exc:
            if str(exc) != "outside_scope:" + path:
                raise
            actual = "deny"
        if decision != actual:
            raise ValueError(f"{step} {path}: instruction={decision}, engine={actual}")


class InstructionContract(unittest.TestCase):
    def test_dependency_edits(self):
        for step, role in (("red", "tester"), ("tests", "tester"), ("implement", "implementer")):
            with self.subTest(step=step):
                guide = instructions.worker(dict(start(), step=step), "deliver-" + role)
                text = Path(guide["path"]).read_text()
                compare_scope(step, text)
                # Change only the published rule, keeping the real guard unchanged.
                for scope, old, new in (("product" if role == "tester" else "tests", "deny", "allow"),
                                        ("tests" if role == "tester" else "product", "allow", "deny")):
                    changed = text.replace(f"| `{scope}` | {old} |", f"| `{scope}` | {new} |")
                    with self.assertRaisesRegex(ValueError, f"instruction={new}, engine={old}"):
                        compare_scope(step, changed)

    def test_commands(self):
        # Parse examples without executing documentation, gates or remote operations.
        parser = cli.build_parser()
        examples = {"intake.md": ["recommend-route"], "setup.md": ["init"],
                    "work.md": ["matrix --template", "matrix", "run"], "gates.md": ["approve", "reject"],
                    "publication.md": ["ship", "published"], "ci.md": ["ship"]}
        for filename, expected in examples.items():
            text = (REFS / filename).read_text().replace('\\\n', " ")
            commands = re.findall(r'"\$D" ([^\n`]+)', text)
            actual = []
            for command in commands:
                args = parser.parse_args(shlex.split(command.replace("<revision>", "3").replace("$rev", "3")))
                action = args.type if args.command == "event" else args.command
                actual.append("matrix --template" if action == "matrix" and args.template else action)
                if action == "published":
                    self.assertTrue(args.mr_id)
                if action in ("approve", "reject"):
                    self.assertIn(action, core.expected(until(start(), "gate_b")))
            self.assertEqual(actual, expected, filename)
