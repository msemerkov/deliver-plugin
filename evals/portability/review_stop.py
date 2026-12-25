"""Portable SubagentStop adapter. Only an explicit first refusal may request a retry."""
import json
from pathlib import Path
import subprocess
import sys

VALIDATOR = Path(__file__).with_name("validate-review-json.sh")
RETRY = 42  # Private signal to the manifest. Python startup failures can also exit 2.


def reject(reason):
    print(json.dumps({"continue": False, "stopReason": reason, "systemMessage": reason}))


def main():
    event = json.load(sys.stdin)
    active = event.get("stop_hook_active", False)
    if type(active) is not bool:
        return reject("Deliver: invalid stop flag. Do not accept the report.")
    try:
        # Re-read the actual file on every invocation, including the correction.
        result = subprocess.run(["bash", str(VALIDATOR)], input=json.dumps(event), text=True,
                                stdout=subprocess.DEVNULL, timeout=6)
        if result.returncode == 0:
            return
    except (OSError, subprocess.TimeoutExpired):
        print("Deliver: could not run the bash review validator.", file=sys.stderr)
    if not active:
        print("Deliver: review validation failed. Correct the report and return its path once.",
              file=sys.stderr)
        return RETRY
    reject("Deliver: review rejected after retry. Check dependencies and validate the report before proceeding.")


if __name__ == "__main__":
    sys.exit(main())
