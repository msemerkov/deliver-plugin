"""Disposable signed store for clients123. No signing material survives setup."""

import json
import os
import shlex
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import patch

from seal123 import pack, encode, sign, rotation

UPDATER = (
    Path(__file__).resolve().parents[2] / "updater-rs/target/release/deliver-update"
)


class Store:
    def __init__(self, root, cli, home):
        self.launcher = root / "deliver-update"
        shutil.copy2(UPDATER, self.launcher)
        self.neutral = root / "empty-home"
        self.neutral.mkdir()
        self.path = root / "store"
        self.current = self.path / "current"
        self.home = home
        self.second = root / "foreign"
        first = root / "first"
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "key"
            other = Path(tmp) / "other"
            public = Path(tmp) / "public"
            for private in (key, other):
                subprocess.run(
                    ["openssl", "genpkey", "-algorithm", "ED25519", "-out", private],
                    check=True,
                )
            subprocess.run(
                [
                    "openssl",
                    "pkey",
                    "-in",
                    key,
                    "-pubout",
                    "-outform",
                    "DER",
                    "-out",
                    public,
                ],
                check=True,
            )
            sign(encode(pack(cli.previous, 1)), key, first)
            raw = encode(pack(cli.current, 2))
            sign(raw, other, self.second)
            incoming = Path(tmp) / "incoming"
            subprocess.run(
                [
                    "openssl",
                    "pkey",
                    "-in",
                    other,
                    "-pubout",
                    "-outform",
                    "DER",
                    "-out",
                    incoming,
                ],
                check=True,
            )
            body = rotation(public, incoming, 1, 2)
            self.proofs = [root / "outgoing.sig", root / "incoming.sig"]
            for private, path in zip((key, other), self.proofs):
                sign(body, private, path)
            self.run("init", public)
        self.activate("install", first)

    def run(self, cmd, *args, reject=False):
        result = subprocess.run(
            [UPDATER, cmd, self.path, *args],
            env=dict(PATH="/nonexistent", HOME=str(self.home)),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if reject:
            assert result.returncode == 1 and "invalid signature" in result.stderr, (
                result
            )
            return
        assert result.returncode == 0, result
        return Path(result.stdout.strip()) if result.stdout else None

    def verify(self, number):
        release = self.path / "releases" / str(number)
        assert self.run("verify") == self.current.resolve(strict=True) == release
        return release

    def activate(self, cmd, arg):
        installed = self.run(cmd, arg)
        assert installed == self.verify(2 if arg == self.second else 1)

    def update(self):
        self.run("rotate", *self.proofs)
        self.activate("install", self.second)

    def rollback(self):
        self.activate("select", "1")

    def switch_live(self, host, phase):
        name = "one" if phase == "update" else "two"
        release = self.run("pin", name)
        with patch.object(host, "home", self.neutral):
            proc = host.run(
                self.launcher,
                "launch",
                self.path,
                name,
                "codex",
                host.options.codex,
                "--",
                "app-server",
            )

        def request(idx, method, **params):
            print(
                json.dumps(dict(jsonrpc="2.0", id=idx, method=method, params=params)),
                file=proc.stdin,
                flush=True,
            )
            for line in proc.stdout:
                message = json.loads(line)
                if message.get("id") == idx:
                    return message["result"]
            raise RuntimeError("pinned Codex app-server exited")

        def check(idx):
            (hook,) = request(idx, "hooks/list")["data"][0]["hooks"]
            assert hook["enabled"] and hook["trustStatus"] == "trusted"
            assert shlex.split(hook["command"]) == [
                str(release / "plugin/bin/deliver-engine"),
                "chat-gate",
                "codex",
            ]
            return hook["currentHash"]

        try:
            request(
                1,
                "initialize",
                clientInfo=dict(name="deliver", version="1"),
                capabilities=dict(experimentalApi=True),
            )
            before = check(2)
            if phase == "update":
                self.update()
            else:
                self.rollback()
            assert check(3) == before and proc.poll() is None
            return dict(
                profile=name, sequence=int(release.name), trusted_before_and_after=True
            )
        finally:
            proc.kill()
            proc.communicate(timeout=10)

    def refresh_codex(self, release):
        # Only the fixture profile contains a single, exclusively managed hook.
        target = self.home / ".codex/hooks.json"
        temp = target.with_suffix(".new")
        shutil.copyfile(release / "codex/hooks.json", temp)
        os.replace(temp, target)

    def prepare(self, name):
        profile = self.run("profile", name)
        with (profile / ".kimi-code/config.toml").open("ab") as config:
            config.write((self.home / ".kimi-code/config.toml").read_bytes())

    def clients(self, name, host, server, discover):
        profile = self.run("resume-profile", name)
        release = self.run("pin", name)
        config = profile / ".codex/config.toml"
        before = config.read_bytes() if config.exists() else None
        original = host.run
        clients = {
            getattr(host.options, key): ("antigravity" if key == "agy" else key)
            for key in ("claude", "codex", "kimi", "agy")
        }
        seen = set()

        def run(exe, *args, **env):
            if exe not in clients:
                return original(exe, *args, **env)
            client = clients[exe]
            seen.add(client)
            # The Rust launcher must supply the profile to the child itself.
            with patch.object(host, "home", self.neutral):
                return original(
                    self.launcher,
                    "launch",
                    self.path,
                    name,
                    client,
                    exe,
                    "--",
                    *args,
                    **env,
                )

        print("launch", name, release.name, flush=True)
        with patch.object(host, "home", profile), patch.object(host, "run", run):
            checks = discover(
                release,
                server,
                "install" if before is None else "resume",
                launched=True,
            )
        assert all(checks.values()) and seen == set(clients.values())
        assert self.run("resume-profile", name) == profile
        if before is not None:
            assert config.read_bytes() == before
        return dict(sequence=int(release.name), clients=checks)

    def cleanup(self):
        for directory, _, _ in os.walk(self.path):
            Path(directory).chmod(0o700)
