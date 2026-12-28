"""Offline release assembly, verification and explicit operator-only publication."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals/portability"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci
import build as builder
import seal123 as seal
import stage123 as stage

TARGETS = ("macos-aarch64", "macos-x86_64", "linux-aarch64", "linux-x86_64")
DOMAIN = b"deliver-update-index-v1\0"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def index_data(bundles, sequence):
    if not bundles or not bundles.keys() <= set(TARGETS) or not 1 <= sequence < 2**64:
        raise ValueError("invalid index")
    return DOMAIN + seal.encode(dict(version=stage.VERSION, sequence=sequence,
                                    bundles={k: sha(p.read_bytes()) for k, p in bundles.items()}))


def sign_index(bundles, sequence, key, dest):
    seal.sign(index_data(bundles, sequence), key, dest)


def versions():
    for crate, name in (("engine-rs", "deliver-engine"), ("updater-rs", "deliver-update")):
        path = ROOT / crate
        manifest = tomllib.loads((path / "Cargo.toml").read_text())["package"]
        locked = tomllib.loads((path / "Cargo.lock").read_text())["package"]
        if (manifest["name"] != name or manifest["version"] != stage.VERSION
                or [p["version"] for p in locked if p["name"] == name] != [stage.VERSION]):
            raise ValueError(f"{crate} version mismatch")
    market = json.loads((ROOT / ".claude-plugin/marketplace.json.in").read_bytes())
    entry, = market["plugins"]
    for plugin in [entry, *(json.loads((ROOT / p).read_bytes()) for p in stage.MANIFESTS.values())]:
        if plugin["name"] != "deliver" or plugin["version"] != stage.VERSION:
            raise ValueError("adapter version mismatch")


def revision(build):
    versions()
    commit = builder.head()
    if (build / "commit.txt").read_bytes() != (commit + "\n").encode():
        raise ValueError("wrong source revision")
    if (builder.git("status", "--porcelain", "--untracked-files=all")
            or any(not item.startswith(b"H ") for item in builder.git("ls-files", "-v", "-z").split(b"\0") if item)):
        raise ValueError("clean checkout required")
    return commit


def sources(dest, commit):
    import io
    roots = ("scripts", "schemas", ".claude-plugin", "adapters", "agents", "docs", "skills")
    raw = builder.git("archive", "--format=tar", commit, "--", *roots)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        if archive.pax_headers.get("comment") != commit:
            raise ValueError("archive revision mismatch")
        for item in archive:
            path = Path(item.name)
            if path.is_absolute() or ".." in path.parts or path.parts[0] not in roots:
                raise ValueError("unexpected path")
            if item.isdir():
                continue
            if not item.isreg():
                raise ValueError("ordinary files required")
            target = dest / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as file:
                file.write(archive.extractfile(item).read())


def contents(build, public, rescue, sequence):
    import base64

    # Adapter files are byte-identical across targets. Run only the local engine.
    local = build / "macos-aarch64"
    with tempfile.TemporaryDirectory() as work:
        source = Path(work).resolve()
        sources(source, (build / "commit.txt").read_text().strip())
        previous = stage.ROOT
        try:
            stage.ROOT = source
            common = seal.pack(local / "deliver-engine", sequence)
            installer = (source / "scripts/install.sh").read_bytes()
        finally:
            stage.ROOT = previous
    seal.bootstrap(local / "deliver-update", public, rescue, sequence)
    for target in TARGETS:
        engine, updater = [(build / target / name).read_bytes()
                           for name in ("deliver-engine", "deliver-update")]
        if engine == updater or any(stage.binary_target(b) != target for b in (engine, updater)):
            raise ValueError(f"mismatched binaries for {target}")
        files = {**common["files"], stage.ENGINE: base64.b64encode(engine).decode()}
        kit = seal.BOOT_DOMAIN + seal.BOOT_FIELDS.pack(
            hashlib.sha256(updater).digest(), sequence, public.read_bytes(), rescue.read_bytes())
        yield target, seal.encode(dict(common, files=files, target=target)), {
            "deliver": updater, "deliver-update": updater, "bootstrap.kit": kit,
            "install.sh": installer,
        }


def archive(target):
    return f"deliver-{stage.VERSION}-{target.replace('aarch64', 'arm64')}.tar.gz"


def write_archive(path, files):
    import io
    with tarfile.open(path, "x:gz") as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o755 if name in ("deliver", "deliver-update", "install.sh") else 0o644
            tar.addfile(entry, io.BytesIO(data))


def check_archive(path, expected):
    with tarfile.open(path, "r:gz") as tar:
        seen = set()
        for item in tar:
            mode = 0o755 if item.name in ("deliver", "deliver-update", "install.sh") else 0o644
            if (not item.isfile() or item.mode != mode or item.name in seen
                    or item.name not in expected or item.size != len(expected[item.name])
                    or tar.extractfile(item).read() != expected[item.name]):
                raise ValueError("unexpected archive member")
            seen.add(item.name)
        if seen != expected.keys():
            raise ValueError("missing archive member")


def verify(public, signed, expected):
    if signed[64:] != expected or len(signed) < 64:
        raise ValueError("wrong signed payload")
    with tempfile.TemporaryDirectory() as work:
        sig, data = Path(work) / "signature", Path(work) / "data"
        sig.write_bytes(signed[:64])
        data.write_bytes(expected)
        subprocess.run(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER",
                        "-inkey", public, "-sigfile", sig, "-in", data], check=True,
                       stdout=subprocess.DEVNULL)


def checksums(out):
    names = [*(archive(t) for t in TARGETS), "update.index", "source.json", "release.der"]
    return "".join(f"{sha((out / n).read_bytes())}  {n}\n" for n in sorted(names)).encode()


def metadata(commit, sequence, rescue):
    return seal.encode(dict(commit=commit, sequence=sequence, version=stage.VERSION,
                            recovery_sha256=sha(rescue.read_bytes())))


def audit(build, out, public, rescue, sequence):
    commit = revision(build)
    expected = {*(archive(t) for t in TARGETS), "update.index", "source.json", "release.der",
                "SHA256SUMS", "SHA256SUMS.sig"}
    if (out.is_symlink() or {p.name for p in out.iterdir()} != expected or
            any(p.is_symlink() or not p.is_file() for p in out.iterdir())):
        raise ValueError("unexpected release inventory")
    if ((out / "source.json").read_bytes() != metadata(commit, sequence, rescue)
            or (out / "release.der").read_bytes() != public.read_bytes()):
        raise ValueError("incorrect metadata")
    sums = checksums(out)
    if (out / "SHA256SUMS").read_bytes() != sums:
        raise ValueError("checksum mismatch")
    verify(public, (out / "SHA256SUMS.sig").read_bytes() + sums, sums)
    with tempfile.TemporaryDirectory() as work:
        bundles = {}
        for target, payload, files in contents(build, public, rescue, sequence):
            path = out / archive(target)
            with tarfile.open(path, "r:gz") as tar:
                member = tar.getmember("release.bundle")
                if not member.isfile() or member.size != len(payload) + 64:
                    raise ValueError("invalid bundle")
                signed = tar.extractfile(member).read()
            verify(public, signed, payload)
            check_archive(path, dict(files, **{"release.bundle": signed}))
            bundles[target] = Path(work) / target
            bundles[target].write_bytes(signed)
        verify(public, (out / "update.index").read_bytes(), index_data(bundles, sequence))
    return commit


def assemble(build, out, public, rescue, sequence, key):
    commit = revision(build)
    if out.exists() or out.is_symlink():
        raise FileExistsError(out)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        folder = Path(tmp) / "release"
        folder.mkdir()
        bundles = {}
        for target, payload, files in contents(build, public, rescue, sequence):
            bundles[target] = Path(tmp) / target
            seal.sign(payload, key, bundles[target])
            files["release.bundle"] = bundles[target].read_bytes()
            write_archive(folder / archive(target), files)
        sign_index(bundles, sequence, key, folder / "update.index")
        (folder / "release.der").write_bytes(public.read_bytes())
        (folder / "source.json").write_bytes(metadata(commit, sequence, rescue))
        sums = checksums(folder)
        (folder / "SHA256SUMS").write_bytes(sums)
        seal.sign(sums, key, Path(tmp) / "signed")
        (folder / "SHA256SUMS.sig").write_bytes((Path(tmp) / "signed").read_bytes()[:64])
        audit(build, folder, public, rescue, sequence)
        folder.rename(out)


def verify_build(build, commit, fingerprint):
    if build.is_symlink() or any((build / entry).is_symlink()
                                 for entry in ("manifest.json", "commit.txt", *TARGETS)):
        raise ValueError("redirected build")
    raw = (build / "manifest.json").read_bytes()
    if sha(raw) != fingerprint:
        raise ValueError("untrusted build manifest")
    files = {}
    for target in TARGETS:
        for name in ("deliver-engine", "deliver-update"):
            path = build / target / name
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("invalid binary path")
            data = path.read_bytes()
            if stage.binary_target(data) != target:
                raise ValueError("wrong binary architecture")
            files[f"{target}/{name}"] = sha(data)
    if raw != seal.encode(dict(commit=commit, files=files)) or len(set(files.values())) != 8:
        raise ValueError("binary identity mismatch")


def clearance(commit, run, performance):
    for identifier, perf in [(run, False), (performance, True)]:
        passed, results = ci.check(identifier, commit, performance=perf)
        if not passed:
            raise ValueError(f"release blocked by {identifier}: {results}")


def publish(out, commit, approval):
    tag = "deliver--v" + stage.VERSION
    digest = sha((out / "SHA256SUMS").read_bytes())
    if approval != f"{tag}@{commit}@{digest}":
        raise ValueError("approval must bind tag, commit and SHA256SUMS")
    # Create once, never update an existing tag. A failed upload needs manual inspection.
    ref = "refs/tags/" + tag
    created = json.loads(subprocess.check_output([
        "gh", "api", "--hostname", "github.com", "--method", "POST",
        f"repos/{ci.REPO}/git/refs", "-f", f"ref={ref}", "-f", f"sha={commit}"]))
    for record in (created, ci.api("git/ref/tags/" + tag)):
        if (record["ref"] != ref or record["object"]["type"] != "commit"
                or record["object"]["sha"] != commit):
            raise ValueError("unexpected tag target")
    subprocess.run(["gh", "release", "create", tag, "--repo", f"github.com/{ci.REPO}",
                    "--verify-tag", "--title", f"Deliver {stage.VERSION}", "--generate-notes",
                    *sorted(out.iterdir())], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["assemble", "verify", "ready", "publish"])
    for name in ("build", "out", "public", "rescue"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--sequence", type=int, required=True)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--run", type=int)
    parser.add_argument("--performance", type=int)
    parser.add_argument("--approval")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        if args.build.is_symlink():
            raise ValueError("redirected build")
        snapshot = Path(work) / "build"
        snapshot.mkdir()
        for target in TARGETS:
            if (args.build / target).is_symlink():
                raise ValueError("redirected target")
            (snapshot / target).mkdir()
        for rel in ["manifest.json", "commit.txt",
                    *(f"{t}/{name}" for t in TARGETS for name in ("deliver-engine", "deliver-update"))]:
            source = args.build / rel
            if source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1:
                raise ValueError("invalid input")
            shutil.copyfile(source, snapshot / rel, follow_symlinks=False)
        args.build = snapshot
        process(args, parser)


def process(args, parser):
    commit = revision(args.build)
    verify_build(args.build, commit, args.manifest_sha256)
    (args.build / "macos-aarch64/deliver-engine").chmod(0o500)
    inputs = (args.build, args.out, args.public, args.rescue, args.sequence)
    if args.action == "assemble":
        if not args.key:
            parser.error("--key required to sign")
        assemble(*inputs, args.key)
    else:
        if args.key:
            parser.error("verification and upload require no private key")
        audit(*inputs)
    if args.action in ("ready", "publish"):
        if not args.run or not args.performance:
            parser.error("both workflow IDs required")
        clearance(commit, args.run, args.performance)
    if args.action == "publish":
        # Recheck after network calls. Upload from a private snapshot only.
        with tempfile.TemporaryDirectory() as work:
            snapshot = Path(work) / "assets"
            shutil.copytree(args.out, snapshot, symlinks=True)
            audit(args.build, snapshot, args.public, args.rescue, args.sequence)
            publish(snapshot, commit, args.approval)
    print(json.dumps({"action": args.action, "version": stage.VERSION, "commit": commit,
                      "checksums": sha((args.out / "SHA256SUMS").read_bytes())}))


if __name__ == "__main__":
    main()
