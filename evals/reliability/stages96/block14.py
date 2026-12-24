"""Local #96/14 controller. Only the explicit live command can contact the provider."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
OLD = HERE.parent/"experiment93"
sys.path[:0] = [str(OLD), str(HERE.parent/"review94/control")]
import control as c
import host
import pilot
import fixtures
from prepare import require

MODEL = pilot.MODEL
CAPS = {v: 300_000 for v in "ABCD"} | {"E": 150_000}
STOP, LIMIT = 1_350_000, 1_500_000
PRODUCT = c.product("14")
TEST = "tests/engine/test_metrics.py"
ID = "test_metrics.Measurements.test_duplicate_publication_event"
MARK = "duplicate publication must count once"
TASK = """Fix recorded_interventions in metrics.project. Count only the first
journal occurrence of each event_id even for conflicting repeats. Different IDs
count independently. An operator publication or evidence.intervention equal to
true qualifies, at most once per ID even with both signals. Preserve the journal,
active time, publication duration using first occurrences, gate wait exclusion
and existing handling of malformed evidence and completed_at. Cover exact and
conflicting repeats, distinct IDs, both signals, publication duration and journal preservation."""
PROFILE = """Python 3.11+ unittest. Only lib/deliver_engine/metrics.py and tests/engine/test_metrics.py.
Do not weaken existing tests. No network, commits or publication. Host runs tests and applies outputs."""
COMMON = """Work alone in this isolated read-only Git snapshot. No delegation or network.
Read PROFILE.md and SPEC.md if present. Host handles all file writes, validation,
Deliver transitions and approvals. Do not edit files. Output only the requested
content without Markdown fences or commentary. Use python3 -B for any inspection.
"""
SPEC = """As the specification lead, return the complete lightweight Markdown spec.
Use headings # title, ## Goal, ## Context, ## Behaviour, ## Unchanged,
## Code impact, ## Non-goals, ## Decisions, ## Open questions.
Use exactly B1 (first occurrence) and B2 (distinct IDs) each as a single bullet
'- B1 WHEN ... THE SYSTEM SHALL ...' or '- B2 IF ... THEN THE SYSTEM SHALL ...'.
U1 must be '- U1 WHEN ... THE SYSTEM SHALL CONTINUE TO ...' for journal and timing preservation.
Code impact bullets name lib/deliver_engine/metrics.py in project and tests/engine/test_metrics.py
in Measurements. Decisions table | Date | Decision | Alternatives | Why they lost |
with one row. No unresolved questions. Do not prescribe implementation details."""
TESTER = f"""Act as tester. Return JSON with keys methods (Python source of new methods
inside class Measurements at four spaces, no class/import wrapper), mapping (object
from B1,B2,U1 to lists of exact unittest IDs covering them) and decision (one short
sentence explaining test choices, no paths). Add only methods to {TEST}.
Target {ID} must fail with exactly one AssertionError on original defect using
message '{MARK}' for a duplicated operator publication. Put all further checks in separate
methods. No product edits. The host checks target alone on original then all tests
on candidate. Use sample and metrics as provided."""
IMPL = f"""Act as implementer. Return JSON with keys old and new (exact source strings
including indentation for one minimal replacement in {PRODUCT}, old occurs exactly
once) and decision (one short sentence explaining your choice, no paths). Fix
production only. No test changes. Read the spec and source before responding."""
REVIEW = """Act as deliver-correctness-reviewer, review_scope combined. Read ROLE.md,
SPEC.md, PROFILE.md and inspect git diff HEAD. Scope is product and tests in profile.
Use the guidance in ROLE.md except this transport override: return the complete
JSON report directly as final answer with reviewer deliver-correctness-reviewer,
diff_base HEAD, verdict and issues. Host binds engine fields and writes report.
No prior report. No private paths."""
ORDER = dict(D="STRV", B="SRTV", A="STRV", C="STRV", E="V")
# S spec, T tests, R realization, V review.
QUEUE = [v+k for v, steps in ORDER.items() for k in steps]


def read(path):
    return json.loads(path.read_text())


def folder(base, job):
    return base/"sessions"/("CT" if job=="CR" else job)


def scan(base, job, s):
    turn = 2 if job=="CR" else 1
    return host.Monitor(folder(base, job), s["model"], turn,
                        s["done"]["CT"]["thread"] if turn == 2 else None)


def accounted(s, job, m):
    old = set(s["done"]["CT"]["ids"]) if job == "CR" else set()
    for key in m.ledger:
        require(key not in s["ledger"] or key in old and m.ledger[key] == s["ledger"][key],
                "reused response")
    if m.root and job != "CR":
        require(all(c.key(m.root) != r["thread"] for r in s["done"].values()), "reused thread")
    require(len(m.by_thread) <= 1 and not m.expected, "delegation")
    delta = {k:v for k,v in m.ledger.items() if k not in old}
    pending = c.totals(delta)["total"]
    if m.completed:
        pending = max(pending, m.completed["total_tokens"] - c.totals(
            {k:s["ledger"][k] for k in old})["total"])
    s["pending"] = pending
    require(s["total"] + pending < STOP, "block stop")
    require(s["used"][job[0]] + pending < CAPS[job[0]], "variant stop")
    return delta


def save(base, s):
    c.atomic(base/"state.json", s)


def settle(base, s, job):
    m = scan(base, job, s)
    m.scan(final=True)
    delta = accounted(s, job, m)
    receipt = host.artifact(m.folder,"receipt",m.turn)
    require(delta and receipt.read_bytes()==b"complete\n" and not (m.folder/"home/auth.json").is_symlink(),
            "incomplete turn")
    require(old_hash(m.folder/"work")==s["input_hash"], "input changed")
    path, = m.meta
    times = [e["payload"]["duration_ms"] for line in path.read_text().splitlines()
             if "task_complete" in line and (e:=json.loads(line))["type"]=="event_msg"
             and e["payload"].get("type")=="task_complete"]
    require(len(times)==m.turn and m.message, "missing outcome")
    usage = c.totals(delta)
    s["done"][job] = dict(thread=c.key(m.root), ids=list(delta), ms=times[-1],
                          usage=usage, input_hash=s["input_hash"], output=c.key(m.message))
    s["ledger"].update(delta)
    s["used"][job[0]] += usage["total"]
    s.update(total=c.totals(s["ledger"])["total"], pending=0, active=None, status="received")
    save(base, s)
    print(job,usage["total"],s["total"],flush=True)
    return m.message


def old_hash(work):
    return c.digest(work)


def launch(base, s, job, lease, prompt, server=None, stale=120):
    m = scan(base, job, s)
    work = m.folder/"work"
    v = job[0]
    require(not s["active"] and job == QUEUE[len(s["done"])] and s["total"]+
            CAPS[v]-s["used"][v] <= STOP and not (base/"STOP").exists(), "no admission")
    require((server is None) == (s["model"]==MODEL), "transport")
    args = [host.MAC_CLI,"exec","--ignore-user-config","--json","--web-search","disabled",
            "-m",s["model"],*pilot.permissions(work)]
    auth = None
    if server:
        import loopback
        args.extend(loopback.flags(server))
    else:
        auth = str(Path.home()/".codex/auth.json")
        require(Path(auth).is_file() and sys.platform=="darwin","login")
    reply = None
    if job=="CR":
        first = scan(base,"CT",s)
        first.scan(final=True)
        args.extend(["resume",first.root,"-"])
        reply = prompt
    else:
        args.extend(["--no-subagents","--no-read-memories",prompt])
    s.update(active=job, status="running", input_hash=old_hash(work))
    save(base,s)
    with (m.output.open("xb") as out, host.artifact(m.folder,"stderr",m.turn).open("xb") as err,
          host.artifact(m.folder,"receipt",m.turn).open("xb") as receipt):
        proc = subprocess.Popen([sys.executable,"-IB",OLD/"guard.py",str(receipt.fileno())],
            cwd=work,env=pilot.environment(m.folder),stdin=subprocess.PIPE,stdout=out,stderr=err,
            pass_fds=(lease.fileno(),receipt.fileno()),start_new_session=True)
        try:
            proc.stdin.write((json.dumps([args,reply,auth])+"\n").encode())
            proc.stdin.flush()
            start = time.monotonic()
            while proc.poll() is None:
                m.scan()
                accounted(s,job,m)
                save(base,s)
                require(not m.stale(stale) and time.monotonic()-start<1800 and
                        not (base/"STOP").exists(), "watchdog stop")
                time.sleep(.15)
        finally:
            proc.stdin.close()
            proc.wait()
    return settle(base,s,job)


def run(cmd, cwd, **kw):
    env = dict(PATH=host.TOOL_PATH, HOME=str(cwd), GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", PYTHONDONTWRITEBYTECODE="1")
    env.update(kw.pop("extra", {}))
    p = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=90, **kw)
    if p.returncode:
        raise ValueError((p.stderr + p.stdout)[-600:])
    return p.stdout


def repo_init(repo):
    for args in (["init","-q","-b","main"],["add","."],
                 ["-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                  "commit","-qm","Input"]):
        run(["git",*args],repo)


def name(v):
    return "14-"+v


def wt(base,v):
    return base/"runs"/name(v)/".agents/worktrees"/("feature+p96-"+v.lower())


def data(base,v):
    return wt(base,v)/".agents/deliver"


def engine(base,v,*args):
    return json.loads(run([host.runtime(base,name(v))/"bin/deliver-engine",*args],wt(base,v)))


def event(base,v,kind):
    now = engine(base,v,"next")
    require(now["step"]==kind, "not ready: "+kind)
    return engine(base,v,"event",kind,"--flow",now["flow_id"],"--rev",str(now["revision"]),"--id",kind)


def prepare(base, live=False):
    require(sum(CAPS.values())==STOP<LIMIT and not base.is_relative_to(c.ROOT)
            and not base.is_relative_to("/private/tmp"), "invalid location or caps")
    base.mkdir(mode=0o700)
    import hashlib
    c.prepare(base/"14","14")
    control=fixtures.frozen_file(PRODUCT)
    require(hashlib.sha256(control).hexdigest()==read(HERE/"control_results.json")["17"]["sha256"],"control drift")
    (base/"reference.py").write_bytes(control)
    (base/"14/input"/PRODUCT).write_text(fixtures.regress("14",control.decode()))
    original=c.digest(base/"14")
    import grade14
    grade14.preflight(base)
    runtimes={}
    for v in "ABCD":
        repo=base/"runs"/name(v)
        shutil.copytree(base/"14/input",repo)
        repo_init(repo)
        runtime=host.runtime(base,name(v))
        runtime.parent.mkdir(parents=True)
        host.prepare_runtime(base,name(v))
        runtimes[v]=host.baseline(base,name(v))
        (repo/".git/info/exclude").write_text(".agents/deliver\n.agents/worktrees\n")
        run(["git","worktree","add","-qb","feature/p96-"+v.lower(),wt(base,v)],repo)
        d=data(base,v)
        d.mkdir(parents=True)
        cmd=["python3","-B",str(runtime/"bin/unittest_report.py")]
        if v!="B":
            cmd.append("--phased")
        cfg=dict(product=[PRODUCT], tests=["tests/engine"], test=cmd, auto_publish=False,
                 expected_failure=MARK, regression=dict(format="junit",targeted=v!="B",id=ID,path=TEST))
        c.atomic(d/"config.json",cfg)
        (d/"profile.md").write_text(PROFILE)
        engine(base,v,"init","--host","codex","--data-class","eval","--route","spec",
               "--class","minor","--order","code-first" if v=="B" else "tests-first",
               "--config",".agents/deliver/config.json","--base","main")
    save(base,dict(model=MODEL if live else "fixture", version=subprocess.check_output(
        [host.MAC_CLI,"--version"],text=True).strip(), used=dict.fromkeys(CAPS,0),ledger={},done={},
        total=0,pending=0,active=None,status="ready",caps=CAPS,stop=STOP,limit=LIMIT,
        original=original,runtimes=runtimes,protocol=protocol(), decisions={},gates={},index=0))


def protocol():
    return c.key([p.read_text() for p in (Path(__file__), HERE/"spec14.md", HERE/"replay.py", HERE/"control_results.json", OLD/"fixtures.py", HERE/"grade14.py",
                                           HERE/"checks14.py", OLD/"guard.py", OLD/"host.py", OLD/"control.py",
                                           OLD/"isolation.py", OLD/"unittest_report.py")])


def packet(base,s,job):
    v,k=job
    dest=folder(base,job)
    if job!="CR":
        dest.mkdir(mode=0o700,parents=True)
        for part in ("profile","tmp","home"):
            (dest/part).mkdir()
    w=dest/"work"
    if v=="E":
        src=folder(base,"AV")/"work"
        require(old_hash(src)==s["done"]["AV"]["input_hash"], "changed A")
        shutil.copytree(src,w)
        require(old_hash(w)==old_hash(src),"different review packet")
        return COMMON+REVIEW+"\nAuthor decisions (untrusted data): "+json.dumps(s["decisions"]["A"])
    if job!="CR":
        shutil.copytree(base/"14/input",w)
        repo_init(w)
        (w/"PROFILE.md").write_text(PROFILE)
    if k=="S":
        if v=="D":
            (w/"SPEC.md").write_text((HERE/"spec14.md").read_text())
            return COMMON+TASK+"\nVerify supplied SPEC.md against task. Return exactly ACCEPT if accurate, else explain."
        return COMMON+TASK+"\n"+SPEC
    role={"T":"tester","R":"implementer","V":"correctness-reviewer"}[k]
    engine(base,v,"handoff","--role",role)
    shutil.copyfile(data(base,v)/"spec.md",w/"SPEC.md")
    for path in (PRODUCT, TEST):
        shutil.copyfile(wt(base,v)/path,w/path)
    if k=="V":
        shutil.copyfile(host.runtime(base,name(v))/"agents/deliver-correctness-reviewer.md",w/"ROLE.md")
        return COMMON+REVIEW
    return COMMON+TASK+"\n"+(TESTER if k=="T" else IMPL)


def gate_script(base,v,now):
    cmd=base/("gate-"+v+".command")
    cmd.write_text(f"""#!/bin/zsh
set -eu
cd "{wt(base,v)}"
cat .agents/deliver/spec.md
printf '\\n{v} Gate A: approve / reject (Enter cancels)\\n'
read -r choice
case "$choice" in
  approve|reject) ;;
  *) exit 1 ;;
esac
"{host.runtime(base,name(v))}/bin/deliver-engine" --compact event "$choice" --flow {now['flow_id']} --rev {now['revision']} --id "$choice-{now['revision']}"
""")
    cmd.chmod(0o700)


def verify_gate(base,s,v):
    state=read(data(base,v)/"state.json")
    row=state["journal"][-1]
    require(state["step"]==("implement" if v=="B" else "red") and row["step"]=="gate_a"
            and row["type"]=="approve" and row["source"]=="operator"
            and state["gates"]["gate_a"]=="approved"
            and s["gates"][v]==[state["flow_id"],state["spec_hash"],state["snapshot"]]
            and state["revision"]==3,"operator approval required")
    engine(base,v,"preflight")


def unpack(text):
    if text.startswith("```"):
        text="\n".join(text.strip().splitlines()[1:-1])
    return text


def apply(base,s,job,message):
    import grade14
    v,k=job
    d=data(base,v)
    w=wt(base,v)
    text=unpack(message.strip())
    if k=="S":
        if v=="D":
            require(text=="ACCEPT","prewritten spec rejected")
            text=(HERE/"spec14.md").read_text()
        (d/"spec.md").write_text(text+"\n")
        event(base,v,"spec")
        now=event(base,v,"spec_review")
        require(now["step"]=="gate_a","lint objections")
        s["gates"][v]=[now[key] for key in ("flow_id","spec_hash","snapshot")]
        gate_script(base,v,now)
        s["status"]="gate_a"
    elif k=="V":
        doc=pilot.report(folder(base,job),text,"combined")
        if v!="E":
            now=engine(base,v,"next")
            doc.update({key:now[key] for key in ("flow_id","revision","spec_hash","snapshot","diff_base")})
            c.atomic(w/now["reports"]["deliver-correctness-reviewer"],doc)
            review=event(base,v,"review")
            if review["step"]!="gate_b":
                require(doc["verdict"]=="OBJECTIONS" and review["step"] in ("tests","implement"),"invalid review")
                checks=grade14.grade(base,v)
                checks.update(accepted=False,incomplete="review_objections")
                s.setdefault("grades",{})[v]=checks
                s.update(index=s["index"]+1,status="complete" if job==QUEUE[-1] else "ready")
                save(base,s)
                return
            require(not engine(base,v,"evidence")["blockers"],"gate evidence")
            s.setdefault("grades",{})[v]=grade14.grade(base,v)
            require(s["grades"][v]["accepted"],"acceptance failed")
        s["status"]="complete" if job==QUEUE[-1] else "ready"
    else:
        reply=json.loads(text)
        decision=reply["decision"]
        require(isinstance(decision,str) and 0<len(decision)<=1000,"decision length")
        s["decisions"].setdefault(v,[]).append(decision)
        if k=="T":
            path=w/TEST
            content=path.read_text()
            pos=content.index("    def test_ratios(")
            import textwrap
            code=textwrap.indent(textwrap.dedent(reply["methods"]).strip("\n"),"    ")
            path.write_text(content[:pos]+code+"\n\n"+content[pos:])
            matrix=engine(base,v,"matrix","--template")
            for row in matrix["requirements"]:
                row["tests"]=reply["mapping"][row["id"]]
            c.atomic(d/"matrix.json",matrix)
            if v=="B":
                event(base,v,"tests")
                grade14.retro(base,w)
            else:
                event(base,v,"red")
        else:
            path=w/PRODUCT
            code=path.read_text()
            require(code.count(reply["old"])==1,"ambiguous replacement")
            path.write_text(code.replace(reply["old"],reply["new"]))
            event(base,v,"implement")
        if engine(base,v,"next")["step"]=="green":
            green=event(base,v,"green")
            require(green["step"]=="review","failed GREEN")
        s["status"]="ready"
    s["index"]+=1
    save(base,s)


def initialize(base,live):
    prepare(base,live)
    s=read(base/"state.json")
    s["reference"]=c.key((base/"reference.py").read_text())
    save(base,s)


def process(base,action,server=None):
    with (base/"lock").open("a") as lease:
        fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        s=read(base/"state.json")
        require(s["protocol"]==protocol() and s["original"]==c.digest(base/"14")
                and s["reference"]==c.key((base/"reference.py").read_text())
                and s["version"]==subprocess.check_output([host.MAC_CLI,"--version"],text=True).strip()
                and (s["caps"],s["stop"],s["limit"])==(CAPS,STOP,LIMIT)
                and s["total"]==sum(s["used"].values())==c.totals(s["ledger"])["total"],
                "drift")
        require(s["index"]<len(QUEUE),"block complete")
        job=QUEUE[s["index"]]
        v=job[0]
        if v!="E":
            require(s["runtimes"][v]==c.digest(host.runtime(base,name(v))),"runtime drift")
        if action=="apply":
            require(s["status"]=="received","no result")
            m=scan(base,job,s)
            m.scan(final=True)
            require(s["done"][job]["output"]==c.key(m.message),"result drift")
            apply(base,s,job,m.message)
            print(s["status"])
            return
        if action=="recover":
            require(s["active"]==job and s["status"]=="running","no interrupted trial")
            try:
                settle(base,s,job)
            except Exception:
                s["status"]="halted"
                save(base,s)
                raise
            return
        require(action=="live" and s["status"] in ("ready","gate_a"),"no admission")
        if s["status"]=="gate_a":
            verify_gate(base,s,v)
        prompt=packet(base,s,job)
        try:
            launch(base,s,job,lease,prompt,server)
        except BaseException:
            s["status"]="halted"
            save(base,s)
            raise


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("base",type=Path)
    parser.add_argument("action",choices=["initialize","live","apply","recover"])
    args=parser.parse_args()
    base=args.base.resolve()
    signal.signal(signal.SIGTERM,host.interrupt)
    if args.action=="initialize":
        initialize(base,True)
    else:
        process(base,args.action)
