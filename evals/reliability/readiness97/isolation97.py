"""Experimental macOS boundary for an untrusted Codex worker and its descendants."""
from pathlib import Path
import sys


def layout(worker, private):
    for p in (worker, private):
        if not p.is_absolute() or p.resolve(strict=True) != p or not p.is_dir():
            raise ValueError("use physical directories")
    if private.is_relative_to(worker) or worker.is_relative_to(private):
        raise ValueError("worker and controller must be separate")


def command(worker, private, port):
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise RuntimeError("macOS isolation unavailable")
    layout(worker, private)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid loopback port")
    codex = worker / "store/profiles/active/.codex"
    scratch = worker / "scratch"
    work = worker / "work"
    paths = dict(PRIVATE=private, WORK=work, SCRATCH=scratch,
                 CODEX=codex, CONFIG=codex / "config.toml", HOOKS=codex / "hooks.json")
    for p in (work, scratch, codex):
        if not p.is_dir() or p.resolve(strict=True) != p:
            raise ValueError("redirected workspace")
    policy = Path(__file__).with_name("worker97.sb").read_text().replace("PORT97", str(port))
    cmd = ["/usr/bin/sandbox-exec"]
    for key, path in paths.items():
        cmd.extend(["-D", f"{key}={path}"])
    env = dict(PATH="/usr/bin:/bin", HOME=str(codex.parent), CODEX_HOME=str(codex),
               TMPDIR=str(scratch), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
               GIT_TERMINAL_PROMPT="0")
    return [*cmd, "-p", policy], env


def can_observe(state, flow_id):
    config = state.get("config", {})
    return bool(flow_id and state.get("flow_id") == flow_id
                and state.get("step") in ("gate_b", "ci", "done")
                and config.get("terminal_only") is True
                and not config.get("auto_publish"))
