"""Offline Responses fixture for exercising a real Codex CLI without API credentials."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
import uuid


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses" or self.headers.get("Authorization"):
            self.send_error(400)
            return
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if self.server.before_answer:
            self.server.before_answer()
        text = self.server.answer
        response = dict(id="resp_" + uuid.uuid4().hex, model="fixture", object="response",
                        created_at=1700000000, status="in_progress", output=[])
        item = dict(type="message", role="assistant", id="msg_1", status="in_progress", content=[])

        def emit(kind, **fields):
            row = json.dumps(dict(type=kind, **fields))
            self.wfile.write(f"event: {kind}\ndata: {row}\n\n".encode())
            self.wfile.flush()

        emit("response.created", response=response)
        if self.server.stall:
            self.connection.settimeout(10)
            try:
                if not self.connection.recv(1):
                    self.server.disconnected.set()
            except ConnectionResetError:
                self.server.disconnected.set()
            return
        emit("response.output_item.added", output_index=0, item=item)
        emit("response.output_text.delta", item_id=item["id"], output_index=0, content_index=0, delta=text)
        item.update(status="completed", content=[dict(type="output_text", text=text, annotations=[])])
        emit("response.output_item.done", output_index=0, item=item)
        response.update(output=[item], status="completed", usage=dict(
            input_tokens=80, input_tokens_details=dict(cached_tokens=20),
            output_tokens=10, output_tokens_details=dict(reasoning_tokens=0), total_tokens=90))
        emit("response.completed", response=response)


@contextmanager
def endpoint():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.calls = 0
        server.answer = "OK"
        server.before_answer = None
        server.stall = False
        server.disconnected = Event()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def flags(server):
    url = f"http://127.0.0.1:{server.server_port}/v1"
    return ["-c", 'model_provider="fixture"', "-c",
            'model_providers.fixture={name="fixture",wire_api="responses",base_url="' + url + '"}']
