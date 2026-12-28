"""Offline dependency audit for the experimental Rust CLI. No installation or publication."""

import argparse
import json
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import shlex
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stage123 import stage, verify_tree

ROOT = Path(__file__).resolve().parents[2]


def check(binary, probe, sentinels, legacy):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        main, wt, tools = [root / n for n in ("main", "work", "tools")]
        main.mkdir()
        tools.mkdir()
        (tools / "git").symlink_to(shutil.which("git"))
        log = root / "sentinels"
        if sentinels:
            for name in ("python", "python3", "bash", "sh", "jq"):
                (tools / name).symlink_to(probe)
        dest = root / "operator's package"
        # Staging happens on the build host. Only the resulting files reach the destination.
        staging = root / "build"
        stage(binary, staging, dest)
        staging.rename(dest)
        verify_tree(dest, dest)
        engine = dest / "plugin/bin/deliver-engine"
        package = engine.parent.parent
        artifact = engine.read_bytes()
        for marker in (
            b"import ast,sys",
            b"import json, os, runpy",
            b"scripts/install.sh",
            b"hooks/chat-gate.py",
        ):
            assert marker not in artifact, marker
        for path in dest.rglob("*"):
            assert path.resolve().is_relative_to(dest)
            assert path.suffix not in {".sh", ".py", ".pyc"}
        for path in (
            dest / "kimi/skills/deliver",
            dest / "codex/skills/deliver",
            dest / "antigravity",
        ):
            assert (path / "bin/deliver-engine").samefile(engine)
        assert len(list((dest / "antigravity/agents").glob("*.md"))) == 5
        manifest = json.loads((package / "hooks/hooks.json").read_text())["hooks"]
        for name, cmd in (
            ("PreToolUse", "guard-main-checkout"),
            ("SubagentStop", "subagent-stop"),
            ("SessionStart", "session-env"),
            ("UserPromptSubmit", "chat-gate claude"),
        ):
            assert shlex.split(manifest[name][0]["hooks"][0]["command"]) == [
                str(engine),
                *cmd.split(),
            ]
        assert shlex.split(
            json.loads((dest / "statusline.json").read_text())["statusLine"]["command"]
        ) == [str(engine), "statusline"]
        suite = root / "suite"
        shutil.copy2(probe, suite)
        env = dict(
            PATH=str(tools),
            HOME=str(root),
            TMPDIR=str(root),
            AUDIT_LOG=str(log),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file",
            GIT_TERMINAL_PROMPT="0",
            DELIVER_SESSION_ID="fixture",
            DELIVER_NOTIFY_DRY_RUN="1",
        )

        def git(*args):
            subprocess.run(
                ["git", *args],
                env=env,
                cwd=main,
                check=True,
                capture_output=True,
                timeout=15,
            )

        git("init", "-qb", "main")
        (main / ".gitignore").write_text(".agents/\n")
        (main / "product").write_text("initial")
        git("add", ".")
        git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "seed",
        )
        git("worktree", "add", "-qb", "feature/demo", str(wt))
        (main / "product").write_text("unsaved")
        data = wt / ".agents/deliver"
        data.mkdir(parents=True)
        (data / "plan.md").write_text("fixture")
        cfg = dict(
            product=["product"],
            tests=["test.txt"],
            test=[str(suite)],
            expected_failure="broken",
            regression=dict(
                format="junit", id="target", path="test.txt", targeted=True
            ),
        )
        if legacy:
            cfg.pop("regression")
            cfg.update(tests=["test.py"], test=["python3", "test.py"])
        config = root / "config.json"
        config.write_text(json.dumps(cfg))
        calls = []

        def run(*args, event=None, code=0, **extra):
            calls.append(args[0])
            p = subprocess.run(
                [engine, *args],
                cwd=wt,
                env=dict(env, **extra),
                text=True,
                input=json.dumps(event) if event else "",
                capture_output=True,
                timeout=20,
            )
            if p.returncode != code:
                raise RuntimeError(
                    (args, p.returncode, p.stdout[-400:], p.stderr[-400:])
                )
            text = p.stderr if code else p.stdout
            return json.loads(text) if text.startswith("{") else text

        def attempts():
            return log.read_text().splitlines() if log.exists() else []

        run("mode")
        run("steps", "light", "tests-first")
        for tool in (
            "notify-gate",
            "merge-review-reports",
            "validate-review-json",
            "lint-spec",
        ):
            assert run(tool, code=2 if tool == "lint-spec" else 1).startswith(
                "Usage: deliver-engine " + tool + " "
            )
        native = run("doctor", "--native")
        assert native["local_tools"] and run("doctor") == native
        assert not {"python3", "jq", "bash"} & native["checks"].keys()
        assert "DRY_RUN: github 17 interval=60 max=120" in run(
            "watch-pipeline", "github", "17", DELIVER_WATCH_DRY_RUN="1"
        )
        assert run("doctor", CLAUDE_PLUGIN_ROOT=str(package))["client_ready"]
        codex = run("doctor", CODEX_HOME=str(dest / "codex"))
        assert codex["codex_skill"]["status"] == "match"
        assert codex["codex_hook"]["status"] == "unknown" and not codex["client_ready"]
        hooks = dest / "codex/hooks.json"
        original = hooks.read_bytes()
        old = json.loads(original)
        old["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"] = shlex.join(
            ["python3", "-I", str(package / "hooks/chat-gate.py"), "codex"]
        )
        hooks.write_text(json.dumps(old))
        assert (
            run("doctor", CODEX_HOME=str(dest / "codex"))["codex_hook"]["status"]
            == "not_registered"
        )
        hooks.write_bytes(original)
        env.update(CODEX_HOME=str(dest / "codex"), CODEX_THREAD_ID="fixture")
        args = (
            "--host",
            "codex",
            "--config",
            config,
            "--base",
            "main",
            "--route",
            "light",
            "--order",
            "tests-first",
        )
        if legacy:
            for cmd in ("profile", "init"):
                result = run(cmd, *args, code=1)
                assert result["reason"] == "regression_report_required", result
                assert result["diagnostic"]["next_action"] == "configure_regression_report"
                assert not (data / "state.json").exists()
            assert not attempts()
            return dict(
                profile="python-script",
                sentinels=sentinels,
                rejected_before_init=True,
                attempts=attempts(),
            )
        run("profile", *args)
        view = run("init", *args)

        def advance(kind, code=0):
            return run(
                "event",
                kind,
                "--flow",
                view["flow_id"],
                "--rev",
                str(view["revision"]),
                "--id",
                kind,
                code=code,
            )

        assert not attempts(), attempts()
        (wt / "test.txt").write_text("fixed")
        view = advance("red")
        assert view["step"] == "implement"
        (wt / "product").write_text("fixed")
        view = advance("implement")
        assert view["step"] == "green"
        view = advance("green")
        assert view["step"] == "review"
        view = run("next")
        reports = []
        for role, name in view["reports"].items():
            report = wt / name
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(
                json.dumps(
                    dict(
                        view["report_fields"],
                        reviewer=role,
                        verdict="NO_OBJECTIONS",
                        issues=[],
                    )
                )
            )
            run("validate-review-json", report)
            assert not run(
                "subagent-stop",
                event=dict(
                    agent_type=role,
                    cwd=str(wt),
                    last_assistant_message=f"report_path: {report}",
                ),
            )
            reports.append(report)
        run("merge-review-reports", data / "merged.json", *reports)
        view = advance("review")
        assert view["step"] == "gate_b", view
        binding = run("next")["chat_binding"]
        before = (data / "state.json").read_bytes()
        hooks.write_text(json.dumps(old))
        assert "chat_binding" not in run("next")
        duplicate = json.loads(original)
        group = duplicate["hooks"]["UserPromptSubmit"][0]
        group["hooks"].append(group["hooks"][0])
        hooks.write_text(json.dumps(duplicate))
        assert run("doctor")["codex_hook"]["status"] == "not_registered"
        assert "chat_binding" not in run("next"), "ambiguous Codex registration"
        hooks.write_bytes(original)
        assert run("next")["chat_binding"] == binding
        assert (data / "state.json").read_bytes() == before
        run(
            "lint-spec",
            ROOT / "evals/fixtures/specs/clean-config-flag.md",
            "--mode",
            "lightweight",
        )
        for command in (
            "next",
            "resume",
            "status",
            "evidence",
            "matrix",
            "preflight",
            "validate-state",
            "analyze",
        ):
            run(command)
        # Exercise the remaining public commands without authorizing a write or publication.
        assert run("mode", DELIVER_ENGINE="legacy") == {"mode": "enforce"}
        assert run("set-default", "legacy", code=1)["reason"] == "unsupported_command"
        run("recommend-route", "--route", "light", "--class", "patch")
        run("handoff")
        run("read", "--consumer", "audit", "product")
        run("git-check")
        run("reconcile", "--all", "--dry-run")
        run("prune-logs")
        stale = ("--flow", view["flow_id"], "--rev", "0")
        for cmd, reason in [
            (("run", *stale, "--id", "audit"), "stale_revision"),
            (("ship", *stale), "stale_ship_request"),
            (("review-main", *stale), "stale_revision"),
            (
                ("extend-budget", *stale, "--limits", '{"tokens":10}'),
                "stale_budget_request",
            ),
            (("sync-chat",), "host_message_not_verified"),
            (("migrate", "--config", config), "expected_v1"),
        ]:
            assert run(*cmd, code=1) == dict(accepted=False, reason=reason), cmd
        assert (data / "state.json").read_bytes() == before
        run("watchdog", "--local-only")
        assert run("metrics")["groups"][0]["n"] == 1
        run("notify-gate", "gate-b", "fixture")
        session = dict(session_id="fixture", cwd=str(main))
        run("session-env", event=session, CLAUDE_ENV_FILE=str(root / "env"))
        assert (root / "env").read_text() == "export DELIVER_SESSION_ID=fixture\n"
        decision = run(
            "guard-main-checkout",
            event=dict(session, tool_input=dict(file_path="product")),
        )
        assert decision["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "deliver feature/demo" in run("statusline", event=session)
        for host in ("codex", "claude"):
            run("chat-gate", host, event=dict(session, prompt="hello"))
        missing = dict(session, agent_type="deliver-code-reviewer")
        run("subagent-stop", event=missing, code=2)
        assert (
            run("subagent-stop", event=dict(missing, stop_hook_active=True))["continue"]
            is False
        )
        for tool in ("gh", "glab"):
            (tools / tool).symlink_to(probe)
        assert "private diagnostic" not in run(
            "watch-pipeline", "github", "17", "9", code=8
        )
        sha = "a" * 40
        watch = ("watch-pipeline", "gitlab", "17", sha, "1")
        rows = [
            dict(id=9, status="failed", sha=sha, web_url="url"),
            dict(id=10, status="success", sha="b" * 40, web_url="other"),
        ]
        assert run(*watch, "1", PIPELINES=json.dumps(rows)) == "9 failed url\n"
        assert run(*watch, "1", PIPELINES="[]") == "timeout: \n"
        if sentinels:
            err = run(*watch, "3", code=1, PIPELINES="bad secret")
            assert (
                "3 consecutive API errors" in err
                and "private" not in err
                and "secret" not in err
            )
        assert (main / "product").read_text() == "unsaved"
        assert not attempts(), attempts()
        result = dict(
            profile="junit",
            sentinels=sentinels,
            commands=sorted(set(calls)),
            step=view["step"],
            attempts=attempts(),
        )
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("probe", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("requires assertions")
    print(platform.system(), platform.machine())
    for legacy in (False, True):
        for sentinels in (False, True):
            print(
                json.dumps(
                    check(
                        args.binary.resolve(), args.probe.resolve(), sentinels, legacy
                    )
                ),
                flush=True,
            )
