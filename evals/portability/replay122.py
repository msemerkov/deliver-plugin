"""Offline evaluation of the proposed Claude admission policy, not an authorization API."""
import json
from pathlib import Path


def eligible(row, assigned):
    # Compare serialized traces strictly: False == 0 in Python.
    trace = json.dumps([row.get("hook_exit"), row.get("stop_hook_active"),
                        row.get("reviewer_calls")])
    accepted = {json.dumps([[0], [False], 1]), json.dumps([[2, 0], [False, True], 2])}
    return (trace in accepted
            and row.get("final_rejection") is False
            and row.get("parent_received") == "report_path: " + assigned
            and all(type(row.get(k)) is int and row[k] == 0
                    for k in ("client_exit", "independent_validator_exit")))


if __name__ == "__main__":
    cases = json.loads(Path(__file__).with_name("stop122.json").read_text())["cases"]
    for name, row in cases.items():
        print(name, "eligible" if eligible(row, ".agents/deliver/reports/valid.json") else "deny")
