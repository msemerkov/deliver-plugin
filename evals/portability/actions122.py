"""Prepare a dedicated Actions tree locally or run one offline pair on its runner."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

import collect122

HERE = Path(__file__).resolve().parent
KITS = HERE.parent / "results/122"
FILES = ("actions122.py", "collect122.py", "results122.json", "native122.sha256",
         "run-native122.sh", "Dockerfile", "Dockerfile.122")


def kit(root, target):
    archive = root / f"deliver-122-{target}.tar"
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    lines = (HERE / "native122.sha256").read_text().splitlines()
    if lines.count(f"{actual}  {archive.name}") != 1:
        raise ValueError(f"unverified {archive.name}")
    return archive, actual


def stage(dest):
    archives = [kit(KITS, target)[0] for target in collect122.TARGETS]
    dest.mkdir()
    workflows = dest / ".github/workflows"
    workflows.mkdir(parents=True)
    shutil.copyfile(HERE / "actions122.yml", workflows / "actions122.yml")
    for src in [HERE / name for name in FILES] + archives:
        shutil.copyfile(src, dest / src.name)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def check_host(target):
    host = output("uname", "-sm")
    if host != collect122.TARGETS[target] or os.getuid() == 0:
        raise ValueError("unexpected host or root account")
    if target.startswith("darwin"):
        if output("/usr/sbin/sysctl", "-in", "sysctl.proc_translated") == "1":
            raise ValueError("translated macOS process")
        if target == "darwin-x86_64" and output("/usr/sbin/sysctl", "-in", "hw.optional.arm64") == "1":
            raise ValueError("Apple Silicon cannot stand in for Intel")
    if os.getenv("GITHUB_ACTIONS") == "true":
        expected = "ARM64" if target.endswith("arm64") else "X64"
        if os.environ["RUNNER_ARCH"] != expected or os.environ["CHECK_RUNNER"] != "github-hosted":
            raise ValueError("unexpected Actions runner")
    return host


def linux_image():
    docker = ["docker", "--host", "unix:///var/run/docker.sock"]
    if output(*docker, "info", "--format", "{{.OSType}}/{{.Architecture}}") != "linux/x86_64":
        raise ValueError("need local x86_64 Docker")
    for filename, tag, args in (
        ("Dockerfile", "deliver-121-check:amd64", []),
        ("Dockerfile.122", "deliver-122:amd64", ["--network", "none", "--build-arg", "ARCH=amd64"]),
    ):
        with (HERE / filename).open("rb") as recipe:
            subprocess.run([*docker, "build", "--platform", "linux/amd64", *args, "-t", tag, "-"],
                           stdin=recipe, check=True)
    return output(*docker, "image", "inspect", "--format", "{{.Id}}", "deliver-122:amd64")


def mac_compat(archive, host, log):
    # Hosted macOS has developer tools and sudo. Never emit native collection headers.
    policy = '''(version 1)(allow default)(deny network*)
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
        (deny process-exec (regex #"^/(usr|opt|Library|Users)/.*/(python[0-9.]*|pip[0-9.]*|cargo|rustc|clang|gcc|cc|brew|sudo)$"))'''
    with tempfile.TemporaryDirectory() as temp, log.open("xb") as stream:
        root = Path(temp).resolve()
        env = dict(PATH=os.environ["PATH"], HOME=str(root), TMPDIR=str(root), LC_ALL="C")
        stream.write(f"compatibility-only {host}\n".encode())
        stream.flush()
        result = subprocess.run(["/usr/bin/sandbox-exec", "-D", f"ROOT={root}", "-p", policy,
                                 "/bin/bash", "-ec", '''
            if /usr/bin/python3 -V >/dev/null 2>&1; then exit 4; fi
            tar -xf "$1"
            cd "$2"
            test "$(cat target)" = "$(uname -sm)"
            exec /bin/bash lifecycle.sh
        ''', "_", archive, archive.stem], cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT)
        stream.write(f"exit={result.returncode}\n".encode())
        result.check_returncode()
    raw = log.read_bytes()
    lines = raw.decode().splitlines()
    if lines[:2] != [f"compatibility-only {host}", f"{host} uid={os.getuid()}"]:
        raise ValueError("unexpected platform or output")
    collect122.verify_lifecycle(host, [f"expected={host} actual={host} uid={os.getuid()}", *lines[1:]])
    return hashlib.sha256(raw).hexdigest()


def run(target, dest):
    dest.mkdir()
    host = check_host(target)
    archive, digest = kit(HERE, target)
    linux = target == "linux-x86_64"
    image = linux_image() if linux else output("sw_vers", "-buildVersion")
    info = dict(target=target, host=host, kernel=platform.release(), image=image, kit_sha256=digest,
                scope="native-container" if linux else "compatibility-only", logs={},
                runner={k: os.getenv(k) for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA",
                                                 "RUNNER_ARCH", "ImageOS", "ImageVersion")})
    report = dest / "pair.json"
    report.write_text(json.dumps(info, indent=2))
    for n in (1, 2):
        log = dest / f"{target}-{n}.log"
        if linux:
            instance = f"linux-{n}"
            subprocess.run(["/bin/bash", HERE / "run-native122.sh", target, archive, instance,
                            image, log], check=True)
            checksum = collect122.verify(target, image, instance, log.read_bytes())
        else:
            checksum = mac_compat(archive, host, log)
        info["logs"][log.name] = checksum
        report.write_text(json.dumps(info, indent=2))
    print(report.read_text())
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(f"**{target}** — {info['scope']} · 2/2 · kit `{digest}`", file=summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(required=True, dest="command")
    commands.add_parser("stage").add_argument("dest", type=Path)
    runner = commands.add_parser("run")
    runner.add_argument("target", choices=collect122.TARGETS)
    runner.add_argument("dest", type=Path)
    args = cli.parse_args()
    if args.command == "stage":
        stage(args.dest)
    else:
        run(args.target, args.dest)
