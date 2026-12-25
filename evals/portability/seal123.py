"""Build host only. Pack trusted stage123 inputs, then sign the exact bytes offline."""

import argparse
import base64
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))


def pack(binary, number):
    from stage123 import stage

    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64"}[
        platform.machine()
    ]
    system = {"darwin": "macos", "linux": "linux"}[sys.platform]
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "stage"
        stage(binary, package, Path("/DELIVER_PREFIX"))
        files = {}
        for p in package.rglob("*"):
            if p.is_symlink():
                continue  # the verifier creates only the fixed adapter links
            if p.is_file():
                files[p.relative_to(package).as_posix()] = base64.b64encode(
                    p.read_bytes()
                ).decode()
        return dict(
            format="deliver-native-v1",
            target=f"{system}-{arch}",
            sequence=number,
            files=files,
        )


def encode(payload):
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def rotation(old, new, epoch, first):
    keys = [path.read_bytes() for path in (old, new)]
    if any(len(key) != 44 for key in keys):
        raise ValueError("expected two Ed25519 SPKI keys")
    return (
        b"deliver-rotation-v1\0"
        + epoch.to_bytes(8, "big")
        + first.to_bytes(8, "big")
        + b"".join(keys)
    )


def recovery(challenge, epoch, first, new):
    nonce = bytes.fromhex(challenge)
    der = new.read_bytes()
    if len(nonce) != 32 or len(der) != 44:
        raise ValueError("expected challenge and Ed25519 SPKI key")
    return (
        b"deliver-recovery-v1\0"
        + nonce
        + epoch.to_bytes(8, "big")
        + first.to_bytes(8, "big")
        + der
    )


def sign(raw, key, dest):
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "payload"
        source.write_bytes(raw)
        signature = subprocess.check_output(
            ["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", source]
        )
    if len(signature) != 64:
        raise ValueError("expected an Ed25519 signature")
    with dest.open("xb") as out:
        out.write(signature + raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("pack")
    build.add_argument("binary", type=Path)
    build.add_argument("sequence", type=int)
    build.add_argument("output", type=Path)
    rotate = commands.add_parser("rotation")
    rotate.add_argument("old", type=Path)
    rotate.add_argument("new", type=Path)
    rotate.add_argument("epoch", type=int)
    rotate.add_argument("first", type=int)
    rotate.add_argument("output", type=Path)
    recover = commands.add_parser("recovery")
    recover.add_argument("challenge")
    recover.add_argument("epoch", type=int)
    recover.add_argument("first", type=int)
    recover.add_argument("new", type=Path)
    recover.add_argument("output", type=Path)
    signer = commands.add_parser("sign")
    signer.add_argument("payload", type=Path)
    signer.add_argument("key", type=Path)
    signer.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action == "recovery":
        payload = recovery(args.challenge, args.epoch, args.first, args.new)
        with args.output.open("xb") as file:
            file.write(payload)
    elif args.action == "rotation":
        payload = rotation(args.old, args.new, args.epoch, args.first)
        with args.output.open("xb") as file:
            file.write(payload)
    elif args.action == "pack":
        data = encode(pack(args.binary, args.sequence))
        with args.output.open("xb") as file:
            file.write(data)
    else:
        sign(args.payload.read_bytes(), args.key, args.output)
