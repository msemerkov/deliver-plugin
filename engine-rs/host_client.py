"""Opt-in macOS replay of Claude writes and Codex hooks/list, with disposable profiles."""

import http.server
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import threading
import uuid
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "evals/portability"))
import hosts122 as host


def claude(cli, server, engine):
    progress = host.root / "linked/.agents/deliver/progress.json"
    progress.parent.mkdir(parents=True)
    for case in ("allowed", "deny", "missing-git"):
        sid = str(uuid.uuid4())
        progress.write_text(json.dumps(dict(session_id="other" if case == "allowed" else sid)))
        server.calls = 0
        server.target = host.repo / ("target-" + case)
        env_copy = host.root / ("env-" + case)
        marker = host.root / ("guard-" + case)
        start = (
            shlex.join([str(engine), "session-env"])
            + f' && /bin/cat "$CLAUDE_ENV_FILE" > {env_copy}'
        )
        guard = shlex.join([str(engine), "guard-main-checkout"])
        if case == "missing-git":
            guard = "PATH=/nonexistent " + guard
        guard = f'{guard}; rc=$?; echo "$rc" > {marker}; exit "$rc"'
        settings = dict(
            hooks=dict(
                SessionStart=[dict(hooks=[dict(type="command", command=start)])],
                PreToolUse=[
                    dict(
                        matcher="Edit|Write|NotebookEdit",
                        hooks=[dict(type="command", command=guard)],
                    )
                ],
            )
        )
        host.command(
            cli,
            "-p",
            "fixture",
            "--session-id",
            sid,
            "--model",
            "sonnet",
            "--allowedTools",
            "Write",
            "--settings",
            json.dumps(settings),
            "--output-format",
            "json",
            ANTHROPIC_API_KEY="fixture",
            ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
        )
        assert "export DELIVER_SESSION_ID=" + sid in env_copy.read_text()
        assert server.calls >= 2 and int(marker.read_text()) == (2 if case == "missing-git" else 0)
        assert server.target.exists() == (case == "allowed")
        print(case, "session exported, wrote", server.target.exists(), flush=True)


def codex(cli, engine):
    host.options = SimpleNamespace(codex=cli)
    home = host.home / ".codex"
    skill = home / "skills/deliver"
    skill.mkdir(parents=True)
    (skill / "bin").symlink_to(engine.parent)
    for folder in (engine.parent.parent / "skills/deliver", skill):
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE.parent / "skills/deliver/SKILL.md", folder / "SKILL.md")
    cmd = shlex.join([str(engine), "chat-gate", "codex"])
    config = home / "hooks.json"
    config.write_text(
        json.dumps(
            dict(hooks=dict(UserPromptSubmit=[dict(hooks=[dict(type="command", command=cmd)])]))
        )
    )
    for status in ("untrusted", "trusted"):
        hook = host.rpc("codex")
        assert hook["trustStatus"] == status, hook["trustStatus"]
        report = json.loads(host.command(engine, "doctor", "--native", DELIVER_CODEX_CLI=str(cli)))
        print(status, report["codex_hook"]["status"], flush=True)
        assert report["codex_hook"]["status"] == status
        if status == "untrusted":
            (home / "config.toml").write_text(
                f'[hooks.state.{json.dumps(hook["key"])}]\ntrusted_hash="{hook["currentHash"]}"\n'
            )


def main():
    if not __debug__ or sys.platform != "darwin":
        raise SystemExit("requires macOS and assertions")
    cli = Path(shutil.which("claude")).resolve()
    app = Path(os.environ["CODEX_APP_RUNTIME_CLI_PATH"]).resolve()
    with (
        tempfile.TemporaryDirectory() as tmp,
        http.server.ThreadingHTTPServer(("127.0.0.1", 0), host.Replies) as server,
    ):
        host.root = root = Path(tmp).resolve()
        host.home, host.repo, host.tools = root / "home", root / "repo", root / "tools"
        engine = root / "deliver/bin/deliver-engine"
        for folder in (host.home, host.repo, host.tools, engine.parent):
            folder.mkdir(parents=True)
        shutil.copy2(HERE / "target/debug/deliver-engine", engine)
        for name in "bash sh git cat env uname pwd".split():
            (host.tools / name).symlink_to(shutil.which(name))
        host.policy = f'''(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{server.server_port}"))
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
        (deny file-read-data (subpath "/Users"))(allow file-read-data (literal "{cli}"))'''
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            host.command("/usr/bin/git", "init", "-qb", "main")
            host.command(
                "/usr/bin/git",
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=t@example.invalid",
                "commit",
                "--allow-empty",
                "-qm",
                "seed",
            )
            host.command("/usr/bin/git", "worktree", "add", "-qb", "fixture", root / "linked")
            print(
                host.command(cli, "--version").strip(),
                host.command(app, "--version").strip(),
                flush=True,
            )
            claude(cli, server, engine)
            codex(app, engine)
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
