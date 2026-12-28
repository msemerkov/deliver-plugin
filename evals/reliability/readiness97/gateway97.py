"""Loopback-only Codex CLI role rehearsal with empty profiles and simulated usage."""
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
import budget97
import budget_host97
import contract97
import isolation97
import live97
import quota97
import model_fixture97
import roles97
import steps97
from live97 import require


@contextmanager
def client(cli, private, port, timer, retries=0):
    with tempfile.TemporaryDirectory() as tmp:
        worker = Path(tmp).resolve()
        budget_host97.workspace(worker)
        local = worker/"codex"
        shutil.copy2(cli,local)
        with local.open("rb") as stream:
            require(hashlib.file_digest(stream,"sha256").hexdigest()==quota97.PIN,"unexpected CLI")
        prefix,env = isolation97.command(worker,private,port)
        config = steps97.PROVIDER.replace("requires_openai_auth=true",
                 f'base_url="http://127.0.0.1:{port}/v1"').replace("retries=0",f"retries={retries}")
        cmd = prefix+[local,"app-server","-c","features.hooks=false","-c",config,
                      "-c",'model_provider="pilot97"',"-c",'model_reasoning_effort="medium"']
        timeout = min(20,timer.check())
        with subprocess.Popen(cmd,cwd=worker/"work",env=env,stdin=-1,stdout=-1,
                              stderr=subprocess.DEVNULL,text=True) as proc:
            deadline = threading.Timer(timeout,proc.kill)
            deadline.start()
            try:
                channel = live97.Channel(proc)
                info = channel.rpc("initialize",clientInfo=dict(name="pilot97",version="1"),
                                   capabilities=dict(experimentalApi=True))
                channel.rpc("initialized")
                require("0.180.0" in info["userAgent"],"wrong CLI version")
                yield channel
            finally:
                deadline.cancel()
                proc.kill()
                proc.communicate()


def turn(channel, frames, attempt):
    result = channel.rpc("thread/start",**frames[0]["params"])
    require(result["model"]==budget97.MODEL and result["modelProvider"]=="pilot97"
            and result["isolatedDynamicTools"] is True and result["reasoningEffort"]=="medium"
            and result["serviceTier"] in (None,"default","standard"),"wrong thread")
    attempt.thread = result["thread"]["id"]
    return channel.complete(attempt.thread,frames[1]["params"]["input"][0]["text"])


@contextmanager
def serve(handler):
    with HTTPServer(("127.0.0.1",0),handler) as server:
        thread = threading.Thread(target=server.serve_forever,args=(.02,),daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def validate(body, frames, thread, upper):
    size = len(body)+contract97.FRAMING_BYTES
    require(size <= upper[0] and contract97.OUTPUT_BYTES <= upper[1] and
            size+contract97.OUTPUT_BYTES <= contract97.CONTEXT_BYTES,"HTTP context exceeded")
    doc = json.loads(body.decode(),object_pairs_hook=roles97.unique)
    require(set(doc)==set("client_metadata include input model parallel_tool_calls prompt_cache_key "
                          "reasoning store stream text tool_choice".split()),"unexpected request fields")
    require(doc["model"]==budget97.MODEL and doc["parallel_tool_calls"] is False
            and doc["store"] is False and doc["stream"] is True and doc["tool_choice"]=="auto"
            and doc["reasoning"]==dict(effort="medium",context="all_turns")
            and doc["text"]==dict(verbosity="low") and doc["include"]==["reasoning.encrypted_content"],
            "unexpected model options")
    meta = doc["client_metadata"]
    require(thread and meta["thread_id"]==doc["prompt_cache_key"]==thread
            and isinstance(meta.get("turn_id"),str) and meta["turn_id"],"foreign thread")
    start = frames[0]["params"]
    texts = [start["baseInstructions"]]*2+[start["developerInstructions"],
                                            frames[1]["params"]["input"][0]["text"]]
    require(len(doc["input"])==4,"wrong message count")
    for n,(item,text) in enumerate(zip(doc["input"],texts)):
        require(set(item)=={"type","id","role","content","internal_chat_message_metadata_passthrough"}
                and item["type"]=="message" and item["role"]==("user" if n==3 else "developer")
                and item["content"]==[dict(type="input_text",text=text)],"changed role input")
        if n:
            require(item["internal_chat_message_metadata_passthrough"]["turn_id"]==meta["turn_id"],
                    "foreign message")
    return meta["turn_id"]


class Attempt:
    def __init__(self, book, timer, job, fault):
        require(type(book.quota) is quota97.OfflineSource,"offline quota required")
        self.book, self.timer, self.job, self.fault = book,timer,job,fault
        self.thread = self.turn = self.answer = self.error = None
        self.posts = self.admitted = self.size = 0

    def admit(self, body):
        self.posts += 1
        self.timer.check()
        limits,at,off,account = self.book.quota()
        budget97.subscription(limits,at,off,time.time())
        self.book.check()
        key = self.job["key"]
        require(self.posts==1 and not self.error and account==self.book.data["account"]
                and self.book.data["pending"]==key,"duplicate or unreserved request")
        row = self.book.data["calls"][key]
        require((row["pair"],row["arm"],row["role"]) ==
                (int(self.job["pair"]),self.job["arm"],self.job["role"]),"foreign reservation")
        self.turn = validate(body,self.job["rpc"],self.thread,row["upper"])
        self.size = len(body)
        self.admitted += 1


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        attempt = self.server.attempt
        try:
            self.connection.settimeout(4)
            require(self.path=="/v1/responses" and not self.headers.get("Authorization")
                    and not self.headers.get("Transfer-Encoding") and not self.headers.get("Content-Encoding")
                    and len(self.headers.get_all("Content-Length",[]))==1,"unexpected HTTP envelope")
            length = int(self.headers["Content-Length"])
            require(0 < length <= contract97.CONTEXT_BYTES,"bad length")
            body = self.rfile.read(length)
            require(len(body)==length,"partial request")
            attempt.admit(body)
            if attempt.fault=="503":
                self.send_error(503)
                return
            if attempt.fault=="disconnect":
                self.close_connection = True
                return
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.end_headers()
            def emit(kind,**fields):
                data = json.dumps(dict(type=kind,**fields))
                self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())
            res = dict(id="resp_97",model=budget97.MODEL,object="response",created_at=1700000000,
                       status="in_progress",output=[])
            emit("response.created",response=res)
            if attempt.fault=="stream":
                return
            job = attempt.job
            data = json.loads(job["rpc"][1]["params"]["input"][0]["text"])
            answer = model_fixture97.respond(dict(job,**data))
            attempt.answer = budget97.encode(answer).decode()
            item = dict(type="message",role="assistant",id="msg_1",status="completed",
                        content=[dict(type="output_text",text=attempt.answer,annotations=[])])
            emit("response.output_item.done",item=item,output_index=0)
            res.update(status="completed",output=[item],usage=dict(input_tokens=80,
                       input_tokens_details=dict(cached_tokens=20),output_tokens=10,
                       output_tokens_details=dict(reasoning_tokens=0),total_tokens=90))
            emit("response.completed",response=res)
        except Exception as exc:
            attempt.error = str(exc)
            self.send_error(400)


class Loopback:
    def __init__(self, cli, fault=None, retries=0):
        require(type(retries) is int and retries in (0,1)
                and fault in (None,"503","stream","disconnect","quota"),"unexpected gateway mode")
        self.cli,self.fault,self.retries = cli,fault,retries
        self.rows = []

    def exchange(self, book, timer, payload):
        job = json.loads(payload)
        attempt = Attempt(book,timer,job,self.fault)
        if self.fault == "quota":
            book.quota.percent = 90
        with serve(Handler) as server:
            server.attempt = attempt
            try:
                with client(self.cli,book.root.parent,server.server_port,timer,self.retries) as channel:
                    tid,counts,answers = turn(channel,job["rpc"],attempt)
            except Exception as exc:
                if attempt.error:
                    raise budget97.Stop(attempt.error) from exc
                raise
            finally:
                self.rows.append((job["key"],attempt.posts,attempt.admitted,attempt.size))
        require(attempt.posts==attempt.admitted==1 and not attempt.error and tid==attempt.turn
                and counts==(80,20,10) and answers==[attempt.answer],"CLI receipt mismatch")
        return attempt.answer.encode(), counts, tid


def rehearse(cli):
    import contextlib
    import io
    import block97
    import prepare97

    gateway = Loopback(cli)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        block97.run(gateway)
    observed = list(map(json.loads,output.getvalue().splitlines()))
    protocol = (prepare97.SOURCE/"rehearsal.jsonl").read_bytes()
    expected = list(map(json.loads,protocol.splitlines()))
    # Second synthetic observation at the HTTP boundary, in addition to reservation.
    for row in expected:
        row["quota_checks"] *= 2
    require(observed==expected,"CLI trial changed results")
    sizes = [size for _,posts,accepted,size in gateway.rows if posts==accepted==1]
    require(len(sizes)==len(gateway.rows)==18,"unexpected CLI posts")
    return dict(offline=True,version="0.180.0",cli_sha256=quota97.PIN,
                engine_sha256=observed[0]["engine"],protocol_sha256=hashlib.sha256(protocol).hexdigest(),
                attempts=len(observed),posts=len(sizes),minimum=min(sizes),
                maximum=max(sizes),checks=observed[-1]["quota_checks"],tokens=observed[-1]["budget"]["tokens"])


def fault_trial(cli, fault, retries):
    import exchange97
    import suite97
    import timing97

    require(fault in ("503","disconnect","stream","quota") and retries in (0,1),"unexpected fault")
    source = quota97.OfflineSource(89)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).resolve()/"book"
        with budget97.Ledger.create(path,"subscription",quota=source) as book:
            timer = timing97.Recorded(book,"01","light")
            files = {name:b"synthetic" for name in [*suite97.MODULES,"checks.py","task.md"]}
            files["test_01.py"] = None
            gateway = Loopback(cli,fault,retries)
            try:
                exchange97.exchange(book,timer,"01","light","tests",
                                    dict(role="tests",path="test_01.py",binding="a"*64),files,gateway=gateway)
            except budget97.Stop:
                pass
            else:
                raise AssertionError("fault accepted")
            (_,posts,admitted,_), = gateway.rows
            require(posts>=1 and source.reads==posts+1 and admitted==int(fault!="quota"),
                    "missing or repeated admission")
        with budget97.Ledger(path) as restored:
            require(restored.report()["tokens"]==600000 and restored.data["stop"] and
                    restored.data["pending"]=="pilot97/01-light/tests","lost pending reservation")
            return dict(fault=fault,retries=retries,posts=posts,admitted=admitted,checks=source.reads,
                        stopped=bool(restored.data["stop"]),pending=restored.data["pending"],
                        reserved=restored.report()["tokens"])


if __name__=="__main__":
    cli = Path(sys.argv[1]).resolve(strict=True)
    print(json.dumps(rehearse(cli)),flush=True)
    for fault in ("quota","503","disconnect","stream"):
        for retries in ((0,) if fault=="quota" else (0,1)):
            print(json.dumps(fault_trial(cli,fault,retries)),flush=True)
