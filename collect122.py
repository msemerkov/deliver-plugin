"""Check two logs per native target against an independently supplied inventory."""
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).parent
TARGETS = {"darwin-arm64": "Darwin arm64", "darwin-x86_64": "Darwin x86_64",
           "linux-x86_64": "Linux x86_64"}


def verify(target, image, instance, raw):
    platform = TARGETS[target]
    lines = raw.decode().splitlines()
    expected = [r.split()[0] for r in (HERE / "native122.sha256").read_text().splitlines()
                if r.split()[1] == f"deliver-122-{target}.tar"]
    isolation = "local-docker-none" if platform.startswith("Linux") else "mac-sandbox"
    if len(expected) != 1 or lines[:4] != [
        f"target={target} instance={instance} image={image}", f"host={platform}",
        f"sha256={expected[0]}", f"isolation={isolation}"]:
        raise ValueError("inventory, isolation or kit mismatch")
    verify_lifecycle(platform, lines[4:])
    return hashlib.sha256(raw).hexdigest()


def verify_lifecycle(platform, lines):
    prefix = f"expected={platform} actual={platform} uid="
    uid = lines[0][len(prefix):]
    if not lines[0].startswith(prefix) or not uid.isdecimal() or int(uid) <= 0:
        raise ValueError("wrong runtime platform or UID")
    baseline = json.loads((HERE / "results122.json").read_text())["mac"]["log"][1:]
    tail = [f"{platform} uid={uid}", *baseline, "exit=0"]
    if lines[-len(tail):] != tail or sum(s.startswith("exit=") for s in lines) != 1:
        raise ValueError("incomplete or failed lifecycle")


def collect(root, inventory):
    result = {}
    for target, platform in TARGETS.items():
        try:
            row = inventory[target]
            instances = row["instances"]
            if (row["physical"] != platform or row["clean_offline_native"] is not True
                    or not row["image"] or not isinstance(instances, list)
                    or len(instances) != 2 or len(set(instances)) != 2 or not all(instances)):
                raise ValueError("need native inventory and two independent restores")
            hashes = [verify(target, row["image"], instance, (root / f"{target}-{n}.log").read_bytes())
                      for n, instance in enumerate(instances, 1)]
            result[target] = {"ok": True, "logs_sha256": hashes}
        except (OSError, KeyError, TypeError, IndexError, ValueError) as error:
            result[target] = {"ok": False, "reason": str(error)}
    return result


if __name__ == "__main__":
    root = Path(sys.argv[1])
    summary = collect(root, json.loads((root / "inventory.json").read_text()))
    print(json.dumps(summary, indent=2))
    sys.exit(0 if all(row["ok"] for row in summary.values()) else 4)
