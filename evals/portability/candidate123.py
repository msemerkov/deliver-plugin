"""Fingerprint the native release and the exact canonical unsigned package."""
import base64
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from seal123 import encode, pack
from stage123 import MANIFESTS, version_for

ROOT = Path(__file__).resolve().parents[2]


def candidate():
    engine = ROOT / "engine-rs/target/release/deliver-engine"
    updater = ROOT / "updater-rs/target/release/deliver-update"
    payload = pack(engine, 1)
    guard = "kimi/guard.json"
    files = payload["files"]
    command = json.loads(base64.b64decode(files[guard]))
    if command != "/DELIVER_PREFIX/plugin/bin/deliver-engine guard-main-checkout kimi || exit 2":
        raise ValueError("unexpected Kimi registration")
    for path in MANIFESTS:
        version = json.loads(base64.b64decode(files[path]))["version"]
        if version != version_for(path, payload["sequence"]):
            raise ValueError("wrong manifest version")
    guide = base64.b64decode(files["plugin/docs/admission.md"])
    if b'admit-claude JOB EXPORT' not in guide or "plugin/docs/legacy-workflow.md" in files:
        raise ValueError("invalid native workflow")
    return dict(target=payload["target"], guard=guard,
                engine_sha256=hashlib.sha256(engine.read_bytes()).hexdigest(),
                updater_sha256=hashlib.sha256(updater.read_bytes()).hexdigest(),
                payload_sha256=hashlib.sha256(encode(payload)).hexdigest())


def check_candidate(expected):
    if expected != candidate():
        raise ValueError("candidate differs from pinned release")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        check_candidate(json.loads(Path(sys.argv[1]).read_bytes()))
    elif len(sys.argv) == 1:
        print(json.dumps(candidate(), sort_keys=True))
    else:
        sys.exit("usage: candidate123.py [manifest.json]")
