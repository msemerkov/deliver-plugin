"""Read-only admission of a controller-owned commit. No push or PR creation."""
import re
import subprocess

import prepare97
import repository97


def verify(root, pair, branch, head, approved):
    """Compare Git objects to the immutable, independently approved byte snapshot."""
    if pair not in prepare97.PAIRS or branch != f"pilot97/{pair}-light":
        raise ValueError("unexpected pilot destination")
    if not isinstance(head, str) or not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError("expected full commit ID")
    product = f"deliver_engine/{prepare97.PAIRS[pair][0]}.py"
    tests = f"test_{pair}.py"
    expected = dict(approved)
    if len(approved) != 2 or set(expected) != {product, tests} or not all(
            isinstance(body, bytes) and body for body in expected.values()):
        raise ValueError("expected one approved test and one approved product")

    def git(*args):
        try:
            return prepare97.git(root, "--no-replace-objects", *args)
        except subprocess.CalledProcessError as exc:
            raise ValueError("missing or unreadable candidate") from exc

    def current():
        if git("rev-parse","--verify","HEAD").strip() != head.encode():
            raise ValueError("candidate moved")

    current()
    base = repository97.BASE
    header = git("cat-file","commit",head).split(b"\n\n",1)[0].splitlines()
    if [line for line in header if line.startswith(b"parent ")] != [b"parent " + base.encode()]:
        raise ValueError("expected only the frozen parent")
    diff = git("diff-tree","--no-commit-id","--no-renames","--name-status","-r","-z",base,head)
    if diff != f"M\0{product}\0A\0{tests}\0".encode():
        raise ValueError("unexpected change set")
    for name, body in expected.items():
        entry = git("ls-tree","-z",head,"--",name)
        if not entry.startswith(b"100644 blob ") or git("cat-file","blob",head+":"+name) != body:
            raise ValueError("candidate differs from approved snapshot")
    current()
    return head


def preflight(root, pair, branch, head, approved, remote=repository97.check):
    """Recheck after the network round trip. Only the returned SHA may be used."""
    approved = tuple(approved)
    verify(root, pair, branch, head, approved)
    remote()
    return verify(root, pair, branch, head, approved)
