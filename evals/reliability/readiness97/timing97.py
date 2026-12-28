"""Per-attempt monotonic deadline for the single-threaded offline rehearsal."""
from contextlib import contextmanager
import time


LIMIT_NS = 1800 * 10**9


class Attempt:
    def __init__(self, clock=time.monotonic_ns):
        self.clock = clock
        self.start = self.last = clock()
        self.waits = {}
        self.waiting = False
        self.closed = False

    def now(self):
        stamp = self.clock()
        if type(stamp) is not int or stamp < self.last:
            self.closed = True
            raise RuntimeError("invalid monotonic timestamp")
        self.last = stamp
        return stamp

    def check(self):
        if self.closed or self.waiting:
            raise RuntimeError("inactive attempt")
        active = self.now() - self.start - sum(self.waits.values())
        if active >= LIMIT_NS:
            self.closed = True
            raise TimeoutError("active time exhausted before Gate B")
        return (LIMIT_NS - active) / 10**9

    @contextmanager
    def operator(self, reason):
        self.check()
        if reason not in ("intake","gate_a","tests","implementation","gate_b","publication"):
            raise ValueError("unknown operator wait")
        begin = self.last
        self.waiting = True
        try:
            yield
        finally:
            self.waiting = False
            self.waits[reason] = self.waits.get(reason,0) + self.now() - begin

    def guarded(self, respond):
        def call(*args):
            self.check()
            result = respond(*args)
            self.check()
            return result
        return call

    def finish(self):
        self.check()
        self.closed = True
        elapsed = self.last - self.start
        return dict(elapsed_ns=elapsed, active_ns=elapsed-sum(self.waits.values()),
                    operator_ns=dict(self.waits))


def boot_id():
    """Only compare monotonic timestamps within one OS boot."""
    import hashlib
    from pathlib import Path
    import subprocess
    import sys
    import uuid

    if sys.platform == "darwin":
        raw = subprocess.check_output(["/usr/sbin/sysctl","-n","kern.bootsessionuuid"],
                                      timeout=5).decode()
    elif sys.platform == "linux":
        raw = Path("/proc/sys/kernel/random/boot_id").read_text()
    else:
        raise RuntimeError("boot identity unavailable")
    return hashlib.sha256(uuid.UUID(raw.strip()).bytes).hexdigest()


class Recorded(Attempt):
    """Use the existing private ledger lock, checksum and atomic replacement."""
    def __init__(self, book, pair, arm, *, resume=False, clock=time.monotonic_ns):
        if pair not in ("01","02") or arm not in ("light","full"):
            raise ValueError("invalid timed attempt")
        self.book = book
        self.key = pair + "-" + arm
        self.boot = boot_id()
        super().__init__(clock)
        with book.mutex:
            book.check()
            self.previous = book.data.get("timing",{}).get(self.key)
            if resume:
                row = self.previous
                if (not row or row["boot"] != self.boot or row["closed"] is not False
                        or row["key"] != self.key or row["limit"] != LIMIT_NS
                        or not 0 <= row["start"] <= row["last"] <= self.last
                        or any(type(n) is not int or n < 0 for n in row["waits"].values())
                        or sum(row["waits"].values()) > row["last"] - row["start"]):
                    raise RuntimeError("cannot restore timed attempt")
                self.start = row["start"]
                self.waits = row["waits"].copy()
            elif self.previous is not None or any(
                    (r["pair"],r["arm"]) == (int(pair),arm) for r in book.data["calls"].values()):
                raise RuntimeError("cannot reset timed attempt")
            self.save()
            self.check()

    def verify(self):
        self.book.check()
        if self.book.data.get("timing",{}).get(self.key) != self.previous:
            raise RuntimeError("superseded timer")

    def save(self):
        with self.book.mutex:
            self.verify()
            revision = self.previous["revision"] + 1 if self.previous else 1
            row = dict(key=self.key, revision=revision, boot=self.boot, limit=LIMIT_NS,
                       start=self.start, last=self.last, waits=self.waits.copy(), closed=self.closed)
            self.book.data.setdefault("timing",{})[self.key] = row
            self.book.save()
            self.previous = row

    def check(self):
        with self.book.mutex:
            self.verify()
            try:
                return super().check()
            except TimeoutError:
                self.save()
                raise

    @contextmanager
    def operator(self, reason):
        try:
            with super().operator(reason):
                yield
        finally:
            # Only completed waits are deducted. A crash during a prompt cannot add time.
            if not self.waiting and not self.closed:
                self.save()

    def finish(self):
        result = super().finish()
        self.save()
        return result


def completed(row, key):
    """Validate a closed Gate B timer before binding it to a pair record."""
    import re

    waits = {"intake", "tests", "implementation", "gate_b"}
    if key.endswith("-full"):
        waits.add("gate_a")
    if (type(row) is not dict or row.get("key") != key or row.get("closed") is not True
            or type(row.get("boot")) is not str or not re.fullmatch("[0-9a-f]{64}", row["boot"])
            or any(type(row.get(k)) is not int for k in ("revision", "limit", "start", "last"))
            or row["limit"] != LIMIT_NS or not 0 <= row["start"] <= row["last"]
            or row["revision"] < len(waits) + 2
            or type(row.get("waits")) is not dict or set(row["waits"]) != waits
            or any(type(n) is not int or n < 0 for n in row["waits"].values())):
        raise ValueError("invalid Gate B timer")
    operator = sum(row["waits"].values())
    active = row["last"] - row["start"] - operator
    if not 0 < active < LIMIT_NS:
        raise ValueError("invalid active time")
    # Truncate each component only once. Never count part of a wait as active.
    return active // 1_000_000, operator // 1_000_000
