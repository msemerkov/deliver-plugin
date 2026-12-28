"""Loopback-only retry fault injection for the pinned CLI. Disposable empty account."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steps97 as s
from quota97 import OfflineSource


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        srv = self.server
        srv.calls += 1
        if self.headers.get("Authorization") or not self.path.endswith("/responses"):
            self.send_error(403)
            return
        self.rfile.read(int(self.headers["Content-Length"]))
        n = srv.calls
        if n == srv.fail and srv.fault == "disconnect":
            self.close_connection = True
            return
        if n == srv.fail and srv.fault in ("503", "429", "401"):
            self.send_error(int(srv.fault))
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(kind, **params):
            data = json.dumps(dict(type=kind, **params))
            self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())

        res = dict(id=f"resp_{n}", model=s.MODEL, object="response", created_at=1700000000,
                   status="in_progress", output=[])
        emit("response.created", response=res)
        if n == srv.fail and srv.fault == "stream":
            return
        if n == 1:
            item = dict(type="function_call", id="fc_1", call_id="call_1", name=s.TOOL, arguments="{}")
            srv.source.percent = srv.next_percent
        else:
            item = dict(type="message", role="assistant", id="msg_1", status="completed",
                        content=[dict(type="output_text", text="P97OK", annotations=[])])
        emit("response.output_item.done", item=item, output_index=0)
        res.update(status="completed", output=[item], usage=dict(input_tokens=80,
                   input_tokens_details=dict(cached_tokens=20), output_tokens=10,
                   output_tokens_details=dict(reasoning_tokens=0), total_tokens=90))
        emit("response.completed", response=res)


def trial(cli, fault="", fail=0, next_percent=89, retries=0):
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1",0),Handler) as server:
        server.fail, server.fault, server.calls = fail, fault, 0
        server.source = OfflineSource(89)
        server.next_percent = next_percent
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        config = s.PROVIDER.replace("requires_openai_auth=true",
                  f'base_url="http://127.0.0.1:{server.server_port}/v1"').replace("retries=0",f"retries={retries}")
        env = dict(PATH="/usr/bin:/bin", HOME=tmp, CODEX_HOME=tmp, TMPDIR=tmp)
        try:
            with s.Ledger.create(Path(tmp).resolve()/"book","subscription",quota=server.source) as book, \
                    s.launch(cli,tmp,env,config,True) as proc:
                timer = threading.Timer(15,proc.kill)
                timer.start()
                try:
                    agent = s.Agent(proc)
                    tid = agent.setup(True)
                    reason = None
                    try:
                        s.run(agent,book,tid)
                    except s.Stop as exc:
                        reason = str(exc)
                finally:
                    timer.cancel()
                    proc.kill()
                    proc.communicate()
                row = dict(fault=fault, step=fail, retries=retries, percent=next_percent,
                           posts=server.calls, reads=server.source.reads, reason="stopped" if reason else None,
                           pending=book.data["pending"], stop=book.data["stop"])
                print(json.dumps(row),flush=True)
                return row
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    cli = Path(sys.argv[1]).resolve(strict=True)
    with cli.open("rb") as f:
        s.require(hashlib.file_digest(f, "sha256").hexdigest() == s.PIN, "unverified CLI")
    trial(cli)
    trial(cli, next_percent=90)
    for fault in ("503", "stream", "disconnect", "429", "401"):
        for fail in (1,2):
            trial(cli, fault, fail)
        if fault in ("503", "stream", "disconnect"):
            trial(cli, fault, 2, retries=1)
