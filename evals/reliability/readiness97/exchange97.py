"""One private offline exchange per role. Only synthetic requests and receipts."""
import json
import os
import selectors
import time
from pathlib import Path
import secrets
import subprocess
import tempfile

import batch97
import budget97
import contract97
import prepare97
import quota97
import repository97
import roles97
import runner97
import suite97


WORKER = Path(__file__).with_name("model_fixture97.py")
READER = Path(__file__).with_name("inspect_inputs97.py")
BOUND = 300000
MAX_REPLY = 1024*1024


def packet(key, pair, arm, role, request, files, *, control=None):
    if control is not None and (role != "reviewer" or control not in (
            "MAJOR","BLOCKER","stale","refused","incomplete")):
        raise ValueError("invalid review control")
    paths = {*suite97.MODULES, "checks.py", "task.md"}
    product = f"deliver_engine/{prepare97.PAIRS[pair][0]}.py"
    test = f"test_{pair}.py"
    expected = dict(binding=request.get("binding"))
    if role in ("intake","spec"):
        paths.add(".github/workflows/pilot97.yml")
        expected.update(role=role,pair=pair,arm=arm,base=repository97.BASE,
                        branch=f"pilot97/{pair}-{arm}",order="tests-first",
                        product=product,tests=test,target=suite97.target(pair))
    else:
        paths.add(test)
        if arm == "full":
            paths.add("spec.md")
        if role == "reviewer":
            paths.add("base/"+product)
            expected.update(reviewer="deliver-correctness-reviewer")
        elif role in ("tests","implementation"):
            expected.update(role=role,path=test if role=="tests" else product)
        else:
            raise ValueError("unexpected role")
    if (role == "spec" and arm != "full" or set(files) != paths or request != expected
            or type(expected["binding"]) is not str or len(expected["binding"]) != 64
            or any(c not in "0123456789abcdef" for c in expected["binding"])):
        raise ValueError("wrong role or input scope")
    for path, body in files.items():
        if role == "tests" and path == test:
            if body is not None:
                raise ValueError("unexpected initial test")
        elif not isinstance(body,bytes) or not 0 < len(body) <= batch97.LIMIT:
            raise ValueError("missing or oversized input")
    contents = {name: None if body is None else body.decode() for name,body in files.items()}
    frames = contract97.request_frames(role,request,contents,secrets.token_hex(16))
    contract97.admit(frames,BOUND,BOUND)
    return budget97.encode(dict(key=key,pair=pair,arm=arm,role=role,rpc=frames,control=control))


def receipt(raw, key, payload):
    if not raw or len(raw) > MAX_REPLY:
        raise ValueError("invalid receipt length")
    doc = json.loads(raw.decode(),object_pairs_hook=roles97.unique)
    if (not isinstance(doc,dict) or set(doc) != {"key","request","result","usage","reply"}
            or doc["key"] != key or doc["request"] != batch97.digest(payload)
            or not isinstance(doc["reply"],str)
            or doc["result"] != batch97.digest(doc["reply"].encode())
            or budget97.encode(doc["usage"]) != b"[80,20,10]"):
        raise ValueError("unverified fixture receipt")
    return doc["reply"].encode(), doc["usage"]


def transact(cmd, root, payload, timeout):
    """Bound both pipes even if a fixture writes before consuming its input."""
    deadline = time.monotonic() + timeout
    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise subprocess.TimeoutExpired(cmd[0],timeout)
        return seconds

    with selectors.DefaultSelector() as events, subprocess.Popen(
            cmd,cwd=root,env={},close_fds=True,stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0) as proc:
        try:
            os.set_blocking(proc.stdin.fileno(),False)
            events.register(proc.stdin,selectors.EVENT_WRITE)
            events.register(proc.stdout,selectors.EVENT_READ)
            pending = memoryview(payload)
            output = bytearray()
            while events.get_map():
                for ready,_ in events.select(remaining()):
                    if ready.fileobj is proc.stdin:
                        sent = proc.stdin.write(pending[:16384])
                        pending = pending[sent or 0:]
                        if not pending:
                            events.unregister(proc.stdin)
                            proc.stdin.close()
                    else:
                        data = proc.stdout.read(16384)
                        if not data:
                            events.unregister(proc.stdout)
                        output.extend(data)
                        if len(output) > MAX_REPLY:
                            raise ValueError("oversized receipt")
            if proc.wait(timeout=remaining()):
                raise ValueError("failed role process")
            return bytes(output)
        finally:
            if proc.poll() is None:
                proc.kill()


def session_input(payload):
    # The independent reader must not receive the fixture controls or ledger key.
    job = json.loads(payload)
    return job["rpc"][1]["params"]["input"][0]["text"].encode()


def inspect_inputs(timer, payload, files):
    raw = session_input(payload)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        cmd = runner97.command(root, ["-c",READER.read_text()])
        observed = transact(cmd,root,raw,min(8,timer.check()))
    expected = {name:batch97.digest(body) for name,body in files.items() if body is not None}
    if json.loads(observed,object_pairs_hook=roles97.unique) != dict(packet=batch97.digest(raw),files=expected):
        raise ValueError("session material mismatch")


def exchange(book, timer, pair, arm, role, request, files, *, control=None, gateway=None):
    timer.check()
    if gateway is not None and type(book.quota) is not quota97.OfflineSource:
        raise budget97.Stop("offline quota required")
    if timer.book is not book or timer.key != f"{pair}-{arm}":
        raise ValueError("foreign attempt timer")
    key = f"pilot97/{pair}-{arm}/{role}"
    payload = packet(key,pair,arm,role,request,files,control=control)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        if gateway is None:
            cmd = runner97.command(root, ["-c", WORKER.read_text()])
        timer.check()
        book.reserve(key,int(pair),arm,role,budget97.MODEL,"standard",BOUND,BOUND)
        try:
            inspect_inputs(timer,payload,files)
            if gateway is None:
                raw = transact(cmd,root,payload,min(8,timer.check()))
                transcript, usage = receipt(raw,key,payload)
                messages = json.loads(transcript,object_pairs_hook=roles97.unique)
                result = contract97.replay(json.loads(payload)["rpc"],messages,usage)
                response = batch97.digest(raw)
            else:
                result,usage,response = gateway.exchange(book,timer,payload)
            book.finish(key,response,*usage)
            if len(result) > contract97.OUTPUT_BYTES:
                raise ValueError("fixture reply exceeds byte allowance")
            timer.check()
            return result
        except BaseException:
            with book.mutex:
                if not book.failed and not book.data["stop"]:
                    book.halt("offline exchange interrupted")
            raise
