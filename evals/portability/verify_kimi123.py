"""Verify the native Kimi, updater and recovery tests in a raw Actions job log."""
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_actions123 import clean, require

TESTS = {
    "Update": {
        "bootstrap",
        "bootstrap_bad_inputs",
        "bootstrap_no_overwrite",
        "chain_boundaries",
        "independent_authority",
        "interrupted_profile",
        "interrupted_release_move",
        "launch",
        "launch_does_not_hold_lock",
        "launch_reject",
        "live_green",
        "lock_and_replay",
        "profile",
        "recover_legacy_chain",
        "recovery_before_activation",
        "recovery_replay_across_stores",
        "reverify_rollback",
        "revocation_scope",
        "revoke_recover",
        "revoked_descendants",
        "rotation",
        "rotation_reject",
        "signature_and_format",
        "successive_rotations",
        "trust_and_links",
        "unrelated_move_cannot_repair_permissions",
    },
    "Restore": {
        "incomplete_or_substituted_media",
        "interrupted_after_rotation",
        "loss_before_green",
        "revoked_media",
        "wrong_or_missing_binding",
    },
    "Offline": {
        "native_session",
        "other_host",
        "pinned_registration",
        "registered_hook",
        "settings_and_tamper",
    },
    "Kimi": {
        "control",
        "edit_main",
        "edit_work",
        "link",
        "main",
        "recovered_main",
        "work",
    },
}


def extract(raw, host, commit):
    lines = clean(raw)
    require(host in ("Linux", "Darwin") and host + " x86_64" in lines, "wrong platform")
    require(re.fullmatch("[a-f0-9]{40}", commit) and commit in lines, "wrong checkout")
    require("x64" in lines and "2.11.0" in lines, "missing Node architecture or Kimi version")
    passed = {suite: [] for suite in TESTS}
    for line in lines:
        match = re.fullmatch(r"test_(\w+) \(__main__\.(\w+)\.test_\1\) \.\.\. ok", line)
        if match:
            name, suite = match.groups()
            require(suite in TESTS, "unexpected suite")
            passed[suite].append(name)
    for suite, expected in TESTS.items():
        require(sorted(passed[suite]) == sorted(expected), "missing or repeated test in " + suite)
    counts = [int(m[1]) for line in lines if (m := re.fullmatch(r"Ran (\d+) tests in [0-9.]+s", line))]
    require(counts == [26, 5, 12] and lines.count("OK") == 3, "incomplete run")

    def digest(pattern):
        values = [m[1] for line in lines if (m := re.fullmatch(pattern, line))]
        require(len(values) == 1, "missing or ambiguous digest")
        return values[0]

    sha = "([a-f0-9]{64})"
    hashes = {
        "previous": digest(sha + "  engine-rs/target/debug/deliver-engine"),
        "current": digest(sha + "  engine-rs/target/release/deliver-engine"),
        "updater": digest(sha + "  updater-rs/target/release/deliver-update"),
        "node": digest(host.lower() + "-x64 node " + sha),
        "kimi": digest(sha + r"  .*/package/dist/main\.mjs"),
    }
    require(hashes["previous"] != hashes["current"], "identical engines")
    return dict(host=host, arch="x86_64", revision=commit, kimi="2.11.0", sha256=hashes,
                tests=passed, log_sha256=hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    print(json.dumps(extract(Path(sys.argv[1]).read_bytes(), *sys.argv[2:]), indent=2))
