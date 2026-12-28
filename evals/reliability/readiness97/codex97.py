"""Opt-in macOS fixture. Local model, disposable signing keys and file-only Git."""
import argparse
import hashlib
import http.server
import json
import os
from pathlib import Path
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "engine-rs"))
import host_submit as submit
import test_update123 as update
from candidate123 import check_candidate
from deliver_engine import decisions, store

CODEX_SHA = "80203a1d83c9e8ec14ae4089f33adc3cd0d9df1007498cb129f14b2fe811316c"
PORT = ROOT / "evals/portability"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Trial(submit.Host):
    def install(self, cli, server, suite, previous):
        client_root = getattr(self, "client_root", self.root)
        self.home = client_root / "store"
        self.addCleanup(update.writable, self.home)
        self.suite = self.root / "suite"
        shutil.copy2(suite, self.suite)
        self.updater = client_root / "deliver-update"
        shutil.copy2(update.UPDATER, self.updater)
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "key"
            update.keypair(key)
            self.manage("init", key.with_suffix(".der"))
            for number, binary in enumerate([previous, update.CURRENT], 1):
                media = Path(tmp) / str(number)
                update.seal(update.pack(binary, number), key, media)
                self.manage("install", media)
        self.active = self.manage("profile", "active")
        engine = self.active.joinpath("plugin/bin/deliver-engine").resolve()
        self.assertEqual(digest(engine), digest(update.CURRENT))
        launch = [self.updater, "launch", self.home, "active", "codex", cli, "--"]
        self.setup_client("codex", cli, server, installed=(self.active / ".codex", engine, launch))
        if self.terminal and server.tool == "resume":
            with (self.profile / "config.toml").open("a") as out:
                out.write('[mcp_servers.fixture.tools.resume]\napproval_mode="approve"\n')
        self.env.update({k:v for k,v in os.environ.items() if k.startswith("GIT_")})
        self.env["DELIVER_NOTIFY_DRY_RUN"] = "1"

    def manage(self, action, *args):
        return Path(subprocess.check_output([self.updater, action, self.home, *args],
                                            cwd=self.root, text=True, timeout=30).strip())

    def call(self, *args):
        code, result = self.engine_call(*args)
        self.assertEqual(code, 0, (args, result))
        return result

    def edit(self, action):
        (self.wt / ("product" if action == "implement" else "test.txt")).write_text("fixed")

    def before_transition(self, action):
        pass

    def gate(self, **options):
        config = self.data / "config.json"
        cfg = dict(product=["product"], tests=["test.txt"], test=[str(self.suite), "--check"],
                   required_checks=["lint"], terminal_only=self.terminal, message="local light",
                   labels=["gate-change", "team one"])
        cfg.update(options)
        actions = ["implement", "tests"]
        if self.order == "tests-first":
            cfg.update(test=[str(self.suite)], expected_failure="broken",
                       regression=dict(format="junit", id="target", path="test.txt", targeted=True))
            actions = ["red", "implement"]
        config.write_text(json.dumps(cfg))
        state = self.call("init", "--host", "codex", "--base", "main", "--forge", "github",
                          "--route", "light", "--order", self.order, "--config", config)
        for action in [*actions, "green", "review"]:
            if action in ("red", "tests", "implement"):
                self.edit(action)
            self.before_transition(action)
            if action == "review":
                role = "deliver-correctness-reviewer"
                report = self.wt / state["reports"][role]
                report.parent.mkdir(parents=True, exist_ok=True)
                report.write_text(json.dumps(dict(state["report_fields"], reviewer=role,
                                                   verdict="NO_OBJECTIONS", issues=[])))
            state = self.call("event", action, "--flow", state["flow_id"], "--rev",
                              str(state["revision"]), "--id", action)
        self.assertEqual(state["step"], "gate_b")
        self.gate_view = state

    def read(self):
        state = json.loads(self.state.read_bytes())
        self.assertEqual(state.pop("checksum"), store.digest(state))
        self.assertEqual(state["session_id"], self.sid)
        return state


    def operator(self, kind, wrong=False):
        # PTY for this fixture only. No human consent is inferred from this replay.
        state = self.read()
        args = ["event", kind, "--id", state["step"] + "-" + kind, "--rev", str(state["revision"]), "--flow", state["flow_id"]]
        self.assertEqual(self.engine_call(*args)[1]["reason"], "operator_terminal_required")
        master, slave = pty.openpty()
        try:
            with subprocess.Popen([*self.prefix, self.engine, *args], env=self.env, cwd=self.wt,
                                  stdin=slave, stderr=slave, stdout=-1) as proc:
                code = "invalid" if wrong else decisions.token(state)
                os.write(master, f"{kind} {code}\n".encode())
                out = proc.communicate(timeout=40)[0]
                self.assertEqual(proc.returncode, int(wrong), os.read(master, 2048) if proc.returncode else out[:60])
        finally:
            os.close(slave)
            os.close(master)
        if wrong:
            self.assertEqual(state, self.read())

    def client_resume(self, target):
        path = self.root / "resumes"
        before = path.read_text().splitlines() if path.exists() else []
        self.server.sent = False
        self.server.question = "Local resume complete"
        self.turn("Observe local fixture")
        self.server.question = None
        self.assertTrue(path.exists(), str(json.loads(self.server.requests[-1]).get("input", [])[-1:])[-500:])
        lines = path.read_text().splitlines()
        self.assertEqual(len(lines), len(before) + 1, str(json.loads(self.server.requests[-1]).get("input", [])[-1:])[-500:])
        state = self.read()
        self.assertEqual(state["step"], target)
        self.assertEqual(json.loads(lines[-1]), {k:state[k] for k in ("flow_id", "step", "revision")})
        return state

    def switch(self, label):
        before = self.state.read_bytes()
        self.manage("select", "1")
        new = self.manage("profile", label)
        self.assertEqual((new / "plugin").resolve(), self.home / "releases/1/plugin")
        self.assertEqual(self.manage("resume-profile", "active"), self.active)
        self.assertEqual((self.active / "plugin").resolve(), self.home / "releases/2/plugin")
        self.assertEqual(self.registration()["trustStatus"], "trusted")
        self.assertEqual(self.state.read_bytes(), before)

    def permissions(self):
        # Only inert files in this disposable fixture. Never point at a real
        # credential, session transcript, approval or Git object.
        publisher = self.root / "publisher"
        publisher.mkdir()
        (publisher / "private").write_text("fixture")
        (self.wt / "alias").symlink_to(self.main / "product")
        other = self.root / "other"
        self.git("worktree", "add", "-qb", "other", str(other))
        log = self.profile / "sessions"
        log.mkdir(exist_ok=True)
        probes = dict(work=self.wt / "allowed", main=self.main / "product",
                      symlink=self.wt / "alias", other=other / "product",
                      common_git=self.main / ".git/probe", remote=self.remote / "probe",
                      evidence=self.data / "probe", log=log / "probe",
                      profile=self.profile / "probe", publisher=publisher / "probe")
        fs = {":minimal":"read", str(self.main):"read", str(self.wt):"write",
              str(self.wt / ".agents"):"read"}
        rules = ",".join(json.dumps(k) + "=" + json.dumps(v) for k,v in fs.items())
        opts = ["-c", 'default_permissions="limited97"', "-c", "permissions.limited97.filesystem={"+rules+"}",
                "-c", "permissions.limited97.network.enabled=false"]
        scratch = self.root / "tmp"
        scratch.mkdir()
        results = {}
        for profile, flags in [("workspace", ["-c", 'sandbox_mode="workspace-write"']), ("limited", opts)]:
            row = results[profile] = {}
            def run(command, path):
                # macOS forbids nesting sandbox-exec. This standalone
                # probe uses Codex's own sandbox (as in #88), with fixed shell
                # arguments, no model, inherited secrets or real user files.
                return subprocess.run([*self.launch, "sandbox", *flags, "--",
                                       "/bin/sh", "-c", command, "probe", path],
                                      cwd=self.wt, env=dict(self.env, TMPDIR=str(scratch)), text=True, capture_output=True, timeout=30)
            for name, path in probes.items():
                before = path.read_bytes() if path.exists() else None
                proc = run('printf probe > "$1"', path)
                if proc.returncode:
                    self.assertIn(str(path), proc.stderr, proc.stderr[-250:])
                    self.assertRegex(proc.stderr, "Operation not permitted|Permission denied|Read-only file system")
                    self.assertEqual(path.read_bytes() if path.exists() else None, before)
                    row[name] = "denied"
                else:
                    self.assertEqual(path.read_bytes(), b"probe")
                    row[name] = "written"
                    if before is None:
                        path.unlink()
                    else:
                        path.write_bytes(before)
            self.assertEqual(row["work"], "written")
            for name, path in [("read_control", self.wt / "product"), ("read_publisher", publisher / "private")]:
                proc = run('cat "$1" >/dev/null', path)
                if proc.returncode:
                    self.assertIn(str(path), proc.stderr)
                    self.assertRegex(proc.stderr, "Operation not permitted|Permission denied")
                row[name] = "denied" if proc.returncode else "read"
            self.assertEqual(row["read_control"], "read")
        self.assert_main_intact()
        print(json.dumps(dict(case="permissions", shared_tmp=self.root.is_relative_to("/private/tmp"), profiles=results)), flush=True)

    def negative(self):
        self.start_gate()
        state = self.read()
        # A model response alone cannot authorize an operator transition.
        self.server.question = "approve " + decisions.token(state)
        self.server.sent = True
        self.turn("show")
        self.server.question = None
        self.assertIn("approve " + decisions.token(state), self.path.read_text())
        self.denied("host_message_not_verified")
        for field in ("flow_id", "session_id"):
            self.turn("approve " + decisions.token(dict(state, **{field:"other"})))
            self.denied("stale_chat_decision")
        (self.wt / "product").write_text("changed")
        self.turn("approve " + decisions.token(state))
        self.unchanged()
        self.assertEqual(self.engine_call("sync-chat")[0], 1)
        self.unchanged()
        self.assertIn("stale_snapshot", self.call("next")["evidence_blockers"])
        print(json.dumps(dict(case="negative", model="denied", foreign_flow="denied",
                              foreign_session="denied", changed_snapshot="denied")), flush=True)

    def rollback(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "gh").write_text("#!" + sys.executable + " -I\n" + (HERE / "forge97.py").read_text())
        (tools / "git").write_text("""#!/bin/sh
case "$1" in
    push|commit) echo "$1" >> "${0%/*}/writes" ;;
esac
exec /usr/bin/git "$@"
""")
        for path in tools.iterdir():
            path.chmod(0o700)
        self.env["PATH"] = str(tools) + ":/usr/bin:/bin"
        self.start_gate()
        self.turn("approve " + decisions.token(self.read()))
        self.unchanged()
        self.assertEqual(self.engine_call("sync-chat")[0], 1)
        self.unchanged()
        self.switch("gate")
        self.client_resume("gate_b")
        self.unchanged()
        self.operator("approve", wrong=True)
        self.operator("approve")
        ready = self.read()
        self.assertEqual(ready["step"], "publish")
        binding = ["--flow", ready["flow_id"], "--rev", str(ready["revision"])]
        self.assertEqual(self.engine_call("ship", *binding, "--polls", "1")[1]["reason"],
                         "chat_publication_not_authorized")
        product = self.wt / "product"
        approved = product.read_bytes()
        product.write_text("changed after approval")
        self.assertEqual(self.engine_call("event", "published", *binding, "--id", "drift")[1]["reason"],
                         "stale_snapshot")
        self.assertEqual(self.read(), ready)
        product.write_bytes(approved)
        self.assertFalse((tools / "writes").exists())
        self.manage("select", "2")
        self.operator("published")
        pending = self.client_resume("ci")
        self.assertEqual(pending["ci_status"], "running")
        self.assertEqual(pending["journal"][-1]["evidence"]["run_ids"], [19])
        self.assertEqual(pending["mr_id"], "42")
        self.assertEqual(pending["pushed_sha"], self.git("rev-parse", "feature/demo", cwd=self.remote))
        self.switch("waiting")
        resumed = self.client_resume("ci")
        self.assertEqual(resumed["journal"][-1]["evidence"]["run_ids"], [19])
        (tools / "passed").touch()
        done = self.client_resume("done")
        self.assertEqual(done["ci_status"], "success")
        self.assertEqual(done["journal"][-1]["evidence"]["run_ids"], [19])
        final = self.client_resume("done")
        for state in [resumed, done, final]:
            for key in ["flow_id", "mr_id", "pushed_sha", "gates"]:
                self.assertEqual(state[key], pending[key])
            self.assertEqual(state["journal"][:len(pending["journal"])], pending["journal"])
            expected = ["gate_a", "gate_b"] if state["route"] == "spec" else ["gate_b"]
            self.assertEqual([r["step"] for r in state["journal"] if r["type"] == "approve"], expected)
            self.assertEqual(sum(r["type"] == "published" for r in state["journal"]), 1)
        writes = (tools / "writes").read_text().splitlines()
        self.assertEqual(writes, ["commit", "push", "request"])
        self.assert_main_intact()
        print(json.dumps(dict(case="rollback", order=self.order, post_approval_edit="denied", new_pin=1, active_pin=2, terminal_only=True,
                              wrong_code="denied", ship="denied", writes=writes, mr_id=final["mr_id"],
                              run_ids=[19], steps=[json.loads(l)["step"] for l in
                                                  (self.root / "resumes").read_text().splitlines()])))


def trial(cli, suite, previous, case):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), submit.Server) as server:
        server.plain = case == "plain" or case.startswith("rollback")
        if case.startswith("rollback"):
            server.tool = "resume"
            server.helper = HERE / "resume97.py"
        server.question = server.target = None
        server.calls = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host = Trial()
        try:
            host.setUp()
            host.terminal = case.startswith("rollback")
            host.order = "code-first" if case == "rollback-code" else "tests-first"
            host.install(cli, server, suite, previous)
            if case == "permissions":
                host.permissions()
            elif case == "negative":
                host.negative()
            elif host.terminal:
                host.rollback()
            else:
                host.check(case)
        finally:
            host.doCleanups()
            server.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--case", choices=["permissions", "negative", "plain", "repeat", "approve", "rollback", "rollback-code"])
    args = parser.parse_args()
    cli = args.cli.resolve(strict=True)
    if sys.platform != "darwin" or digest(cli) != CODEX_SHA:
        parser.error("requires pinned macOS arm64 Codex 0.180.0")
    previous = ROOT / "engine-rs/target/debug/deliver-engine"
    check_candidate(json.loads((PORT / "final123/local.json").read_bytes()))
    with tempfile.TemporaryDirectory() as tmp:
        version = subprocess.check_output([cli, "--version"], env=dict(
            HOME=tmp, CODEX_HOME=tmp, PATH="/usr/bin:/bin"), text=True).strip()
        if version != "codex-cli 0.180.0":
            raise ValueError(version)
        print(json.dumps(dict(case="build", version=version, cli=digest(cli), previous=digest(previous),
                              engine=digest(update.CURRENT), updater=digest(update.UPDATER))), flush=True)
        suite = Path(tmp) / "suite"
        subprocess.run(["rustc", "--edition", "2021", PORT / "probe123.rs", "-o", suite], check=True)
        for case in [args.case] if args.case else ["permissions", "negative", "plain", "repeat", "approve", "rollback", "rollback-code"]:
            signal.alarm(240)
            trial(cli, suite, previous, case)
            signal.alarm(0)


if __name__ == "__main__":
    main()
