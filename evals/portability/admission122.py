"""One-shot non-engine admission. The launcher, validator and consumer are trusted host code."""
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import uuid

ROLES = {"deliver-code-reviewer", "deliver-correctness-reviewer", "deliver-spec-reviewer"}
REPORT = ".agents/deliver/reports/assigned.json"


class Denied(Exception):
    pass


def require(value, reason):
    if not value:
        raise Denied(reason)


def parse(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate key")
        return obj

    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: require(False, "number"))
    except (ValueError, RecursionError) as exc:
        raise Denied("invalid JSON") from exc


def snapshot(source):
    # Source is a dedicated export, not a checkout with mutable .git metadata.
    files = {}
    def visit(directory):
        for entry in directory.iterdir():
            mode = entry.lstat().st_mode
            if stat.S_ISDIR(mode):
                visit(entry)
            else:
                require(stat.S_ISREG(mode), "unsupported source entry")
                files[entry.relative_to(source).as_posix()] = base64.b64encode(entry.read_bytes()).decode()
    visit(source)
    require(files, "empty snapshot")
    return files


def read_report(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe report")
            raw = stream.read(1024 * 1024 + 1)
            require(len(raw) <= 1024 * 1024, "oversize report")
            return raw
    except OSError as exc:
        raise Denied("unavailable report") from exc


class Task:
    def __init__(self, job, reviewer):
        self.session = str(uuid.uuid4())
        self.role = "deliver:" + reviewer
        self.fields = dict(reviewer=reviewer, cycle=job.cycle, job_id=job.root.name,
                           snapshot_sha256=job.digest)
        self.root = job.root / reviewer
        self.repo = self.root / "repo"
        self.file = self.repo / REPORT
        self.file.parent.mkdir(parents=True)
        self.message = "report_path: " + REPORT
        for name, encoded in job.files.items():
            dest = self.repo / "candidate" / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(base64.b64decode(encoded))

    def verify(self, rows):
        require(rows and all(isinstance(r, dict) and r.get("session_id") == self.session
                             for r in rows), "foreign or missing session")
        require(rows[-1]["type"] == "result" and all(
            r.get("is_error") is False and r.get("subtype") == "success"
            for r in rows if r.get("type") == "result"), "incomplete CLI")
        events = [r for r in rows if r.get("type") == "system" and
                  (r.get("subtype") in ("task_started", "task_notification")
                   or r.get("hook_event") == "SubagentStop")]
        pair = ["hook_started", "hook_response"]
        names = [e.get("subtype") for e in events]
        require(names in (["task_started", *pair, "task_notification"],
                          ["task_started", *pair, *pair, "task_notification"]), "hook sequence")
        start, end = events[0], events[-1]
        agent = start.get("task_id")
        require(agent and start.get("subagent_type") == self.role and end.get("task_id") == agent
                and end.get("status") == "completed" and end.get("summary") == self.message,
                "assignment mismatch")
        seen = set()
        for i in range(1, len(events)-1, 2):
            opened, response = events[i:i+2]
            key = opened.get("hook_id")
            require(key and key not in seen and key == response.get("hook_id"), "hook identity")
            seen.add(key)
            final = i == len(events)-3
            code = response.get("exit_code")
            require(type(code) is int and code == (0 if final else 2)
                    and response.get("outcome") == ("success" if final else "error")
                    and response.get("stdout") == "", "hook refused")
            meta = parse(response.get("stderr") or "")
            require(isinstance(meta, dict) and meta.get("session") == self.session
                    and meta.get("role") == self.role and meta.get("agent") == agent
                    and meta.get("active") is (i > 1), "hook binding")
        require(meta.get("message") == self.message, "unexpected report path")
        raw = read_report(self.file)
        require(hashlib.sha256(raw).hexdigest() == meta.get("digest"), "report replaced")
        report = parse(raw.decode("utf-8"))
        require(isinstance(report, dict) and all(type(report.get(k)) is type(v) and report[k] == v
                                                for k, v in self.fields.items()), "stale report")
        return raw, report


class Job:
    def __init__(self, private, source, roles, cycle, validator, command):
        self.roles = tuple(roles)
        require(self.roles and len(set(self.roles)) == len(self.roles)
                and set(self.roles) <= ROLES and type(cycle) is int and 1 <= cycle <= 3, "bad plan")
        self.root = private / uuid.uuid4().hex
        self.root.mkdir(mode=0o700, parents=True)
        self.source, self.cycle = source, cycle
        self.files = snapshot(source)
        self.digest = hashlib.sha256(json.dumps(self.files, sort_keys=True).encode()).hexdigest()
        self.validator, self.command = validator, tuple(command)

    def run(self, launch):
        try:
            (self.root / "spent").touch(exist_ok=False)
        except FileExistsError as exc:
            raise Denied("spent job") from exc
        reports = {}
        for role in self.roles:
            task = Task(self, role)
            raw, report = task.verify(launch(task))
            frozen = self.root / (role + ".json")
            frozen.write_bytes(raw)
            check = subprocess.run(["/bin/bash", self.validator, frozen], capture_output=True,
                                   timeout=8, env={"PATH": os.environ["PATH"]})
            require(check.returncode == 0, "schema")
            require(report.get("verdict") == "NO_OBJECTIONS", "objections")
            reports[role] = report
        require(snapshot(self.source) == self.files, "changed snapshot")
        payload = json.dumps(dict(files=self.files, reports=reports, snapshot_sha256=self.digest),
                             allow_nan=False).encode()
        subprocess.run(self.command, input=payload, cwd=self.root, env={"PATH": "/usr/bin:/bin"},
                       timeout=10, check=True)
