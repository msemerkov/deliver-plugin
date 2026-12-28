"""Private, single-writer light checkout. No commands or Git metadata from the worker."""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import secrets
import select
import stat
import fcntl
from contextlib import contextmanager, nullcontext
from threading import Lock, Thread

from isolation97 import layout
from transfer97 import LIMIT


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(root, name):
    # Pin each directory separately, including across concurrent worker renames.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(root, flags)
    try:
        *dirs, leaf = name.split("/")
        for part in dirs:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        try:
            meta = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > LIMIT:
            raise ValueError("unsafe input")
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            def stable(info):
                return (os.path.samestat(info, meta) and info.st_nlink == 1 and
                        info.st_ctime_ns == meta.st_ctime_ns and info.st_mtime_ns == meta.st_mtime_ns)
            if not stable(os.fstat(fd)):
                raise ValueError("replaced input")
            data = stream.read(LIMIT + 1)
            if (len(data) != meta.st_size or not stable(os.fstat(fd)) or
                    not stable(os.stat(leaf, dir_fd=parent, follow_symlinks=False))):
                raise ValueError("unstable input")
            if b"\x00" in data:
                raise ValueError("binary file")
            data.decode("utf-8")
            return data
    finally:
        os.close(parent)


def validate(names):
    names = sorted(names)
    if not 1 <= len(names) <= 64 or len(set(n.lower() for n in names)) != len(names):
        raise ValueError("invalid scope")
    for name in names:
        if len(name) > 240 or any(not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._-]*", part)
                                 for part in name.split("/")):
            raise ValueError("unsafe path")
    return names


def snapshot(root, names):
    return tuple((name, read(root, name)) for name in validate(names))


@dataclass(frozen=True)
class Plan:
    baseline: tuple
    edits: tuple
    state: str
    phase: str
    nonce: str
    scope: tuple
    output_mode: int = 0o600
    used: object = field(default_factory=Lock, compare=False, repr=False)

    def summary(self):
        def text(value):
            return value.decode() if value is not None else None
        old = dict(self.baseline)
        return json.dumps(dict(output_mode=oct(self.output_mode), state=self.state, phase=self.phase, nonce=self.nonce, scope=self.scope,
            base=[[n, digest(b) if b is not None else None] for n, b in self.baseline],
            changes=[dict(path=n, before=text(old[n]), after=text(b)) for n, b in self.edits]),
            ensure_ascii=True, indent=2)

    @property
    def token(self):
        return digest(self.summary().encode())[:24]


def capture(worker, controller, baseline, names, state, phase, *, output_mode=0o600):
    layout(worker, controller)
    names = tuple(validate(names))
    old = dict(baseline)
    if snapshot(controller, old) != baseline or not set(names) <= old.keys():
        raise ValueError("scope or baseline changed")
    edits = tuple((n, b) for n, b in snapshot(worker, names) if b != old[n])
    if not edits:
        raise ValueError("empty proposal")
    return Plan(baseline, edits, digest(state), phase, secrets.token_hex(16), names, output_mode)


def dialog(plan, terminal, source, timeout=None, *, waiting=nullcontext):
    if not terminal.isatty() or not source.isatty():
        raise ValueError("operator terminal required")
    terminal.write(plan.summary() + "\nType approve " + plan.token + " or reject\n")
    terminal.flush()
    with waiting():
        if timeout is not None and not select.select([source], [], [], timeout)[0]:
            raise TimeoutError("fixture reply timeout")
        return source.readline(64).rstrip("\r\n")


def operator(plan):
    with open("/dev/tty", "w", encoding="ascii") as output, open("/dev/tty", "r", encoding="ascii") as source:
        return dialog(plan, output, source)


def replay(plan, *, waiting=nullcontext):
    # Read the complete prompt concurrently, including when it exceeds
    # the terminal output buffer. This is a fixture, never a live decision.
    master, slave = pty.openpty()
    def respond():
        expected = (plan.summary() + "\nType approve " + plan.token + " or reject\n").replace("\n", "\r\n").encode()
        received = bytearray()
        try:
            while len(received) < len(expected):
                if not select.select([master], [], [], 5)[0]:
                    return
                chunk = os.read(master, 16384)
                if not chunk:
                    return
                received.extend(chunk)
            answer = "approve " + plan.token if received == expected else "reject"
            os.write(master, (answer + "\n").encode())
            select.select([master], [], [], 1)
        except OSError:
            return

    thread = Thread(target=respond, daemon=True)
    thread.start()
    try:
        with os.fdopen(slave, "w", closefd=False) as out, os.fdopen(slave, "r", closefd=False) as inp:
            return dialog(plan, out, inp, timeout=6, waiting=waiting)
    finally:
        os.close(slave)
        thread.join(timeout=6)
        os.close(master)


def checkpoint(label):
    """Fault injection seam for the subprocess tests."""


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def locked(controller):
    if controller.resolve(strict=True) != controller:
        raise ValueError("redirected controller")
    directory = controller
    for part in (".agents", "batch97"):
        directory = directory / part
        try:
            directory.mkdir(mode=0o700)
            sync_dir(directory.parent)
        except FileExistsError:
            if not stat.S_ISDIR(directory.lstat().st_mode):
                raise ValueError("redirected recovery directory")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield directory
    finally:
        os.close(fd)


def write(directory, dest, data, mode=0o600):
    if data is None:
        dest.unlink()
    else:
        stage = directory / "stage"
        with stage.open("xb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        checkpoint("preparing" if dest.name == "pending" and dest.parent == directory else "staged")
        os.replace(stage, dest)
    sync_dir(dest.parent)
    if dest.parent != directory:
        sync_dir(directory)


def mode(path, value):
    return None if value is None else stat.S_IMODE(path.lstat().st_mode)


def record(controller, plan):
    if type(plan.output_mode) is not int or plan.output_mode not in (0o600, 0o644):
        raise ValueError("invalid output mode")
    edits = dict(plan.edits)
    rows = {}
    for name, old in plan.baseline:
        new = edits.get(name, old)
        permissions = mode(controller / name, old)
        if permissions is not None and permissions > 0o777:
            raise ValueError("unsupported file mode")
        rows[name] = [None if old is None else old.decode(), permissions,
                      None if new is None else digest(new)]
    fields = [str(controller), plan.state, rows]
    if plan.output_mode != 0o600:
        fields.append(plan.output_mode)
    body = json.dumps(fields, ensure_ascii=True).encode()
    return digest(body).encode() + b"\n" + body


def restore(directory, controller, state):
    pending = directory / "pending"
    (directory / "stage").unlink(missing_ok=True)
    try:
        info = pending.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 32 * 1024 * 1024:
        raise ValueError("invalid recovery journal")
    checksum, _, body = pending.read_bytes().partition(b"\n")
    if checksum != digest(body).encode():
        raise ValueError("damaged recovery journal")
    root, revision, rows, *modes = json.loads(body)
    # Journals from before explicit permissions always wrote private files.
    output_mode, = modes or [0o600]
    if type(output_mode) is not int or output_mode not in (0o600, 0o644):
        raise ValueError("invalid recovery mode")
    if root != str(controller) or digest(state()) != revision:
        raise ValueError("recovery context changed")
    # Validate the entire scope before overwriting even one file.
    original = {}
    undo = []
    for name, current in snapshot(controller, rows):
        text, permissions, after = rows[name]
        old = original[name] = None if text is None else text.encode()
        if old is not None and (type(permissions) is not int or not 0 <= permissions <= 0o777):
            raise ValueError("unsafe original mode")
        if current == old and mode(controller / name, current) == permissions:
            continue
        if ((None if current is None else digest(current)) != after or current == old
                or (current is not None and mode(controller / name, current) != output_mode)):
            raise ValueError("recovery conflict")
        undo.append((name, old, permissions))
    for name, data, permissions in undo:
        write(directory, controller / name, data, permissions)
        checkpoint("undo:" + name)
    if dict(snapshot(controller, rows)) != original or digest(state()) != revision:
        raise ValueError("recovery verification failed")
    pending.unlink()
    sync_dir(directory)
    return True


def recover(controller, state):
    with locked(controller) as directory:
        return restore(directory, controller, state)


def commit(plan, worker, controller, state, decide=operator):
    layout(worker, controller)
    with locked(controller) as directory:
        if restore(directory, controller, state):
            raise ValueError("interrupted batch restored, review again")
        return apply(plan, worker, controller, state, decide, directory)


def apply(plan, worker, controller, state, decide, directory):
    if not plan.used.acquire(blocking=False):
        raise ValueError("decision already consumed")
    old = dict(plan.baseline)
    edits = dict(plan.edits)
    if not edits or not edits.keys() <= old.keys():
        raise ValueError("invalid proposal")
    def check():
        fresh = snapshot(worker, plan.scope)
        if (digest(state()) != plan.state or snapshot(controller, old) != plan.baseline
                or tuple((n, b) for n, b in fresh if b != old[n]) != plan.edits):
            raise ValueError("stale proposal")
    check()
    if decide(plan) != "approve " + plan.token:
        raise ValueError("decision rejected")
    check()
    pending = directory / "pending"
    try:
        write(directory, pending, record(controller, plan))
        checkpoint("prepared")
        for name, data in plan.edits:
            write(directory, controller / name, data, plan.output_mode)
            checkpoint("apply:" + name)
        result = snapshot(controller, old)
        if dict(result) != {**old, **edits} or digest(state()) != plan.state:
            raise ValueError("snapshot changed")
        if any(mode(controller / n, b) != plan.output_mode for n, b in plan.edits if b is not None):
            raise ValueError("output mode changed")
        checkpoint("verified")
        pending.unlink()
        sync_dir(directory)
        checkpoint("committed")
        return result
    except BaseException:
        restore(directory, controller, state)
        raise
