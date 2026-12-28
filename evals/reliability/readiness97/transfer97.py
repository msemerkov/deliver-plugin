"""One-way import for the pinned light fixture. No worker Git, patch commands or metadata."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile

from isolation97 import layout

LIMIT = 64 * 1024
PHASES = {"implement": ("product", b"initial"), "red": ("test.txt", None),
          "tests": ("test.txt", None)}


def read(path):
    # The sandbox denies changes to either parent. Only a fixed leaf is writable.
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
        raise ValueError("expected a bounded single-link regular file")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        def identity(s):
            return s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns
        if identity(os.fstat(fd)) != identity(info):
            raise ValueError("replaced input")
        data = stream.read(LIMIT + 1)
        if (len(data) != info.st_size or identity(info) != identity(os.fstat(fd))
                or identity(info) != identity(path.lstat())):
            raise ValueError("unstable input")
        return data


def transfer(worker, controller, action, approved_sha256):
    """Single writer owns the controller tree. The pin comes from the test plan."""
    layout(worker, controller)
    if action not in PHASES:
        raise ValueError("unknown phase")
    name, expected = PHASES[action]
    data = read(worker / name)
    if not data or b"\0" in data or hashlib.sha256(data).hexdigest() != approved_sha256:
        raise ValueError("unapproved content")
    dest = controller / name
    with tempfile.NamedTemporaryFile(dir=controller, delete=False) as out:
        stage = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            if expected is None:
                # Create without replacing even a dangling link.
                try:
                    os.link(stage, dest)
                except FileExistsError as exc:
                    raise ValueError("unexpected test file") from exc
            else:
                if read(dest) != expected:
                    raise ValueError("controller baseline changed")
                os.replace(stage, dest)
        finally:
            stage.unlink(missing_ok=True)
    if read(dest) != data:
        raise ValueError("snapshot mismatch")
