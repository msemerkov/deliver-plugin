"""Private, reproducible light candidate. Never publishes or authorizes publication."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

import batch97
import gate97
import prepare97
import repository97

HERE = Path(__file__).resolve().parent
PIN = "binding.json"


def storage(source, private):
    if (source.resolve(strict=True) != source or private.resolve(strict=True) != private
            or source.is_relative_to(private) or private.is_relative_to(source)
            or not private.is_dir() or private.stat().st_uid != os.getuid()
            or private.stat().st_mode & 0o077):
        raise ValueError("private independent controller directory required")


def record(binding, head):
    return dict(version=1, base=repository97.BASE, pair=binding.pair, flow=binding.flow,
                revision=binding.revision, state_hash=binding.state_hash, head=head,
                edits={path:batch97.digest(body) for path,body in binding.edits})


def encode(binding, head):
    return json.dumps(record(binding,head),sort_keys=True,separators=(",",":")).encode()


def verify(source, checkout, binding, head):
    branch = f"pilot97/{binding.pair}-light"
    if (prepare97.git(source,"rev-parse","HEAD").decode().strip() != repository97.BASE
            or prepare97.git(source,"symbolic-ref","--short","HEAD").decode().strip() != branch
            or prepare97.git(checkout,"remote")):
        raise ValueError("controller moved or staging remote configured")
    gate97.verify_local(source,binding,head,checkout)


@contextmanager
def build(source, private, binding):
    storage(source,private)
    if gate97.capture(source,binding.pair,binding.flow,binding.revision) != binding:
        raise ValueError("stale binding")
    with tempfile.TemporaryDirectory(dir=private) as tmp:
        root = Path(tmp)/"candidate"
        if prepare97.install(root) != repository97.BASE:
            raise ValueError("wrong frozen base")
        prepare97.git(root,"checkout","-qb",f"pilot97/{binding.pair}-light")
        for path, body in binding.edits:
            dest = root/path
            dest.write_bytes(body)
            dest.chmod(0o644)
        prepare97.git(root,"add","--",*(path for path,_ in binding.edits))
        prepare97.git(root,"commit","-qm",f"Pilot 97 pair {binding.pair} light")
        head = prepare97.git(root,"rev-parse","HEAD").decode().strip()
        verify(source,root,binding,head)
        yield root,head


@dataclass(frozen=True)
class Pin:
    head: str
    digest: str


def freeze(source, private, binding):
    """Create once, after Gate B. Retain the returned Pin independently."""
    with build(source,private,binding) as (_,head):
        data = encode(binding,head)
        install(private,PIN,data)
        return Pin(head,batch97.digest(data))


def install(directory, name, data):
    with tempfile.NamedTemporaryFile(dir=directory) as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
        os.link(file.name,directory/name)
    batch97.sync_dir(directory)


def load(source, private, pin):
    storage(source,private)
    data = batch97.read(private,PIN)
    if not data or (private/PIN).stat().st_mode & 0o077:
        raise ValueError("missing or exposed binding")
    if batch97.digest(data) != pin.digest:
        raise ValueError("pin mismatch")
    head = pin.head
    info = json.loads(data)
    if not isinstance(info,dict) or info.get("head") != head:
        raise ValueError("unexpected pinned head")
    binding = gate97.capture(source,info["pair"],info["flow"],info["revision"])
    if encode(binding,head) != data:
        raise ValueError("binding changed")
    return binding


@dataclass(frozen=True)
class Candidate:
    source: Path
    private: Path
    root: Path
    binding: gate97.Binding
    pin: Pin
    journal: Path | None = None

    def check(self):
        if self.journal is not None:
            current = lookup(self.source,self.private,self.journal,self.binding.pair,
                             self.binding.flow,self.binding.revision)
            if current != self.pin:
                raise ValueError("controller record changed")
        if load(self.source,self.private,self.pin) != self.binding:
            raise ValueError("approval changed")
        verify(self.source,self.root,self.binding,self.pin.head)

    def preflight(self, remote=repository97.check):
        self.check()
        remote()
        self.check()
        return self.pin.head


@contextmanager
def restore(source, private, pin):
    binding = load(source,private,pin)
    with build(source,private,binding) as (root,rebuilt):
        if rebuilt != pin.head:
            raise ValueError("non-reproducible candidate")
        candidate = Candidate(source,private,root,binding,pin)
        candidate.check()
        yield candidate


def journal_name(source, private, journal, pair):
    storage(source,private)
    storage(source,journal)
    storage(private,journal)
    if pair not in prepare97.PAIRS:
        raise ValueError("unknown pair")
    return f"{pair}-light.json"


def register(source, private, journal, binding):
    """Persist independent evidence before making a candidate available."""
    name = journal_name(source,private,journal,binding.pair)
    if os.path.lexists(journal/name):
        raise FileExistsError(name)
    pin = freeze(source,private,binding)
    data = dict(pair=binding.pair,flow=binding.flow,revision=binding.revision,
                head=pin.head,digest=pin.digest)
    install(journal,name,json.dumps(data,sort_keys=True).encode())
    return pin


def lookup(source, private, journal, pair, flow, revision):
    name = journal_name(source,private,journal,pair)
    raw = batch97.read(journal,name)
    if not raw or (journal/name).stat().st_mode & 0o077:
        raise ValueError("missing or exposed controller record")
    data = json.loads(raw)
    if (data["pair"],data["flow"],data["revision"]) != (pair,flow,revision):
        raise ValueError("wrong controller record")
    return Pin(data["head"],data["digest"])


@contextmanager
def resume(source, private, journal, pair, flow, revision):
    pin = lookup(source,private,journal,pair,flow,revision)
    with restore(source,private,pin) as candidate:
        binding = candidate.binding
        if (binding.pair,binding.flow,binding.revision) != (pair,flow,revision):
            raise ValueError("wrong binding")
        checked = Candidate(source,private,candidate.root,binding,pin,journal)
        checked.check()
        yield checked
