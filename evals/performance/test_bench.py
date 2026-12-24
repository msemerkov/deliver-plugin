import json
from pathlib import Path
import unittest

import bench


class Benchmark(unittest.TestCase):
    def test_aggregation(self):
        rows = [dict(operation="run", size=10, edit=False, ms=i) for i in range(1, 21)]
        rows.append(dict(operation="run", size=10, edit=True, ms=99))
        clean, edited = bench.summary(rows)
        self.assertEqual(clean["ms"], {"median": 10.5, "p95": 19})
        self.assertEqual(edited["ms"]["median"], 99)
        self.assertEqual(clean["n"], 20)

    def test_fixture_and_guards(self):
        before = Path.cwd()
        with bench.fixture(12) as work:
            state = bench.initialize(work)
            self.assertEqual(len(state["before"]["files"]), 12)
            for edit in (False, True):
                if edit:
                    bench.edit_one(work)
                rows = bench.snapshots(work, state, edit)
                self.assertEqual(len(rows), 4)
                self.assertEqual(rows[0]["read_bytes"], 12 * 64)
                for row in rows[1:3]:
                    if "fingerprint_cache" in state:
                        self.assertGreaterEqual(row["read_bytes"], 64 if edit else 0)
                        self.assertLess(row["read_bytes"], 24 * 64)
                    else:
                        self.assertEqual(row["read_bytes"], 24 * 64)
                self.assertEqual(rows[3]["read_bytes"], 24 * 64 + len(bench.PLAN))
                self.assertTrue(all(row["git_calls"] > 0 for row in rows))
            self.assertEqual(json.loads((work/bench.STATE).read_text())["revision"], 0)
        self.assertFalse(work.exists())
        self.assertEqual(Path.cwd(), before)

    def test_flow(self):
        row = bench.flow()
        self.assertEqual(row["test_calls"], 2)
        self.assertGreater(row["git_calls"], 0)
        self.assertEqual(row["cli_calls"], 5)
        self.assertEqual(row["other_calls"], 0)
        self.assertEqual(row["review_schema_loaded"], 1)
        self.assertGreater(row["engine_ms"], 0)

    def test_cli_process_budget(self):
        # Trace2 verifies the independent process counter. No wall-clock gate
        # on shared runners. Allow four extra Git calls for platform variation.
        counts = bench.git_counts()
        self.assertLessEqual(sum(counts.values()), 90, counts)
        with bench.fixture(12) as work:
            bench.initialize(work)
            for op in ("next", "mode"):
                stats, _ = bench.probe(work, "cli", op)
                self.assertEqual(stats["state_parses"], 1, op)
                self.assertLessEqual(stats["git_calls"], 2, op)

    def test_undisclosed_change_is_rejected(self):
        with bench.fixture(4) as work:
            state = bench.initialize(work)
            (work/bench.PRODUCT).write_bytes(b"z" * 64)
            with self.assertRaisesRegex(ValueError, "checkout"):
                bench.snapshots(work, state, False)
            with self.assertRaisesRegex(RuntimeError, "changed_during_publication"):
                bench.probe(work, "publication", "{}")

    def test_no_mixed_versions_or_missing_samples(self):
        from report import validate
        fake = dict(system="Darwin", kernel="1", arch="arm64", revision="a",
                    python="3.11", git="2.40", samples=[], summary=[])
        with self.assertRaisesRegex(ValueError, "revision"):
            validate(fake, dict(fake, revision="b"))
        with self.assertRaisesRegex(ValueError, "summary mismatch"):
            validate(fake, dict(fake, summary=[{}]))

    def test_instruction_footprint(self):
        import reading

        for route, klass in (("light", "patch"), ("spec", "major")):
            initial, total = reading.files(route, klass, "tests-first")
            self.assertEqual({p.name for p in initial}, {"SKILL.md", "intake.md", "setup.md"})
            self.assertIn("gates.md", {p.name for p in total})
            roles = {"correctness-reviewer"}
            if klass == "major":
                roles.update(("code-reviewer", "spec-reviewer", "tester", "implementer"))
            self.assertEqual({p.name for p in total if p.parent.name == "agents"},
                             {f"deliver-{role}.md" for role in roles})
        # Frozen 2.7.0 byte counts from baseline.md, also usable on shallow clones.
        light, total, major, _ = reading.current()
        self.assertLessEqual(light, 31773 * 0.50)
        self.assertLessEqual(major, 31773 * 0.70)
        self.assertLessEqual(total, 54099 * 0.75)

    def test_paired_snapshot_protocol(self):
        from report86 import validate
        samples = []
        for i in range(20):
            labels = ["baseline", "candidate"] if i % 2 == 0 else ["candidate", "baseline"]
            for edit in (bool(i % 2), not bool(i % 2)):
                for label in [*labels, "control"]:
                    samples.append(dict(operation=label, edit=edit, ms=1, size=100000,
                                        read_bytes=12800000 if label != "candidate" else 64,
                                        rss_bytes=1024))
        doc = dict(baseline="a", candidate="b", samples=samples, summary=bench.summary(samples))
        self.assertEqual(validate(doc)["candidate", True]["n"], 20)
        samples[0], samples[1] = samples[1], samples[0]
        with self.assertRaisesRegex(ValueError, "version order"):
            validate(doc)
        del samples[:6]
        with self.assertRaisesRegex(ValueError, "missing pairs"):
            validate(doc)

    def test_paired_cli_protocol(self):
        from report103 import validate
        rows = [dict(operation=f"test_{i % 6}/next/ok", ms=1, size=2, edit=False) for i in range(27)]
        rows += [dict(operation=name, ms=1, size=12, edit=False) for name in ("cold_next", "mode", "next")]
        rows.append(dict(operation="gate_b", ms=1, size=12, edit=False,
                         git_calls=86, cli_calls=5, other_calls=1, test_calls=2, review_schema_loaded=0))
        runs = []
        for i in range(20):
            labels = ["base", "current"] if i % 2 == 0 else ["current", "base"]
            for name in [*labels, "control"]:
                runs.append(dict(pair=i, version=name, samples=rows.copy()))
        doc = dict(engines=dict(base="a", current="b", control="a"), runs=runs)
        self.assertEqual(validate(doc)["current"]["gate_b"]["children"]["median"], 89)
        runs[1]["samples"][-1] = dict(rows[-1], other_calls=0)
        with self.assertRaisesRegex(ValueError, "incomplete flow"):
            validate(doc)
        runs[1]["samples"][-1]["review_schema_loaded"] = 1
        with self.assertRaisesRegex(ValueError, "validator changed"):
            validate(doc)
        for run in runs:
            if run["version"] == "current":
                run["samples"][-1] = runs[1]["samples"][-1]
        self.assertEqual(validate(doc)["current"]["gate_b"]["n"], 20)
        runs[1]["samples"].pop(0)
        with self.assertRaisesRegex(ValueError, "contract mismatch"):
            validate(doc)
        runs[0], runs[1] = runs[1], runs[0]
        with self.assertRaisesRegex(ValueError, "version order"):
            validate(doc)
        del runs[-3:]
        with self.assertRaisesRegex(ValueError, "missing pairs"):
            validate(doc)

    def test_storage_commit_order_is_mandatory(self):
        from report_storage103 import validate
        path = Path(__file__).with_name("disk103") / "storage.json"
        doc = json.loads(path.read_text())
        self.assertEqual(validate(doc)["/tmp"]["input"]["n"], 20)
        io = doc["runs"][0]["io"]
        io[1], io[2] = io[2], io[1]
        with self.assertRaisesRegex(ValueError, "commit sequence"):
            validate(doc)
        io[1], io[2] = io[2], io[1]
        del io[2]
        with self.assertRaisesRegex(ValueError, "commit sequence"):
            validate(doc)
