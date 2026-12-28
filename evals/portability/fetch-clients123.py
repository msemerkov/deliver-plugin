"""Download test CLI binaries only. No package scripts, installation or execution."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile


def fetch(url, path):
    subprocess.run(["curl", "--proto", "=https", "-fsSL", "--retry", "2",
                    "--max-time", "300", url, "-o", path], check=True)


def manifest(url):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "manifest"
        fetch(url, path)
        return json.loads(path.read_bytes())


def download(target, dest, name):
    osname, arch = target.split("-")
    checksum = hashlib.sha512
    if name == "node" and target == "darwin-arm64":
        # The npm mirror lacks this build. Pin the official SHASUMS256 entry.
        url = "https://nodejs.org/dist/v24.15.0/node-v24.15.0-darwin-arm64.tar.gz"
        digest = "372331b969779ab5d15b949884fc6eaf88d5afe87bde8ba881d6400b9100ffc4"
        checksum = hashlib.sha256
    elif name == "agy":
        key = osname + "_" + ("amd64" if arch == "x64" else arch)
        info = manifest("https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/" + key + ".json")
        url, digest = info["url"], info["sha512"]
    else:
        pkg = {"codex": "@openai%2fcodex/0.180.0-" + target,
               "claude": "@anthropic-ai%2fclaude-code-" + target + "/2.1.358",
               "node": "node-" + target + "/24.15.0",
               "kimi": "@moonshot-ai%2fkimi-code/2.11.0"}[name]
        info = manifest("https://registry.npmjs.org/" + pkg)["dist"]
        kind, data = info["integrity"].split("-", 1)
        if kind != "sha512":
            raise ValueError(kind)
        url, digest = info["tarball"], base64.b64decode(data).hex()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "file"
        fetch(url, path)
        raw = path.read_bytes()
        if checksum(raw).hexdigest() != digest:
            raise ValueError("checksum mismatch")
        if name == "kimi":
            with tarfile.open(path) as archive:
                archive.extractall(dest, filter="data")
            raw = b'#!/bin/sh\nd=$(dirname "$0")\nexec "$d/node" "$d/package/dist/main.mjs" "$@"\n'
        else:
            with tarfile.open(path) as archive:
                files = [m for m in archive if m.isfile()]
                matches = [m for m in files if Path(m.name).name in (name, "antigravity" if name == "agy" else name + ".exe")]
                if len(matches) != 1:
                    raise ValueError([m.name for m in files])
                raw = archive.extractfile(matches[0]).read()
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / name
        with out.open("xb") as f:
            f.write(raw)
        out.chmod(0o755)
        print(target, name, hashlib.sha256(raw).hexdigest(), flush=True)


if __name__ == "__main__":
    for client in sys.argv[3:] or ["codex", "claude", "node", "kimi", "agy"]:
        if client not in ("codex", "claude", "node", "kimi", "agy"):
            raise ValueError(client)
        download(sys.argv[1], Path(sys.argv[2]), client)
