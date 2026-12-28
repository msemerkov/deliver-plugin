"""Offline end-to-end rehearsal. Only disposable worktrees and fixture decisions."""
import json
import os
from pathlib import Path
import pty
import select
import threading
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import actions97
import batch97
import brief97
import budget97
import delivery97
import gate97
import github97
import prepare97 as pilot
import quota97
import repository97
import review97
import roles97
import runner97
import staging97
import suite97
import timing97
import terminal97
import exchange97
import materials97
import pair97
import publication97
from test_delivery97 import Forge
from test_github97 import Responses

sys.path.insert(0,str(pilot.ROOT/"lib"))
from deliver_engine import decisions

ENGINE = pilot.ROOT/"engine-rs/target/release/deliver-engine"
FROZEN = pilot.ROOT/"evals/portability/final123/local.json"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def acceptance(root, pair, product):
    # Use only the candidate module over a frozen base. No participant tests.
    files = {path:pilot.git(root/"main","--no-replace-objects","show",repository97.BASE+":"+path)
             for path in suite97.MODULES}
    files[product] = batch97.read(root/"work",product)
    files["accept.py"] = (pilot.SOURCE/"accept.py").read_bytes()
    require(batch97.digest(files["accept.py"]) == json.loads(
        (pilot.SOURCE/"manifest.json").read_bytes())["oracle"],"oracle drift")
    files["oracle.py"] = ('import sys\n'
                          'from pathlib import Path\nsys.path.insert(0,str(Path(__file__).parent))\n'
                          'import accept\n'+{"01":"accept.counters()","02":"accept.labels()"}[pair]).encode()
    require(runner97.run(tuple(sorted(files.items())),"oracle.py") == 0,"oracle failed")


def fixture_input(prompt, timer, reason):
    # Disposable rehearsal only. Never read or forward a real operator decision.
    master,slave = pty.openpty()
    expected = prompt.replace("\n","\r\n").encode()
    def respond():
        try:
            received = bytearray()
            while len(received) < len(expected):
                if not select.select([master],[],[],5)[0]:
                    return
                chunk = os.read(master,4096)
                if not chunk:
                    return
                received.extend(chunk)
            answer = prompt.splitlines()[-1] if received == expected else "reject"
            os.write(master,(answer+"\n").encode())
        finally:
            # Close the master on failure so a pending prompt cannot block forever.
            done.wait(timeout=6)
            os.close(master)

    done = threading.Event()
    thread = threading.Thread(target=respond,daemon=True)
    thread.start()
    try:
        with os.fdopen(slave,"w",closefd=False) as out, os.fdopen(slave,"r",closefd=False) as inp:
            return terminal97.read_input(prompt,timer,reason,out,inp)
    finally:
        done.set()
        os.close(slave)
        thread.join()



class Trial:
    def __init__(self, root, pair, arm, book):
        self.root, self.pair, self.arm, self.book = root,pair,arm,book
        self.work = root/"work"
        self.data = self.work/".agents/deliver"
        self.branch = f"pilot97/{pair}-{arm}"
        self.env = dict(PATH=os.environ["PATH"],HOME=str(root),TMPDIR=str(root),
                        CODEX_THREAD_ID=str(uuid.uuid4()),GIT_ALLOW_PROTOCOL="file",
                        GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",
                        DELIVER_NOTIFY_DRY_RUN="1")
        self.roles = []
        self.flow = None
        self.review_control = None
        self.capture_review = False
        self.gateway = None

    def step(self, role, request, files):
        self.timer.check()
        args = (self.work,self.pair,self.arm,role,self.flow,files)
        materials = materials97.capture(*args)
        raw = exchange97.exchange(self.book,self.timer,self.pair,self.arm,role,request,materials,
                                  control=self.review_control if role=="reviewer" else None,gateway=self.gateway)
        require(materials == materials97.capture(*args),"changed session inputs")
        self.roles.append(role)
        return raw

    def brief(self, role):
        def respond(request, files):
            raw = self.step(role,request,files)
            if role == "intake":
                content = roles97.decode(raw,request).decode()
                require(content == files["task.md"].decode(),"changed task")
                prompt = f'{request["branch"]} · {request["base"]}\n{content}\naccept {request["binding"]}\n'
                require(fixture_input(prompt,self.timer,role) == f'accept {request["binding"]}\n',
                        "intake rejected")
            return raw

        brief97.collect(self.work,self.pair,self.arm,role,self.timer.guarded(respond))

    def author(self, role):
        def respond(request, files):
            return self.step(role,request,files)

        def decide(plan):
            answer = batch97.replay(plan,waiting=lambda: self.timer.operator(role))
            self.timer.check()
            return answer

        roles97.transfer(self.work,self.pair,self.arm,role,self.timer.guarded(respond),decide)

    def review_reply(self, request, files):
        return self.step("reviewer",request,files)

    def call(self, *args, terminal=False):
        self.timer.check()
        cmd = [ENGINE,*args]
        if terminal:
            state = gate97.read(self.work)
            require(state["step"] in ("gate_a","gate_b"),"unexpected gate")
            proc = terminal97.gate(cmd,self.work,self.env,state,self.timer,
                                   decisions.token(state),fixture_input)
        else:
            proc = subprocess.run(cmd,cwd=self.work,env=self.env,capture_output=True,timeout=min(45,self.timer.check()))
        self.timer.check()
        if proc.returncode:
            raise RuntimeError((args[:2],proc.stderr and proc.stderr[:350]))
        return json.loads(proc.stdout)

    def advance(self, step):
        state = gate97.read(self.work)
        require(state["step"] == step,("unexpected step",step,state["step"],state.get("reason")))
        terminal = step in ("gate_a","gate_b")
        return self.call("event","approve" if terminal else step,"--id","fixture-"+step,
                         "--flow",state["flow_id"],"--rev",str(state["revision"]),terminal=terminal)

    def run(self):
        main = self.root/"main"
        manifest = pilot.manifest(main)
        require(manifest == json.loads((pilot.SOURCE/"manifest.json").read_bytes()),"changed inputs")
        task, = [r for r in manifest["pairs"] if r["id"]==self.pair]
        product, test = task["product"],task["tests"]
        pilot.git(main,"worktree","add","-q","-b",self.branch,self.work,"main")
        self.data.mkdir(parents=True)
        self.timer = timing97.Recorded(self.book,self.pair,self.arm)
        self.brief("intake")
        cfg = dict(product=[product],tests=[test],notifications=False,terminal_only=True,
                   message="pilot97 offline",required_checks=["pilot97-check"],
                   test=[sys.executable,"-IB",str(HERE/"suite97.py"),self.pair],
                   expected_failure="pilot97 regression",
                   regression=dict(format="junit",id=suite97.target(self.pair),path=test,targeted=True))
        full = self.arm=="full"
        if full:
            cfg.update(specs=[".agents/deliver/spec.md"],spec_mode="lightweight")
        config = self.data/"config.json"
        config.write_text(json.dumps(cfg))
        self.call("init","--host","codex","--base","main","--forge","github",
                  "--route","spec" if full else "light","--class","minor" if full else "patch",
                  "--order","tests-first","--config",config)
        self.flow = gate97.read(self.work)["flow_id"]
        if full:
            self.brief("spec")
            for stage in ("spec","spec_review","gate_a"):
                self.advance(stage)
        self.author("tests")
        require((self.work/product).read_bytes()==(main/product).read_bytes(),"early product edit")
        self.advance("red")
        if full:
            matrix = self.call("matrix","--template")
            for item in matrix["requirements"]:
                item["tests"] = [suite97.target(self.pair)]
            (self.data/"matrix.json").write_text(json.dumps(matrix))
        self.author("implementation")
        self.advance("implement")
        state = self.advance("green")
        require(state["step"]=="review",("green failed",state.get("reason")))
        acceptance(self.root,self.pair,product)
        report = review97.collect(self.work,self.pair,self.arm,state,self.timer.guarded(self.review_reply))
        if self.capture_review:
            import blind_review97
            self.review_evidence = blind_review97.capture(self.work, self.pair, self.arm, state, report)
        reviewed = self.advance("review")
        require(report["verdict"]=="NO_OBJECTIONS" and reviewed["step"]=="gate_b",
                ("review blocked", reviewed["step"]))
        require(not self.call("evidence")["blockers"],"gate blocked")
        self.advance("gate_b")
        self.timing = self.timer.finish()
        ready = gate97.read(self.work)
        require(ready["step"]=="publish" and ready["gates"]["gate_b"]=="approved","gate incomplete")
        require(pilot.git(main,"rev-parse","HEAD").decode().strip()==repository97.BASE,"base moved")
        return dict(pair=self.pair,arm=self.arm,roles=self.roles,
                    events=[r["step"] for r in ready["journal"] if r["type"]!="init"],
                    files={name:batch97.digest((self.work/name).read_bytes()) for name in (product,test)},
                    acceptance=True)



class PairForge(Forge):
    def __init__(self, path, book, pair):
        super().__init__(path)
        self.book, self.pair = book, pair

    def record(self, action):
        pair97.verify(self.book,self.pair)
        super().record(action)


    def push(self, root, branch, head):
        publication97.claim(self.book,self.pair,self.repo,"push",branch,head)
        super().push(root,branch,head)

    def draft(self, branch, head, marker):
        publication97.claim(self.book,self.pair,self.repo,"draft",branch,head)
        super().draft(branch,head,marker)


def fixture_publication(prompt):
    return fixture_input(prompt,timing97.Attempt(),"publication")


def publish_local(trial, ask=None):
    require(trial.arm == "light","full cannot publish")
    root, work = trial.root,trial.work
    require(work==pair97.checkout(trial.book,trial.pair,"light"),"foreign publication root")
    record = pair97.verify(trial.book,trial.pair)
    binding = gate97.capture(work,trial.pair,record["flow"],record["revision"])
    require(binding.state_hash==record["state"],"changed light state")
    private,journal = root/"private",root/"journal"
    forge = PairForge(root,trial.book,trial.pair)
    decided = trial.pair in trial.book.data.get("local_publications",{})
    require(decided or ask is not None,"separate publication decision required")
    args = (work,private,journal,trial.pair,binding.flow,binding.revision)
    if decided or any(os.path.lexists(p) for p in (private,journal,forge.repo)):
        pin = staging97.lookup(*args)
        if decided:
            publication97.verify(trial.book,trial.pair,forge.repo)
    else:
        for folder in (private,journal):
            folder.mkdir(mode=0o700)
        pilot.git(root,"init","--bare","--template=","-qb","main",forge.repo)
        pilot.git(forge.repo,"fetch","-q","--no-tags",work,"refs/heads/main:refs/heads/main")
        pin = staging97.register(work,private,journal,binding)
    with staging97.resume(*args) as candidate:
        if not decided:
            require(publication97.decide(trial.book,trial.pair,forge.repo,candidate,ask),
                    "publication declined")
        ref = delivery97.rehearse(candidate,forge)
        require(ref["head"]==pin.head,"wrong draft head")
        n = int(trial.pair)
        data = Responses(trial.branch,pin.head,run_id=10+n,job_id=20+n)
        api = github97.Actions(ref["number"],data.get,data.pages)
        run,job = data.runs[0]["workflow_runs"][0],data.jobs[0]["jobs"][0]
        run.update(status="in_progress",conclusion=None)
        job.update(status="in_progress",conclusion=None,completed_at=None)
        waiting = actions97.observe(candidate,forge,api,trial.book)
        require(waiting == dict(status="waiting"), "premature CI success")
    # Rebuild the local candidate and reopen the same ledger after the waiting phase.
    trial.book.close()
    with budget97.Ledger(trial.book.root) as book, staging97.resume(*args) as candidate:
        forge.book = book
        publication97.verify(book,trial.pair,forge.repo)
        require(delivery97.rehearse(candidate,forge)==ref, "receipt drift")
        run.update(status="completed",conclusion="success")
        job.update(status="completed",conclusion="success",completed_at="2026-12-27T14:01:01Z")
        outcome = actions97.observe(candidate,forge,api,book)
        require(outcome["status"]=="success" and outcome==actions97.observe(candidate,forge,api,book),
                "CI changed")
        charge = book.data["ci"][str(n)]
        require(charge == dict(job=str(job["id"]),seconds=61,minutes=2),"wrong charge")
    calls = (root/"calls").read_text().splitlines()
    require(calls==["push","draft"],"duplicate publication")
    return dict(head=pin.head,number=ref["number"],calls=calls,run=run["id"],attempt=1,
                check=job["name"],charge=charge,states=["waiting","success","success"])


def run(gateway=None, *, reviews=None):
    fingerprint = batch97.digest(ENGINE.read_bytes())
    require(fingerprint==json.loads(FROZEN.read_bytes())["engine_sha256"],"wrong engine")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        source = quota97.OfflineSource(89)
        budget97.Ledger.create(base/"book","subscription",quota=source).close()
        for pair, (_,order) in pilot.PAIRS.items():
            rows = {}
            for arm in order:
                root = base/(pair+"-"+arm)
                root.mkdir(mode=0o700)
                with budget97.Ledger(base/"book",quota=source) as book:
                    trial = Trial(root,pair,arm,book)
                    trial.gateway = gateway
                    trial.capture_review = reviews is not None
                    result = trial.run()
                    if reviews is not None:
                        reviews.append(trial.review_evidence)
                    waits = {"intake","tests","implementation","gate_b"}
                    if arm == "full":
                        waits.add("gate_a")
                    require(set(trial.timing["operator_ns"])==waits
                            and 0 < trial.timing["active_ns"] < timing97.LIMIT_NS,
                            "timing missing or exhausted")
                    require(not (root/"calls").exists() and not pilot.git(trial.work,"remote"),
                            "premature publication")
                    pair97.seal(book,pair,arm,trial.flow)
                    result.update(ci=None,engine=fingerprint,base=repository97.BASE,fixture=True,
                                  quota_checks=source.reads,budget=book.report())
                    rows[arm] = result
            # Reopen the private ledger, without relying on either in-memory decision.
            with budget97.Ledger(base/"book") as book:
                light = Trial(base/(pair+"-light"),pair,"light",book)
                rows["light"]["ci"] = publish_local(light,fixture_publication)
                rows["light"]["ci"]["after_gate_b"] = list(order)
            with budget97.Ledger(base/"book") as book:
                book.check()
                rows[order[-1]]["budget"] = book.report()
            for arm in order:
                print(json.dumps(rows[arm]),flush=True)
        if reviews is not None:
            import score97
            with budget97.Ledger(base/"book") as book:
                return score97.read_times(book, reviews)


if __name__=="__main__":
    run()
