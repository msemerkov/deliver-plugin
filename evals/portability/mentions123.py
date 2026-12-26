"""Measure explicit Codex skill expansion in the offline #123 Linux container."""
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hosts122 import Replies
from stage123 import stage


class Observer(Replies):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if "/responses" in self.path:
            self.server.observed.append(all(label in raw for label in
                (b"## Select workflow", b"## Current action", b"deliver-engine mode")))
        self.rfile = io.BytesIO(raw)
        super().do_POST()


def measure(root, server, linked):
    home = root / ("link" if linked else "copy")
    conf = home / ".codex"
    conf.mkdir(parents=True)
    source = root / "staged/codex/skills"
    if linked:
        (conf / "skills").symlink_to(source)
    else:
        shutil.copytree(source, conf / "skills")
    (conf / "config.toml").write_text(f'''model_provider="fixture"
model="gpt-5"
[model_providers.fixture]
name="fixture"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
''')
    env = dict(HOME=str(home), CODEX_HOME=str(conf), PATH="/usr/bin:/bin")
    rows = {}
    for prefix in ("", "$deliver", "$deliver:deliver"):
        server.observed = []
        result = subprocess.run(
            ["/tmp/codex", "exec", "--ephemeral", "--json", (prefix + " fixture").strip()],
            cwd=root / "repo", env=env, capture_output=True, timeout=60, check=True,
        )
        if b"Done" not in result.stdout or len(server.observed) != 1:
            raise ValueError("missing or ambiguous local response")
        rows[prefix or "control"] = server.observed[0]
    if rows != {"control": False, "$deliver": True, "$deliver:deliver": False}:
        raise ValueError(f"unexpected skill expansion {rows}")
    return rows


if __name__ == "__main__":
    if (not Path("/.dockerenv").exists() or os.getuid() == 0
            or {name for _, name in socket.if_nameindex()} != {"lo"}):
        raise SystemExit("use isolated Docker without external network")
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), Observer
    ) as server:
        server.calls = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        root = Path(tmp)
        stage(Path("/tmp/engine-rs/target/release/deliver-engine"), root / "staged", None)
        subprocess.run(["git", "init", "-q", root / "repo"], check=True)
        for linked in (True, False):
            print(json.dumps({"linked": linked, "expanded": measure(root, server, linked)}), flush=True)
        server.shutdown()
