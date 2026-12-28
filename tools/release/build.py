"""Build unsigned release binaries offline from HEAD on an Apple Silicon Mac.

Preload both Apple Rust targets, both Cargo.lock dependency sets and the two
platform images pinned in evals/portability/linux123.sh. Only committed Cargo
manifests, locks and src trees are built. The output must not already exist.
Keep the printed manifest_sha256 separately for verification before signing.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals/portability"))
from stage123 import binary_target

CRATES = {"updater-rs": "deliver-update", "engine-rs": "deliver-engine"}
INPUTS = [f"{crate}/{part}" for crate in CRATES for part in ("src", "Cargo.toml", "Cargo.lock")]
# Official platform-specific manifests already used by evals/portability/linux123.sh.
LINUX = {
    "linux-aarch64": ("arm64", "f0e216c245a1044e77982d24fd09991448bcd12648115cd6bf2ce1c3d63633a9"),
    "linux-x86_64": ("amd64", "c6d2b4f8115be78af2a07072f61cffbbb4d6c93b55a4712b922fb7391db6a2bc"),
}
MAC = {"macos-aarch64": "aarch64-apple-darwin", "macos-x86_64": "x86_64-apple-darwin"}
TARGETS = (*LINUX, *MAC)
CONTAINER = """
cd /tmp
tar --no-same-owner -xf -
for crate in engine-rs updater-rs; do
    cargo build --manifest-path "$crate/Cargo.toml" --locked --offline --release >&2
done
tar -cf - -C /tmp/engine-rs/target/release deliver-engine \
          -C /tmp/updater-rs/target/release deliver-update
"""


def git(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=ROOT, env=env)


def head():
    sha = git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("expected full commit ID")
    return sha


def export(source, sha):
    raw = git("archive", "--format=tar", sha, "--", *INPUTS)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        if archive.pax_headers.get("comment") != sha:
            raise ValueError("git archive commit mismatch")
        for item in archive:
            path = PurePosixPath(item.name)
            if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] not in CRATES:
                raise ValueError("invalid source path")
            if item.isdir():
                continue
            if not item.isreg():
                raise ValueError("expected ordinary source files")
            dest = source / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    if not all((source / entry).exists() for entry in INPUTS):
        raise ValueError("incomplete git archive")


def check_ancestors(source):
    for parent in source.resolve(strict=True).parents:
        for name in (".cargo/config", ".cargo/config.toml", "rust-toolchain", "rust-toolchain.toml"):
            if os.path.lexists(parent / name):
                raise ValueError("unexpected parent Cargo or Rustup configuration")


def dependencies(source):
    check_ancestors(source)
    # Keep compiler flags, wrappers, registry credentials and local Cargo
    # configuration out of the build. Only vendor sees the cached registry.
    home = source.parent / "home"
    home.mkdir()
    cargo = home / ".cargo"
    cargo.mkdir()
    env = dict(PATH=os.environ["PATH"], HOME=str(home), CARGO_HOME=str(cargo), TMPDIR=str(home),
               RUSTUP_AUTO_INSTALL="0",
               RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")))
    registry = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")) / "registry"
    # A separate CARGO_HOME has separate locks and cache bookkeeping.
    # Never allow its cleanup or unpacking to change an active Cargo registry.
    for name in ("cache", "index"):
        shutil.copytree(registry / name, cargo / "registry" / name)
    subprocess.run(["cargo", "vendor", "--locked", "--offline", "--quiet",
                    "--manifest-path", "engine-rs/Cargo.toml", "--sync", "updater-rs/Cargo.toml",
                    "vendor"], cwd=source, env=env, check=True, stdout=subprocess.DEVNULL)
    shutil.rmtree(cargo / "registry")
    (source / ".cargo").mkdir()
    (source / ".cargo/config.toml").write_text(
        '[source.crates-io]\nreplace-with = "offline"\n[source.offline]\ndirectory = "vendor"\n')
    return env


def linux_inputs(source, path):
    with tarfile.open(path, "w", format=tarfile.GNU_FORMAT) as stream:
        for directory in (*CRATES, ".cargo", "vendor"):
            stream.add(source / directory, arcname=directory)


def linux_binaries(target, path):
    arch, digest = LINUX[target]
    cmd = ["docker", "run", "--rm", "--pull=never", "--network", "none",
           "--platform", f"linux/{arch}", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges", "--user", "65534:65534",
           "--env", "CARGO_HOME=/tmp/cargo", "--env", "HOME=/tmp", "-i",
           f"rust:1.87-slim-bookworm@sha256:{digest}", "sh", "-ec", CONTAINER]
    with path.open("rb") as stream:
        raw = subprocess.check_output(cmd, stdin=stream)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for item in archive:
            if not item.isreg() or item.name not in CRATES.values() or item.name in files:
                raise ValueError("unexpected Docker output")
            files[item.name] = archive.extractfile(item).read()
    return files


def mac_binaries(target, source, env):
    check_ancestors(source)
    triple = MAC[target]
    files = {}
    for crate, name in CRATES.items():
        subprocess.run(["cargo", "build", "--release", "--offline", "--locked",
                        "--target", triple, "--manifest-path", f"{crate}/Cargo.toml"],
                       cwd=source, env=env, check=True)
        files[name] = (source / crate / "target" / triple / "release" / name).read_bytes()
    return files


def save(directory, target, files):
    if set(files) != set(CRATES.values()) or len(set(files.values())) != 2:
        raise ValueError(f"{target}: two distinct binaries required")
    dest = directory / target
    dest.mkdir()
    for name, data in files.items():
        if binary_target(data) != target:
            raise ValueError(f"{target}: wrong architecture for {name}")
        path = dest / name
        path.write_bytes(data)
        path.chmod(0o500)


def manifest(directory, sha):
    files = {}
    for target in TARGETS:
        for name in CRATES.values():
            path = directory / target / name
            data = path.read_bytes()
            if binary_target(data) != target:
                raise ValueError(f"{target}: wrong architecture for {name}")
            files[f"{target}/{name}"] = hashlib.sha256(data).hexdigest()
    data = json.dumps(dict(commit=sha, files=files), sort_keys=True, separators=(",", ":")).encode()
    with (directory / "manifest.json").open("xb") as file:
        file.write(data)
    return hashlib.sha256(data).hexdigest()


def build(out):
    if os.path.lexists(out):
        raise FileExistsError(out)
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise ValueError("release builds require a native Apple Silicon Mac")
    sha = head()
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "source"
        source.mkdir()
        export(source, sha)
        env = dependencies(source)
        bundle = Path(work) / "linux.tar"
        linux_inputs(source, bundle)
        with tempfile.TemporaryDirectory(dir=out.parent) as stage:
            product = Path(stage) / "unsigned"
            product.mkdir(mode=0o700)
            for target in TARGETS:
                print(f"Building {target} from {sha}", file=sys.stderr, flush=True)
                files = (mac_binaries(target, source, env) if target in MAC
                         else linux_binaries(target, bundle))
                save(product, target, files)
            if head() != sha:
                raise ValueError("HEAD changed during build")
            (product / "commit.txt").write_text(sha + "\n")
            fingerprint = manifest(product, sha)
            if os.path.lexists(out):
                raise FileExistsError(out)
            product.rename(out)
    print(f"manifest_sha256={fingerprint}", file=sys.stderr)
    return sha


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="new directory for binaries, commit.txt and manifest.json")
    args = parser.parse_args()
    try:
        print(build(args.out))
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"build failed: {error}\n")
