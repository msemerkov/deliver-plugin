"""Opt-in macOS SubagentStop checks with Claude Code, local Agent events and no external API."""

import http.server
import json
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import threading

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "evals/portability"))
import hosts122 as host
import stop122


def main():
    if sys.platform != "darwin" or not shutil.which("claude"):
        raise SystemExit("requires macOS and Claude Code")
    cli = Path(shutil.which("claude")).resolve()
    with (
        tempfile.TemporaryDirectory() as tmp,
        http.server.ThreadingHTTPServer(("127.0.0.1", 0), stop122.Dialogue) as server,
    ):
        host.root = root = Path(tmp).resolve()
        host.home, host.repo, host.tools = root / "home", root / "repo", root / "tools"
        plugin = root / "deliver"
        for folder in (
            host.home,
            host.repo,
            host.tools,
            plugin / ".claude-plugin",
            plugin / "agents",
            plugin / "hooks",
            plugin / "bin",
        ):
            folder.mkdir(parents=True)
        for tool in "bash sh git cat env uname pwd".split():
            (host.tools / tool).symlink_to(shutil.which(tool))
        host.policy = f'''(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{server.server_port}"))
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
        (deny file-read-data (subpath "/Users"))(allow file-read-data (literal "{cli}"))'''
        name = "agents/deliver-code-reviewer.md"
        shutil.copyfile(HERE.parent / name, plugin / name)
        shutil.copyfile(HERE.parent / ".claude-plugin/plugin.json.in", plugin / ".claude-plugin/plugin.json")
        engine = plugin / "bin/deliver-engine"
        shutil.copy2(HERE / "target/debug/deliver-engine", engine)
        command = shlex.join([str(engine), "subagent-stop"])
        server.path = plugin / "hooks/hooks.json"
        server.manifest = json.dumps(
            dict(hooks=dict(SubagentStop=[dict(hooks=[dict(type="command", command=command)])]))
        )
        # #122's independent final check invokes this filename through Bash.
        (plugin / "bin/validate-review-json.sh").write_text(
            f'exec {shlex.quote(str(engine))} validate-review-json "$1"\n'
        )
        reports = host.repo / ".agents/deliver/reports"
        reports.mkdir(parents=True)
        (reports / "valid.json").write_text('{"verdict":"NO_OBJECTIONS","issues":[]}')
        (reports / "bad.json").write_text('{"verdict":"OBJECTIONS","issues":[]}')
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host.command("/usr/bin/git", "init", "-qb", "main")
        print(host.command(cli, "--version").strip())
        try:
            for case in ("valid", "missing", "missing-file", "schema", "malformed", "corrected"):
                # Both malformed documents and schema errors use the bad path in #122.
                if case == "malformed":
                    (reports / "bad.json").write_text("{")
                scenario = "malformed" if case == "schema" else case
                row = stop122.check(cli, server, scenario)
                if case == "schema":
                    (root / scenario).rename(root / case)
                allowed = case in ("valid", "corrected")
                if (row["independent_validator_exit"] == 0) != allowed:
                    raise RuntimeError(row)
                print(json.dumps(dict(case=case, **row)), flush=True)
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
