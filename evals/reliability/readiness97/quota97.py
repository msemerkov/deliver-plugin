"""Read-only preflight for Codex 0.180.0. No prompts, purchases or reset requests."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Timer
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from budget97 import Stop, subscription

PIN = "80203a1d83c9e8ec14ae4089f33adc3cd0d9df1007498cb129f14b2fe811316c"


def query(cli, env=None):
    cli = cli.resolve(strict=True)
    with cli.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != PIN:
            raise Stop("unexpected CLI")
    requests = [
        dict(id=1, method="initialize", params=dict(clientInfo=dict(name="pilot97", version="1"),
                                                    capabilities=dict(experimentalApi=True))),
        dict(method="initialized"),
        dict(id=2, method="account/rateLimits/read", params=dict(excludeResetCreditDetails=True)),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        with subprocess.Popen([cli, "app-server"], cwd=tmp, env=env, stdin=-1, stdout=-1,
                              stderr=subprocess.DEVNULL, text=True) as proc:
            timer = Timer(30, proc.kill)
            timer.start()
            try:
                for request in requests:
                    print(json.dumps(request), file=proc.stdin, flush=True)
                    if "id" not in request:
                        continue
                    for line in proc.stdout:
                        obj = json.loads(line)
                        if obj.get("id") != request["id"]:
                            continue
                        if "error" in obj:
                            raise Stop("quota protocol error " + str(obj["error"].get("code")))
                        if request["id"] == 2:
                            return obj["result"]
                        break
            finally:
                timer.cancel()
                proc.kill()
                proc.communicate()
    raise Stop("quota read unavailable")


def normalize(result):
    limits = (result.get("rateLimitsByLimitId") or {}).get("codex", result["rateLimits"])
    credits = limits.get("credits") or {}
    def window(w):
        if w is not None:
            return dict(used_percent=w.get("usedPercent"), resets_at=w.get("resetsAt"),
                        minutes=w.get("windowDurationMins"))
    return dict(plan_type=limits.get("planType"), limit_id=limits.get("limitId"),
                ordinary=result.get("ordinaryUsageAllowed"),
                reached=limits.get("rateLimitReachedType") is not None,
                spending_blocked=limits.get("spendControlReached"),
                credits=dict(has_credits=credits.get("hasCredits"), unlimited=credits.get("unlimited")),
                primary=window(limits.get("primary")), secondary=window(limits.get("secondary")))


class Source:
    """The host owns the binary, account settings and time. No cached responses."""
    def __init__(self, cli, *, reload_off):
        self.cli = cli
        self.reload_off = reload_off
        self.reads = 0
        # Resolve the operator profile before the worker gets its temporary HOME.
        self.env = {k: os.environ[k] for k in ("PATH","HOME","TMPDIR","CODEX_HOME") if k in os.environ}

    def __call__(self):
        started = time.time()
        self.reads += 1
        response = query(self.cli, self.env)
        return observation(response, started, self.reload_off)


def observation(response, started, reload_off):
    account = response.get("accountId")
    if not isinstance(account, str) or not account.strip():
        raise Stop("unbound account")
    return (normalize(response), started, reload_off,
            hashlib.sha256(account.encode()).hexdigest())


class OfflineSource:
    """Explicit synthetic account for disconnected rehearsals only."""
    def __init__(self, percent=4):
        self.percent = percent
        self.reads = 0

    def __call__(self):
        self.reads += 1
        now = time.time()
        return (dict(plan_type="prolite", limit_id="codex", ordinary=True, reached=False,
                     spending_blocked=False, credits=dict(has_credits=False, unlimited=False),
                     primary=dict(used_percent=self.percent, resets_at=int(now)+3600)),
                now, True, "offline")


def preflight(cli, reload_off=None):
    limits = None
    try:
        limits, start, reload_off, _ = Source(cli, reload_off=reload_off)()
        # The account API does not attest that automatic purchases are disabled.
        subscription(limits, start, reload_off, time.time())
    except Stop as exc:
        return dict(observation=limits, admission="blocked", reason=str(exc))
    return dict(observation=limits, admission="quota-check-only", live_transport=False)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--operator-confirmed-reload-off", action="store_true",
                        help="only after inspecting the active account in Usage & Billing")
    args = parser.parse_args()
    result = preflight(args.cli, args.operator_confirmed_reload_off)
    print(json.dumps(result))
    sys.exit(int(result["admission"] == "blocked"))
