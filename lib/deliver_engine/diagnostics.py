"""Read-only local diagnostics. Repository policy is data, never executable code."""
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys

from . import core, decisions, local_checks, store
from .workspace import ROOT, digest, git


def _auth(tool):
    try:
        # Never return stdout, stderr or a remote URL. Both can contain secrets.
        result = subprocess.run([tool, "auth", "status"], timeout=12, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0"))
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _codex_skill(source):
    """Compare only with the checkout supplying the installed launcher."""
    installed = decisions.codex_config().parent / "skills/deliver"
    entry = installed / "SKILL.md"
    refresh = ("Save any local edits first. From the trusted plugin checkout with the same CODEX_HOME, "
               "run bash scripts/install.sh --target codex, then restart the session.")

    def unavailable(reason, hint):
        return dict(status="unavailable", reason=reason, hint=hint)

    restore = "Restore access to the engine checkout's skills/deliver/SKILL.md."
    if source is None:
        return unavailable("source_unavailable", restore)
    try:
        mode = entry.lstat().st_mode
    except FileNotFoundError:
        return unavailable("installed_missing", refresh)
    except OSError:
        return unavailable("installed_unavailable", "Check access to the installed SKILL.md.")
    if stat.S_ISLNK(mode):
        return unavailable("installed_symlink", refresh)
    if not stat.S_ISREG(mode):
        return unavailable("installed_unavailable", "Expected a regular installed SKILL.md.")
    try:
        if not (installed / "bin/deliver-engine").samefile(ROOT / "bin/deliver-engine"):
            return unavailable("engine_mismatch", "Verify CODEX_HOME and run doctor with the installed engine.")
    except OSError:
        return unavailable("engine_unavailable", "Check the installed engine link and its target.")
    try:
        expected = source.read_bytes()
    except OSError:
        return unavailable("source_unavailable", restore)
    try:
        if entry.read_bytes() != expected:
            return dict(status="mismatch", reason="content_changed", hint=refresh)
    except OSError:
        return unavailable("installed_unavailable", "Check access to the installed SKILL.md.")
    return dict(status="match", reason="identical")


def doctor():
    import shutil
    checks = {name: bool(shutil.which(name)) for name in ("git", "bash", "jq", "python3")}
    checks["python_version"] = sys.version_info >= (3, 9)
    checks["engine"] = os.access(ROOT / "bin/deliver-engine", os.X_OK)
    source = ROOT / "skills/deliver/SKILL.md"
    try:
        checks["skill"] = source.is_file()
    except OSError:
        checks["skill"] = False
    details = {}
    checks["chat_hook"] = decisions.HOOK.is_file()
    if os.getenv("CLAUDE_PLUGIN_ROOT"):
        checks["claude_session"] = bool(decisions.session("claude"))
        checks["claude_hooks_manifest"] = (ROOT / "hooks/hooks.json").is_file()
    else:
        checks["codex_hook_registered"] = decisions.registered()
        details["codex_skill"] = _codex_skill(source if checks["skill"] else None)
        checks["codex_install"] = details["codex_skill"]["status"] == "match"
    try:
        remote = git("remote", "get-url", "origin")
        checks["origin"] = bool(remote)
        checks["push_matches_origin"] = remote == git("remote", "get-url", "--push", "--all", "origin")
    except (OSError, ValueError):
        remote = ""
        checks["origin"] = False
    host = re.search(r"(?:^|://|@)(github|gitlab)\.com[:/]", remote.lower())
    tool = {"github": "gh", "gitlab": "glab"}.get(host[1]) if host else None
    if tool:
        checks[tool] = bool(shutil.which(tool))
        checks["authenticated"] = checks[tool] and _auth(tool)
    return dict(ok=bool(tool) and all(checks.values()), checks=checks, forge_cli=tool,
                authentication="cli_status" if tool else "unknown_forge", **details)


def status_all():
    flows, errors = [], []
    for field in git("worktree", "list", "--porcelain", "-z").split("\0"):
        if not field.startswith("worktree "):
            continue
        root = Path(field[9:])
        path = root / store.STATE
        try:
            if path.resolve() != path:
                raise ValueError("unsafe_state_path")
            if not path.is_file():
                continue
            s = json.loads(path.read_text())
            if s.get("version") == 1:
                flows.append(dict(version=1, worktree=str(root), step=s.get("current_step_name")))
                continue
            if s.pop("checksum", None) != digest(s):
                raise ValueError("state_checksum_mismatch")
            store.validate(s)
            if (s["mode"] != "enforce" or s["worktree"] != str(root)
                    or s["branch"] != git("branch", "--show-current", cwd=root)):
                raise ValueError("wrong_worktree_or_branch")
            if s["step"] in core.TERMINAL:
                continue
            keys = ("version", "flow_id", "worktree", "branch", "revision", "step", "reason",
                    "route", "ci_status", "pr_status", "delivery_status", "mr_id", "host", "data_class")
            flows.append(dict({k: s[k] for k in keys if k in s}, updated=s["journal"][-1]["at"], notifications=s["config"].get("notifications", True)))
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError):
            errors.append(dict(worktree=str(root), reason="invalid_or_unreadable_state"))
    return dict(flows=flows, errors=errors)


def _paths(base, patterns):
    specs = []
    for pattern in patterns:
        if (not isinstance(pattern, str) or not pattern or pattern.startswith(("/", "~"))
                or ".." in pattern.split("/") or "\0" in pattern):
            raise ValueError("invalid_pattern")
        specs.append(":(glob)" + pattern)
    if not specs:
        return []
    tracked = git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, "--", *specs)
    untracked = git("ls-files", "-z", "--others", "--exclude-standard", "--", *specs)
    return sorted(set((tracked + untracked).split("\0")) - {""})


def _check_commands(text, gitlab=False):
    """Recognize simple CI invocations. Do not expand variables or evaluate scripts."""
    block = None
    for line in text.splitlines():
        content = line.lstrip()
        if not content or content.startswith("#"):
            continue
        indent = len(line) - len(content)
        if block is not None and indent <= block:
            block = None
        if gitlab and content == "script:":
            block = indent
            continue
        run = re.match(r"(?:-\s+)?run:\s+(.+)$", content)
        if run and not gitlab:
            content = run[1].strip()
            if content.startswith(("|", ">")):
                block = indent + (2 if line.lstrip().startswith("- ") else 0)
                continue
        elif block is None:
            continue
        elif gitlab:
            content = content.removeprefix("- ")
        if len(content) >= 2 and content[0] == content[-1] and content[0] in ("'", '"'):
            content = content[1:-1]
        if not re.fullmatch(r"[a-zA-Z0-9_./:+=@ -]+", content):
            continue
        if re.match(r"(?:make |go (?:test|build|vet)|(?:npm|yarn|pnpm|bun|cargo|flutter|dart|gradle|"
                    r"mvn|poetry|uv|tox|pytest|ruff|eslint|golangci-lint|python3?|bash|sh)\b|\.?/?scripts/)", content):
            yield " ".join(content.split())


def _strings(values):
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError("invalid_string_list")
    return values


def _base_policy(base):
    name = ".github/deliver.json"
    if not git("ls-tree", "--name-only", base, "--", name):
        return {}
    try:
        policy = json.loads(git("show", base + ":" + name))
        if not isinstance(policy, dict):
            raise ValueError
        checks = _strings(policy.get("required_checks", []))
        if len(set(checks)) != len(checks) or any(
                not c.isprintable() or c.strip() != c for c in checks):
            raise ValueError
        rules = policy.get("label_rules", {})
        if not isinstance(rules, dict):
            raise ValueError
        for label, patterns in rules.items():
            if not label.isprintable() or label.startswith("-") or "," in label or not label.strip():
                raise ValueError
            _strings(patterns)
    except ValueError as exc:
        raise ValueError("invalid_base_deliver_policy") from exc
    return policy


def base_requirements(base):
    """Read required checks only from the base revision, without scanning workflows."""
    return _base_policy(base).get("required_checks", [])


def analyze(s):
    """Compare local commands against the reviewed base, including untracked file paths."""
    base, config = s["diff_base"], s["config"]
    labels, commands, warnings = {}, set(), []
    required = set(_strings(config.get("required_checks", [])))
    try:
        paths = git("ls-tree", "-r", "--name-only", "-z", base, "--", ".github", ".gitlab-ci.yml",
                    ".claude/settings.json").split("\0")
        policy = _base_policy(base)
        required.update(_strings(policy.get("required_checks", [])))
        rules = policy.get("label_rules", {})
        gate = False
        for path in paths:
            if path == ".gitlab-ci.yml" or re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
                text = git("show", base + ":" + path)
                if "gate-files-check.sh" in text and "gate-change" in text:
                    gate = True
        # Compare actual local files even when this branch edits a workflow.
        workflows = Path(".github/workflows")
        files = [Path(".gitlab-ci.yml"), *workflows.glob("*.yml"), *workflows.glob("*.yaml")]
        for file in files:
            if file.is_file():
                if file.resolve() != file.absolute() or file.stat().st_size > 1024 * 1024:
                    warnings.append("symlink_or_large_workflow_skipped")
                    continue
                commands.update(_check_commands(file.read_text(), file.name == ".gitlab-ci.yml"))
        if gate:
            settings = json.loads(git("show", base + ":.claude/settings.json"))
            patterns = [v[6:-1] for v in settings["permissions"]["ask"]
                        if isinstance(v, str) and v.startswith("Edit(/") and v.endswith(")")]
            rules["gate-change"] = _strings(rules.get("gate-change", [])) + patterns
        for label, patterns in rules.items():
            matches = _paths(base, _strings(patterns))
            if matches:
                labels[label] = matches
    except (ValueError, KeyError, AttributeError, OSError, TypeError):
        warnings.append("incomplete_base_policy_or_ci")
    if not commands:
        warnings.append("no_simple_ci_commands_detected")
    if labels:
        warnings.append("review_label_effects_before_approval")
    local = {shlex.join(row["argv"]) for row in local_checks.entries(config)}
    return dict(recommended_labels=sorted(labels), label_matches=labels, required_checks=sorted(required),
                ci_commands=sorted(commands), missing_local=sorted(commands - local),
                comparison="literal_commands_only", warnings=warnings)
