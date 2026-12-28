"""Real Claude Agent + Write + SubagentStop, with scripted loopback-only Messages."""
import argparse
import http.server
import json
from pathlib import Path
import subprocess
import tempfile
import threading

import admission122 as gate
import claude122
from stop122 import Dialogue, CASES

ALL = (*CASES, "skipped", "stale", "objections", "replaced", "two-roles", "second-invalid")


def tool(name, fields):
    return (dict(type="tool_use", id="toolu_" + name, name=name, input={}),
            dict(type="input_json_delta", partial_json=json.dumps(fields)))


def respond(task, case, agent, child, messages):
    if agent:
        return tool("Agent", dict(description="Review local fixture", subagent_type=task.role,
                                  prompt="REVIEW_122 " + task.message + " " + json.dumps(task.fields)))
    text = "PARENT_DONE"
    if child:
        retry = "Stop hook feedback" in str(messages[-1])
        if (len(messages) <= 2 and case not in ("missing", "missing-file", "corrected")) or (
                retry and case == "corrected" and not task.file.exists()):
            report = dict(task.fields, verdict="NO_OBJECTIONS", issues=[])
            if case == "stale":
                report["snapshot_sha256"] = "0" * 64
            if case == "objections":
                report.update(verdict="OBJECTIONS", issues=[dict(id="1", severity="MAJOR",
                    owner="implementer", location="file", rule="rule", summary="error",
                    fix="fix", source=task.fields["reviewer"])])
            return tool("Write", dict(file_path=str(task.file),
                                      content="invalid" if case == "malformed" else json.dumps(report)))
        text = task.message
        if case == "missing" or (case == "corrected" and not task.file.exists()):
            text = "No report"
    return dict(type="text", text=""), dict(type="text_delta", text=text)


def check(root, source, cli, plugin, server, case):
    marker = root / (case + ".next")
    roles = ["deliver-code-reviewer"]
    if case in ("two-roles", "second-invalid"):
        roles.append("deliver-correctness-reviewer")
    job = gate.Job(root / "private", source, roles, 1, plugin / "bin/validate-review-json.sh",
                   ["/bin/sh", "-ec", 'cat > "$1"', "_", str(marker)])
    traces = []

    def launch(task):
        fault = "malformed" if case == "second-invalid" and traces else case
        server.requests = []
        server.respond = lambda *args: respond(task, fault, *args)
        rows = claude122.launch(task, cli, plugin, server.server_port, fault)
        hooks = [r for r in rows if r.get("subtype") == "hook_response" and
                 r.get("hook_event") == "SubagentStop"]
        codes = [r["exit_code"] for r in hooks]
        traces.append(dict(hooks=codes, written=task.file.exists(),
                           notified=any(r.get("subtype") == "task_notification" for r in rows),
                           rejected=any(r.get("stdout") for r in hooks)))
        if fault == "replaced":
            task.file.write_bytes(task.file.read_bytes() + b" ")
        return rows

    reason = "accepted"
    try:
        job.run(launch)
    except gate.Denied as exc:
        reason = str(exc)
    result = dict(traces=traces, decision=reason, launched=marker.exists())
    if marker.exists():
        bundle = json.loads(marker.read_text())
        if set(bundle["reports"]) != set(roles) or bundle["files"] != job.files:
            raise ValueError("consumer payload")
    return result


def main(cli, cases):
    with tempfile.TemporaryDirectory(dir="/private/tmp") as temp, http.server.ThreadingHTTPServer(("127.0.0.1", 0), Dialogue) as server:
        root = Path(temp).resolve()
        source = root / "export"
        source.mkdir()
        (source / "file").write_text("fixture")
        plugin, digest = claude122.unpack(root)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        version = subprocess.check_output([cli, "--version"], text=True).strip()
        results = {case: check(root, source, cli, plugin, server, case) for case in cases}
        server.shutdown()
        print(json.dumps(dict(claude=version, sha256=digest, cases=results), indent=2))
        verify_results(results)


def verify_results(results):
    for case, result in results.items():
        expected = {"valid": "accepted", "corrected": "accepted", "two-roles": "accepted",
                    "missing": "assignment mismatch", "skipped": "hook sequence",
                    "stale": "stale report", "replaced": "report replaced",
                    "objections": "objections"}.get(case, "hook refused")
        traces = result["traces"]
        if result["decision"] != expected or result["launched"] != (expected == "accepted"):
            raise ValueError((case, result))
        if len(traces) != (2 if case in ("two-roles", "second-invalid") else 1):
            raise ValueError((case, traces))
        for index, row in enumerate(traces):
            fault = "malformed" if index and case == "second-invalid" else case
            refused = fault in ("missing", "missing-file", "malformed", "missing-bash",
                                "missing-jq", "missing-git")
            codes = {"skipped": [], "exit-1": [1], "exit-127": [127]}.get(
                fault, [2, 0] if refused or fault == "corrected" else [0])
            if row != dict(hooks=codes, written=fault not in ("missing", "missing-file"),
                           notified=True, rejected=refused):
                raise ValueError((case, row))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claude", type=Path, required=True)
    parser.add_argument("--case", action="append", choices=ALL)
    args = parser.parse_args()
    main(args.claude.resolve(), args.case or ALL)
