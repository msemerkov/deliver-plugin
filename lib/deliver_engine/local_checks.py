"""Plan local checks from an explicit profile. Never import commands from CI."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .transitions import Checks, State

LEGACY = ("build", "test", "coverage")
IDENTIFIER = r"[a-z][a-z0-9_-]{0,63}"
CONFIG_KEYS = {
    *LEGACY, "local_checks", "timeout", "expected_failure", "regression",
    "product", "tests", "specs", "contracts", "spec_mode", "task_budget",
    "required_checks", "failure_checks", "auto_publish", "auto_labels",
    "main_checkout", "labels", "message", "terminal_only", "notifications",
}


def entries(config):
    legacy = [dict(id=k, argv=config[k], required=True) for k in LEGACY if k in config]
    return legacy + config.get("local_checks", [])


def validate(config, *, require_test=True):
    unknown = config.keys() - CONFIG_KEYS
    if unknown:
        raise ValueError(f"unknown_config:{sorted(unknown)[0]}: use local_checks with id, argv, required")
    validate_entries(config, require_test=require_test)


def validate_entries(config, *, require_test):
    if not isinstance(config.get("local_checks", []), list):
        raise ValueError("invalid_local_checks")
    seen = set()
    for item in entries(config):
        if not isinstance(item, dict) or set(item) != {"id", "argv", "required"}:
            raise ValueError("invalid_local_check: expected id, argv, required")
        name, argv = item["id"], item["argv"]
        if (not isinstance(name, str) or not re.fullmatch(IDENTIFIER, name)
                or name in ("recheck", "rejected") or type(item["required"]) is not bool):
            raise ValueError("invalid_local_check")
        if name in seen:
            raise ValueError("duplicate_local_check:" + name)
        seen.add(name)
        if (not isinstance(argv, list) or not argv
                or not all(isinstance(arg, str) and arg and "\0" not in arg for arg in argv)
                or not argv[0].strip()):
            raise ValueError("invalid_command:" + name)
        if name == "test" and not item["required"]:
            raise ValueError("test_must_be_required")
    if require_test and "test" not in seen:
        raise ValueError("invalid_command:test")


def confirmed(state):
    # Older engines ignored extra keys. Never execute commands they did not
    # validate and include in the intake plan.
    config = state["config"]
    plan = entries(config)
    if ("local_checks" in state or config.get("local_checks")) and state.get("local_checks") != plan:
        raise ValueError("unconfirmed_local_checks")
    return plan


def test_profile(config):
    """Expose the single test command to RED without altering the stored profile."""
    if "test" in config:
        return config
    return dict(config, test=next(row["argv"] for row in entries(config) if row["id"] == "test"))


def require_green(state: State, results: Checks) -> None:
    if state.get("mode") != "enforce":
        return
    if "local_checks" not in state and not state.get("config", {}).get("local_checks"):
        return  # Older flows have no reason field on successful legacy checks.
    for item in confirmed(state):
        name = item["id"]
        proof = results.get(name, {})
        if item["required"] and (type(proof.get("exit")) is not int or proof["exit"] != 0
                                 or proof.get("reason") != "passed"):
            raise ValueError("required_local_check_not_passed:" + name)
