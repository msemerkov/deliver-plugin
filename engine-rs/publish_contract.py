"""Local bare origin, simulated host receipts and recorded gh/glab responses."""

import hashlib
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import PY, RUST
import intake_contract
from test_chat import ChatFixture
from deliver_engine import decisions, store, measurement

# A successful write can lose its reply. Stop the actual engine, not just its client.
CLIENT = r"""
import json, os, signal, subprocess, sys
from pathlib import Path
root = Path(__file__).parent
tool = Path(sys.argv[0]).name
args = sys.argv[1:]
def fault(stage):
    if (root/"kill").exists() and (root/"kill").read_text()==stage:
        os.kill(os.getppid(),signal.SIGKILL)
        sys.exit(1)
def write(stage):
    with (root/"writes").open("a") as out:
        print(stage,file=out)
    fault("before-"+stage)
if tool=="git-write":
    stage=args[0]
    if stage in ("commit","push"):
        write(stage)
        subprocess.check_call([os.environ["REAL_GIT"],*args])
        fault(stage)
        sys.exit()
    os.execv(os.environ["REAL_GIT"],["git",*args])
sha=subprocess.check_output([os.environ["REAL_GIT"],"rev-parse","HEAD"],text=True).strip()
pr=root/"created"
with (root/"reads").open("a") as out:
    print(json.dumps([tool,*args]),file=out)
def send(data):
    print(json.dumps(data))
    sys.exit()
if (root/"override").exists():
    send(json.loads((root/"override").read_text()))
if args[1]=="create":
    write("request")
    assert not pr.exists()
    pr.write_text(args[args.index("--label")+1])
    fault("request")
    if (root/"lost").exists():
        print("HTTP 503",file=sys.stderr)
        sys.exit(1)
    sys.exit()
if tool=="gh":
    if args[1]=="list":
        send([dict(number=42,headRefOid=sha,isCrossRepository=False)] if pr.exists() else [])
    if args[-1]=="headRefOid,labels":
        fault("verified")
        send(dict(headRefOid=sha,labels=[dict(name=n) for n in pr.read_text().split(",")]))
    if args[1]=="view":
        send(dict(headRefOid=sha,state="OPEN",statusCheckRollup=[]))
else:
    if "merge_requests?" in args[-1]:
        send([dict(iid=42,sha=sha,source_project_id=1,target_project_id=1)] if pr.exists() else [])
    if "/pipelines?" in args[-1]:
        send([])
    if args[-1].endswith("/42"):
        send(dict(sha=sha,target_branch="main",labels=pr.read_text().split(",")))
sys.exit(2)
"""


class Publication(ChatFixture):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.binary = intake_contract.crash_binary()

    def run_cli(self, *args):
        if args[0] == "init":
            args = list(args)
            args[args.index("--forge") + 1] = self.forge
        return super().run_cli(*args)

    def start(self, forge="github", auto=True):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.forge = forge
        self.gate(
            auto_publish=auto,
            labels=["gate-change", "team one"],
            message="fix demo",
            notifications=False,
        )
        self.send(self.gate_view["chat_replies"]["approve"])
        self.ready = store.load(store.STATE)
        self.assertEqual(self.ready["step"], "publish")
        self.initial = store.STATE.read_bytes()
        self.prev = self.git("rev-parse", "HEAD")
        self.tools = self.root / "tools"
        self.tools.mkdir()
        os.environ.update(
            REAL_GIT=shutil.which("git"),
            GIT_AUTHOR_DATE="2025-01-01T00:00:00Z",
            GIT_COMMITTER_DATE="2025-01-01T00:00:00Z",
        )
        wrapper = self.tools / "git"
        wrapper.write_text("""#!/bin/sh
case "$1" in
    push|commit) exec "${0%/*}/git-write" "$@" ;;
    ls-remote)
        "$REAL_GIT" "$@" || exit 1
        if [ -f "${0%/*}/switch-after-lookup" ] && [ -f "${0%/*}/reads" ]; then
            "$REAL_GIT" remote set-url origin "$OTHER_ORIGIN" || exit 1
        fi
        exit 0 ;;
    *) exec "$REAL_GIT" "$@" ;;
esac
""")
        wrapper.chmod(0o700)
        for tool in ("git-write", "gh", "glab"):
            p = self.tools / tool
            p.write_text("#!" + sys.executable + " -I\n" + CLIENT)
            p.chmod(0o700)
        self.ship = [
            "ship",
            "--polls",
            "1",
            "--flow",
            self.ready["flow_id"],
            "--rev",
            str(self.ready["revision"]),
        ]
        self.event = ["event", "published", *self.ship[3:], "--id", "pub"]

    def invoke(self, binary, args, kill=None, tty=False):
        env = dict(os.environ, PATH=str(self.tools) + os.pathsep + os.environ["PATH"])
        fault = self.tools / "kill"
        if kill:
            fault.write_text(kill)
        cmd = self.host_command(PY, *args) if binary == PY else [binary, *args]
        if binary == self.binary:
            cmd = [binary, "--ignored", "--exact", "publication_replay", "--nocapture"]
        try:
            if tty:
                a, b = pty.openpty()
                try:
                    with subprocess.Popen(cmd, stdin=b, stderr=b, stdout=subprocess.PIPE, env=env) as p:
                        os.write(a, ("published " + decisions.token(self.ready) + "\n").encode())
                        out = p.communicate(timeout=40)[0]
                        self.assertEqual(p.returncode, 0, out)
                        return json.loads(out)
                finally:
                    os.close(a)
                    os.close(b)
            proc = subprocess.run(
                cmd, input=json.dumps(args), capture_output=True, env=env, text=True, timeout=45
            )
            if kill:
                self.assertEqual(proc.returncode, -signal.SIGKILL, proc)
                return
            self.assertIn(proc.returncode, (0, 1), proc)
            if binary == self.binary:
                return json.loads(proc.stdout.split("PUBLICATION ")[1].splitlines()[0])
            return json.loads(proc.stderr if proc.returncode else proc.stdout)
        finally:
            fault.unlink(missing_ok=True)

    def test_denied(self):
        self.start(auto=False)
        for args, reason in [
            (self.ship, "chat_publication_not_authorized"),
            (self.event, "operator_terminal_required"),
        ]:
            for binary in (PY, RUST):
                self.assertEqual(self.invoke(binary, args)["reason"], reason)
                self.assertEqual(store.STATE.read_bytes(), self.initial)
                self.assertFalse((self.tools / "writes").exists())

    def check_once(self):
        self.assertEqual((self.tools / "writes").read_text().splitlines(), ["commit", "push", "request"])
        self.assertEqual(self.git("rev-list", "--count", "main..HEAD"), "1")
        self.assertEqual(
            self.git("rev-parse", "HEAD"), self.git("rev-parse", "feature/demo", cwd=self.remote)
        )
        s = store.load(store.STATE)
        self.assertEqual(sum(r["type"] == "published" for r in s["journal"]), 1)
        self.assertEqual(s["mr_id"], "42")
        self.assertIsNone(s["publication"]["intent"])
        self.assertEqual(json.loads((self.data / "progress.json").read_bytes()), store.progress(s))
        self.assertEqual(
            json.loads(next((self.main / ".git/deliver-metrics").glob("*.json")).read_bytes()),
            measurement.project(s),
        )
        self.assert_main_intact()

    def compare(self, forge, terminal=False):
        self.start(forge, auto=not terminal)

        def run(binary):
            out = self.invoke(binary, self.event if terminal else self.ship, tty=terminal)
            self.assertEqual(out.get("step"), "ci", out)
            self.check_once()
            state = store.load(store.STATE)
            for row in state["journal"][len(self.ready["journal"]) :]:
                row.pop("at")
            return out, state, (self.tools / "reads").read_text()

        expected = run(PY)
        # Rewind only this disposable linked worktree and its isolated bare origin.
        self.git("update-ref", "-d", "refs/heads/feature/demo", cwd=self.remote)
        self.git("update-ref", "HEAD", self.prev)
        self.git("read-tree", self.prev)
        for name in ("writes", "reads", "created"):
            (self.tools / name).unlink()
        store.STATE.write_bytes(self.initial)
        actual = run(RUST if terminal else self.binary)
        for reference, observed in zip(expected, actual):
            self.assertEqual(reference, observed)
        if terminal:
            self.assertTrue(self.invoke(RUST, self.event)["duplicate"])
        else:
            self.assertEqual(self.invoke(RUST, self.ship)["reason"], "stale_ship_request")
        self.check_once()

    def test_ship_github(self):
        self.compare("github")

    def test_ship_gitlab(self):
        self.compare("gitlab")

    def test_terminal(self):
        self.compare("github", True)

    def test_terminal_origin_changed_while_confirming(self):
        self.start(auto=False)
        other = self.root / "other.git"
        self.git("clone", "--bare", str(self.remote), str(other))
        before = store.STATE.read_bytes()
        index = self.git("write-tree")
        env = dict(os.environ, PATH=str(self.tools) + os.pathsep + os.environ["PATH"])
        answer = ("published " + decisions.token(self.ready)).encode()
        a, b = pty.openpty()
        try:
            with subprocess.Popen([RUST, *self.event], stdin=b, stderr=b, stdout=subprocess.PIPE, env=env) as p:
                try:
                    prompt = b""
                    while answer not in prompt:
                        self.assertTrue(select.select([a], [], [], 15)[0], prompt)
                        prompt += os.read(a, 2048)
                    self.git("remote", "set-url", "origin", str(other))
                    os.write(a, answer + b"\n")
                    out = p.communicate(timeout=40)[0]
                    self.assertEqual(p.returncode, 1, out)
                    reply = b""
                    while b"publication_origin_changed" not in reply:
                        self.assertTrue(select.select([a], [], [], 5)[0], reply)
                        chunk = os.read(a, 4096)
                        self.assertTrue(chunk, reply)
                        reply += chunk
                finally:
                    p.kill()
        finally:
            os.close(a)
            os.close(b)
        self.assertEqual(store.STATE.read_bytes(), before)
        self.assertEqual(self.git("write-tree"), index)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.prev)
        self.assertFalse((self.tools / "writes").exists())
        for remote in (self.remote, other):
            self.assertEqual(self.git("ls-remote", str(remote), "refs/heads/feature/demo"), "")

    def recovery(self, stage, first, second, forge="github"):
        self.start(forge)
        self.invoke(first, self.ship, kill=stage)
        state = store.load(store.STATE)
        self.assertEqual(state["publication"]["intent"], stage.removeprefix("before-"))
        self.assertEqual(state["journal"], self.ready["journal"])
        if stage.startswith("before-"):
            old = store.STATE.read_bytes()
            writes = (self.tools / "writes").read_bytes()
            error = {
                "before-commit": "commit not confirmed; inspect local history",
                "before-push": "push not confirmed; inspect origin before retry",
                "before-request": "request creation not confirmed; inspect forge",
            }[stage]
            for binary in (second, first):
                self.assertEqual(self.invoke(binary, self.ship)["reason"], error)
                self.assertEqual(store.STATE.read_bytes(), old)
                self.assertEqual((self.tools / "writes").read_bytes(), writes)
        else:
            result = self.invoke(second, self.ship)
            self.assertEqual(result.get("step"), "ci", result)
            self.check_once()

    def test_resume_recover(self):
        self.start()
        self.invoke(PY, self.ship, kill="request")
        before = store.STATE.read_bytes()
        os.environ["DELIVER_SESSION_ID"] = "new-owner"

        def recover(binary):
            out = self.invoke(binary, ["resume"])
            self.assertEqual(out.get("step"), "ci", out)
            self.check_once()
            state = store.load(store.STATE)
            self.assertEqual(state["session_id"], "new-owner")
            self.assertEqual(
                state["journal"][-1]["event_id"], f"recover-published-{self.ready['revision']}"
            )
            state["journal"][-1].pop("at")
            return out, state

        expected = recover(PY)
        store.STATE.write_bytes(before)
        self.assertEqual(recover(self.binary), expected)

    def test_resume_no_intent(self):
        self.start()
        before = store.load(store.STATE)
        for binary in (PY, self.binary):
            self.assertEqual(self.invoke(binary, ["resume"])["step"], "publish")
            self.assertEqual(store.load(store.STATE)["journal"], before["journal"])
            self.assertFalse((self.tools / "writes").exists())

    def test_resume_without_receipt(self):
        self.start()
        self.invoke(self.binary, self.ship, kill="push")
        (self.root / ".claude/projects/demo/primary.jsonl").unlink()
        before = store.load(store.STATE)
        for binary in (PY, self.binary):
            self.assertEqual(self.invoke(binary, ["resume"])["step"], "publish")
            self.assertEqual(store.load(store.STATE)["publication"], before["publication"])
            self.assertEqual((self.tools / "writes").read_text().splitlines(), ["commit", "push"])

    def test_commit(self):
        self.recovery("commit", self.binary, self.binary)

    def test_push(self):
        self.recovery("push", PY, self.binary)

    def test_request(self):
        self.recovery("request", self.binary, PY)

    def test_mr(self):
        self.recovery("request", self.binary, self.binary, "gitlab")

    def test_uncertain_commit(self):
        self.recovery("before-commit", self.binary, PY)

    def test_uncertain_push(self):
        self.recovery("before-push", self.binary, PY)

    def test_origin_changed_during_last_remote_read(self):
        self.start()
        other = self.root / "other.git"
        self.git("clone", "--bare", str(self.remote), str(other))
        os.environ["OTHER_ORIGIN"] = str(other)
        switch = self.tools / "switch-after-lookup"
        switch.touch()
        result = self.invoke(self.binary, self.ship)
        self.assertEqual(self.git("remote", "get-url", "origin"), str(other))
        writes = self.tools / "writes"
        self.assertEqual(writes.read_text().splitlines(), ["commit", "push"])
        self.assertEqual(result["reason"], "publication_origin_changed")
        state = store.load(store.STATE)
        self.assertEqual(state["publication"]["intent"], "request")
        self.assertEqual(state["journal"], self.ready["journal"])
        before = store.STATE.read_bytes()
        switch.unlink()
        self.git("remote", "set-url", "origin", str(self.remote))
        retry = self.invoke(self.binary, self.ship)
        self.assertEqual(retry["reason"], "request creation not confirmed; inspect forge")
        self.assertEqual(writes.read_text().splitlines(), ["commit", "push"])
        self.assertEqual(store.STATE.read_bytes(), before)

    def test_uncertain_creation(self):
        self.recovery("before-request", self.binary, PY, "gitlab")

    def manual(self, forge):
        self.start(forge, auto=False)
        self.git("add", "product")
        self.git("commit", "-m", "operator")
        self.git("push", "origin", "HEAD:refs/heads/feature/demo")
        head = self.git("rev-parse", "HEAD")
        args = [*self.event, "--mr-id", "42"]
        self.assertFalse((self.tools / "writes").exists())

        def rejected(reason):
            for binary in (PY, RUST):
                self.assertEqual(self.invoke(binary, args)["reason"], reason)
                self.assertEqual(store.STATE.read_bytes(), self.initial)

        same = (
            dict(number=42, headRefOid=head, isCrossRepository=False)
            if forge == "github"
            else dict(iid=42, sha=head, source_project_id=1, target_project_id=1)
        )
        fork = (
            dict(same, isCrossRepository=True) if forge == "github" else dict(same, source_project_id=2)
        )
        stale = dict(same, headRefOid=self.prev, sha=self.prev)
        for rows, reason in [
            ([same, same], "ambiguous pull requests"),
            ([fork], "unexpected request"),
            ([stale], "request head mismatch"),
        ]:
            (self.tools / "override").write_text(json.dumps(rows))
            rejected(reason)
        (self.tools / "override").unlink()
        (self.tools / "created").write_text("gate-change")
        rejected("missing request labels")
        (self.tools / "created").write_text("gate-change,team one")

        def verify(binary):
            out = self.invoke(binary, args)
            self.assertEqual(out.get("step"), "ci", out)
            s = store.load(store.STATE)
            s["journal"][-1].pop("at")
            self.assertEqual(s["journal"][-1]["source"], "operator")
            if binary == RUST:
                # The 2.8 oracle had no origin binding for manual publication.
                self.assertEqual(s.pop("ci_origin"), hashlib.sha256(str(self.remote).encode()).hexdigest())
            return out, s

        expected = verify(PY)
        store.STATE.write_bytes(self.initial)
        self.assertEqual(expected, verify(RUST))
        before = store.STATE.read_bytes()
        self.git("remote", "set-url", "origin", "other.git")
        state = store.load(store.STATE)
        args = ["event", "ci", "--id", "sample", "--flow", state["flow_id"], "--rev", str(state["revision"])]
        self.assertEqual(self.invoke(RUST, args)["reason"], "publication_origin_changed")
        self.assertEqual(store.STATE.read_bytes(), before)
        self.assertFalse((self.tools / "writes").exists())
        self.assert_main_intact()

    def test_operator_pr(self):
        self.manual("github")

    def test_operator_mr(self):
        self.manual("gitlab")

    def test_stale(self):
        self.start()
        self.assertEqual(self.invoke(RUST, self.ship)["reason"], "chat_publication_not_authorized")
        self.assertEqual(
            self.invoke(RUST, [*self.ship, "--polls", "241"])["reason"], "invalid_ship_options"
        )
        self.assertEqual(self.invoke(RUST, ["--shadow", *self.ship])["reason"], "invalid_ship_options")
        for binary in (PY, self.binary):
            (self.wt / "product").write_text("unapproved")
            self.assertEqual(self.invoke(binary, self.ship)["reason"], "stale_snapshot")
            (self.wt / "product").write_text("updated")
            changed = dict(self.ready, config=dict(self.ready["config"], message="unapproved"))
            store.persist(changed)
            self.assertEqual(self.invoke(binary, self.ship)["reason"], "chat_publication_not_authorized")
            store.STATE.write_bytes(self.initial)
        self.assertFalse((self.tools / "writes").exists())

    def test_private(self):
        self.start()
        self.git("add", "-f", ".agents/deliver/plan.md")
        for binary in (PY, self.binary):
            self.assertEqual(self.invoke(binary, self.ship)["reason"], "private files staged")
        self.assertFalse((self.tools / "writes").exists())

    def test_ship_after_publication(self):
        self.start()
        out = self.invoke(self.binary, self.event)
        self.assertEqual(out.get("step"), "ci", out)
        before = store.STATE.read_bytes()
        args = ["--compact", *self.ship[:-1], str(out["revision"])]
        expected = self.invoke(PY, args)
        store.STATE.write_bytes(before)
        actual = self.invoke(RUST, args)
        self.assertEqual(expected, actual)
        self.assertEqual(actual["ci_status"], "running")
        self.check_once()

    def test_lost_reply(self):
        self.start()
        (self.tools / "lost").touch()
        result = self.invoke(self.binary, self.ship)
        self.assertEqual(result["reason"], "gh pr failed; verify remote state")
        self.assertEqual(store.load(store.STATE)["publication"]["intent"], "request")
        self.assertEqual(self.invoke(self.binary, self.ship)["step"], "ci")
        self.check_once()

    def test_verified_before_journal(self):
        self.start()
        self.invoke(self.binary, self.ship, kill="verified")
        state = store.load(store.STATE)
        self.assertIsNone(state["publication"]["intent"])
        self.assertEqual(state["publication"]["mr_id"], "42")
        self.assertEqual(state["journal"], self.ready["journal"])
        self.assertEqual(self.invoke(self.binary, self.ship)["step"], "ci")
        self.check_once()

    def test_remote_disappears(self):
        self.start()
        self.invoke(self.binary, self.ship, kill="request")
        self.git("update-ref", "-d", "refs/heads/feature/demo", cwd=self.remote)
        for binary in (self.binary, PY):
            self.assertEqual(
                self.invoke(binary, self.ship)["reason"],
                "push not confirmed; inspect origin before retry",
            )
        self.assertEqual((self.tools / "writes").read_text().splitlines(), ["commit", "push", "request"])
        self.assertEqual(store.load(store.STATE)["journal"], self.ready["journal"])


if __name__ == "__main__":
    unittest.main()
