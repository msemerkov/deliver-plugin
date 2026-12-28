"""Offline-only guard and synthetic Responses endpoint. No upstream network or credentials."""
import hashlib
import io
from http.server import HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
OLD = HERE.parent / "experiment93"
sys.path.insert(0, str(HERE))
sys.path.append(str(OLD))
import loopback
from budget97 import Ledger, MODEL, Stop
import isolation97
from timing97 import Recorded
from quota97 import OfflineSource


def supervise(book, worker, port, args, timeout=30, *, timer=None):
    prefix, env = isolation97.command(worker, book.root.parent, port)
    book.check()
    def remaining():
        book.check()
        if timer is not None:
            if timer.book is not book:
                raise Stop("foreign timer")
            try:
                return timer.check()
            except TimeoutError as exc:
                raise Stop("active time exhausted") from exc
        return float("inf")

    remaining()
    end = time.monotonic() + timeout
    with tempfile.TemporaryFile(dir=book.root) as receipt:
        with subprocess.Popen([sys.executable, "-IB", OLD / "guard.py", str(receipt.fileno())],
                              cwd=worker / "work", pass_fds=(receipt.fileno(),), env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as guard:
            try:
                remaining()
                guard.stdin.write((json.dumps([prefix + list(map(str, args)), None, None])+"\n").encode())
                guard.stdin.flush()
                while guard.poll() is None:
                    left = remaining()
                    if time.monotonic() >= end:
                        raise Stop("watchdog timeout")
                    time.sleep(min(.025,left))
                remaining()
                receipt.seek(0)
                if guard.returncode or receipt.read() != b"complete\n" or book.report()["pending"]:
                    raise Stop("incomplete worker")
            except BaseException:
                if not book.failed and not book.data["stop"]:
                    book.halt("observer stopped")
                raise
            finally:
                # The independent guard owns the process group. EOF also works on observer death.
                guard.stdin.close()
                guard.wait(timeout=10)


class Fixture(loopback.Handler):
    def do_POST(self):
        server = self.server
        book = server.book
        try:
            if self.path != "/v1/responses" or self.headers.get("Authorization"):
                raise Stop("unexpected endpoint")
            length = int(self.headers["Content-Length"])
            if not 0 < length < 1000000:
                raise Stop("invalid body")
            raw = self.rfile.read(length)
            payload = json.loads(raw)
            self.rfile = io.BytesIO(raw)
            if payload["model"] != MODEL or payload.get("service_tier") not in (None, "default"):
                raise Stop("wrong model or speed")
            # This fixture has a fixed response. These bounds are not live CLI estimates.
            server.timer.check()
            key = f"req-{server.calls}"
            book.reserve(key, 1, server.arm, "lead", MODEL, "standard", 100, 20)
            # Intercept the fixture's actual completion record before returning it.
            target = self.wfile
            if server.stall:
                super().do_POST()
                return
            buffer = io.BytesIO()
            self.wfile = buffer
            try:
                super().do_POST()
            finally:
                self.wfile = target
            raw = buffer.getvalue()
            events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith(b"data: ")]
            completed, = [e["response"] for e in events if e["type"] == "response.completed"]
            if completed["model"] != "fixture" or completed["status"] != "completed":
                raise Stop("unexpected fixture response")
            u = completed["usage"]
            if u["total_tokens"] != u["input_tokens"] + u["output_tokens"]:
                raise Stop("inconsistent usage")
            book.finish(key, completed["id"], u["input_tokens"],
                        u["input_tokens_details"]["cached_tokens"], u["output_tokens"])
            if server.stop_next:
                # Require a second Responses request within this same CLI turn.
                server.book.quota.percent = 90
                item = dict(type="function_call", id="fc_quota", call_id="call_quota",
                            name="list_mcp_resources", arguments="{}")
                completed["output"] = [item]
                target.write(raw.split(b"\r\n\r\n", 1)[0]+b"\r\n\r\n")
                for event in (events[0], dict(type="response.output_item.done", item=item, output_index=0),
                              events[-1]):
                    target.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
            else:
                target.write(raw)
        except Exception as exc:
            if not book.failed and not book.data["stop"]:
                book.halt("gateway failed")
            server.error = str(exc)
            self.close_connection = True


def workspace(worker):
    for folder in ("work", "scratch", "store/profiles/active/.codex"):
        (worker / folder).mkdir(parents=True)


def trial(cli, arm, case):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        worker = base / "worker"
        workspace(worker)
        private = base / "private"
        private.mkdir()
        local = worker / "codex"
        shutil.copy2(cli, local)
        with local.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != "80203a1d83c9e8ec14ae4089f33adc3cd0d9df1007498cb129f14b2fe811316c":
                raise ValueError("unverified client")
        tariff = 40000 if case in ("tokens", "usd") else "subscription"
        source = OfflineSource(90 if case == "stop" else 4)
        with Ledger.create(private / "budget", tariff, quota=source) as book, HTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.timer = Recorded(book,"01",arm)
            if case in ("tokens", "usd"):
                # Synthetic prior usage. No API requests are made to seed the ledger.
                remaining = (1000000 if arm == "light" else 1500000) - 100 if case == "tokens" else 670490
                for index in range(10):
                    count = min(remaining, 190000)
                    key = f"seed-{index}"
                    inp, out = (count-1, 1) if case == "tokens" else (5, count-1)
                    book.reserve(key, 1, arm, "reviewer", MODEL, "standard", inp, out)
                    book.finish(key, key, inp, inp if case == "tokens" else 0, out)
                    remaining -= count
                    if remaining == 0:
                        break
            server.book, server.arm = book, arm
            server.calls = 0
            server.answer = "OK"
            server.stop_next = case == "second"
            if server.stop_next:
                source.percent = 89
            server.stall = case == "lost"
            server.disconnected = threading.Event()
            server.error = None
            def before():
                if server.stall:
                    book.path.unlink()
            server.before_answer = before
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            stopped = False
            try:
                args = [local, *loopback.flags(server), "exec", "--skip-git-repo-check",
                        "--json", "-m", MODEL, "Return OK without using any tools."]
                supervise(book, worker, server.server_port, args, timer=server.timer)
                server.timer.finish()
            except Stop:
                stopped = True
            finally:
                server.shutdown()
                thread.join()
            if (server.calls != int(case in ("ok", "lost", "second")) or stopped != (case != "ok")
                    or (case == "lost" and not server.disconnected.is_set())
                    or (case == "second" and (source.reads != 2 or book.report()["tokens"] != 90))
                    or (case in ("stop", "second") and book.data["stop"] != "subscription not verified")
                    or (case == "tokens" and book.data["stop"] != "arm tokens")
                    or (case == "usd" and book.data["stop"] != "block USD")
                    or (case == "ok" and book.report()["tokens"] != 90)):
                raise RuntimeError((case, server.calls, server.error, book.report()))
            print(json.dumps(dict(arm=arm, case=case, fixture_calls=server.calls, stopped=stopped)), flush=True)


if __name__ == "__main__":
    for arm in ("light", "full"):
        for case in ("ok", "stop", "second", "tokens", "usd", "lost"):
            trial(Path(sys.argv[1]), arm, case)
