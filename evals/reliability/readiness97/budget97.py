"""Block 1 admission ledger. Offline only. No transport to a paid provider."""
import fcntl
import hashlib
import json
import os
import tempfile
import threading
import time

MODEL = "gpt-6.3-astra"
CAPS = {"light": 1_000_000, "full": 1_500_000, "management": 200_000}
TOKEN_STOP, TOKEN_LIMIT = 5_400_000, 6_000_000
USD_STOP, USD_LIMIT = 27_000_000, 30_000_000  # millionths of a dollar
MINUTE = 6000  # actions_linux, per started minute
RATES = [200, 10, 1000]  # microcredits per token, Standard
QUOTA_STOP = 90
POLICY = [MODEL, RATES, CAPS, TOKEN_STOP, TOKEN_LIMIT, USD_STOP, USD_LIMIT, MINUTE, QUOTA_STOP]


class Stop(RuntimeError):
    pass


def usage(inputs, cached, outputs):
    if not all(type(v) is int and v >= 0 for v in (inputs, cached, outputs)) or cached > inputs:
        raise ValueError("invalid usage")
    return sum(a*b for a, b in zip(RATES, (inputs-cached, cached, outputs)))


def subscription(limits, observed, reload_off, now):
    """Trusted account observation, never supplied by the worker."""
    credits = limits.get("credits") or {}
    if (limits.get("ordinary") is not True or limits.get("reached") is not False
            or limits.get("spending_blocked") is not False):
        raise Stop("ordinary included usage not confirmed")
    if (limits.get("plan_type") != "prolite"
            or limits.get("limit_id") != "codex" or credits.get("has_credits") is not False
            or credits.get("unlimited") is not False or not 0 <= now-observed <= 60):
        raise Stop("subscription status unknown or paid fallback possible")
    windows = [limits.get("primary")]
    if limits.get("secondary") is not None:
        windows.append(limits["secondary"])
    for w in windows:
        if (not isinstance(w, dict) or type(w.get("used_percent")) not in (int, float)
                or not 0 <= w["used_percent"] < QUOTA_STOP or type(w.get("resets_at")) is not int
                or w["resets_at"] <= now):
            raise Stop("subscription window exhausted or unknown")
    if reload_off is not True:
        raise Stop("automatic reload not confirmed off")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class Ledger:
    """Single controller, one outstanding request. No automatic replay after a crash."""
    @classmethod
    def create(cls, root, micros_per_credit, *, quota=None):
        if micros_per_credit != "subscription" and (type(micros_per_credit) is not int or micros_per_credit <= 0):
            raise ValueError("missing tariff")
        root.mkdir(mode=0o700)
        return cls(root, _initial=micros_per_credit, quota=quota)

    def __init__(self, root, *, _initial=None, quota=None):
        self.quota = quota
        if root.resolve(strict=True) != root or root.stat().st_mode & 0o077:
            raise Stop("private physical ledger directory required")
        self.root = root
        self.path = root / "ledger.json"
        self.mutex = threading.RLock()
        self.fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.failed = False
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _initial is not None:
                if any(root.iterdir()):
                    raise Stop("not a fresh ledger")
                self.data = dict(policy=POLICY, rate=_initial, account=None, calls={}, ci={}, pending=None, stop=None)
                self.save()
            else:
                self.data = self.load()
                if self.data["pending"]:
                    self.halt("unresolved reservation after restart")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def load(self):
        try:
            if self.path.is_symlink() or self.path.stat().st_nlink != 1:
                raise ValueError()
            checksum, body = self.path.read_bytes().split(b"\n", 1)
            data = json.loads(body)
            if checksum != hashlib.sha256(body).hexdigest().encode() or data["policy"] != POLICY:
                raise ValueError()
            return data
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.failed = True
            raise Stop("ledger missing or damaged") from exc

    def save(self):
        body = encode(self.data)
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as f:
                f.write(hashlib.sha256(body).hexdigest().encode()+b"\n"+body)
                f.flush()
                os.fsync(f.fileno())
            os.replace(f.name, self.path)
            os.fsync(self.fd)
        except OSError as exc:
            self.failed = True
            raise Stop("ledger write failed") from exc

    def halt(self, reason):
        self.data["stop"] = reason
        self.save()

    def check(self):
        with self.mutex:
            if self.fd is None or self.failed or self.load() != self.data:
                self.failed = True
                raise Stop("ledger unavailable or changed")
            if self.data["stop"]:
                raise Stop(self.data["stop"])

    def reject(self, reason):
        self.halt(reason)
        raise Stop(reason)

    def report(self):
        with self.mutex:
            calls = list(self.data["calls"].values())
            tokens = sum(r["tokens"] for r in calls)
            units = sum(r["units"] for r in calls)
            price = self.data["rate"]
            model = 0 if price == "subscription" else (units*price+999999)//1000000
            minutes = sum(r["minutes"] for r in self.data["ci"].values())
            # Reserve both CI jobs throughout the block. No reliance on free minutes.
            ci = sum(max(15, self.data["ci"].get(k, {}).get("minutes", 0)) for k in ("1","2"))
            return dict(tokens=tokens, microcredits=units, ci_minutes=minutes,
                        usd_micros_reserved_ci_included=model+ci*MINUTE,
                        pending=self.data["pending"], stop=self.data["stop"])

    def limit(self):
        totals = self.report()
        money = totals["usd_micros_reserved_ci_included"]
        if totals["tokens"] > TOKEN_LIMIT or money > USD_LIMIT:
            return "hard ceiling breached"
        if totals["tokens"] >= TOKEN_STOP:
            return "block tokens"
        if money >= USD_STOP:
            return "block USD"
        return None

    def reserve(self, key, pair, arm, role, model, speed, inputs, outputs):
        with self.mutex:
            self.check()
            calls = self.data["calls"]
            if (self.data["pending"] or type(key) is not str or not key or key in calls
                    or type(pair) is not int or pair not in (1, 2) or arm not in CAPS
                    or type(role) is not str or not role or model != MODEL or speed != "standard"
                    or any(type(v) is not int or v <= 0 for v in (inputs, outputs))):
                self.reject("invalid or duplicate admission")
            if self.data["rate"] == "subscription":
                try:
                    limits, at, reload_off, identity = self.quota()
                    subscription(limits, at, reload_off, time.time())
                    if not identity or self.data.get("account") not in (None, identity):
                        raise Stop("account changed")
                except Exception:
                    self.reject("subscription not verified")
                self.check()
                self.data["account"] = identity
            spent = sum(r["tokens"] for r in calls.values() if (r["pair"],r["arm"]) == (pair,arm))
            if spent+inputs+outputs > CAPS[arm]:
                self.reject("arm tokens")
            calls[key] = dict(pair=pair, arm=arm, role=role, upper=[inputs,outputs],
                              tokens=inputs+outputs, units=usage(inputs,0,outputs), receipt=None)
            if self.data["rate"] == "subscription":
                calls[key]["quota"] = [w["used_percent"] for w in
                                       (limits.get("primary"), limits.get("secondary")) if w]
            reason = self.limit()
            if reason:
                del calls[key]
                self.reject(reason)
            self.data["pending"] = key
            self.save()

    def finish(self, key, response, inputs, cached, outputs):
        with self.mutex:
            self.check()
            calls = self.data["calls"]
            row = calls.get(key)
            try:
                units = usage(inputs,cached,outputs)
            except ValueError:
                self.reject("invalid usage")
            receipt = [response, inputs, cached, outputs]
            if row and row["receipt"] == receipt:
                return
            if (not row or key != self.data["pending"] or type(response) is not str or not response
                    or any(r["receipt"] and r["receipt"][0] == response for r in calls.values())):
                self.reject("unknown or conflicting response")
            row.update(tokens=inputs+outputs, units=units, receipt=receipt)
            self.data["pending"] = None
            reason = self.limit()
            if reason:
                self.reject(reason)
            if inputs > row["upper"][0] or outputs > row["upper"][1]:
                self.reject("usage exceeded reservation")
            self.save()

    def ci(self, pair, job, seconds):
        with self.mutex:
            self.check()
            jobs = self.data["ci"]
            if (type(pair) is not int or pair not in (1, 2) or type(job) is not str or not job
                    or type(seconds) is not int or seconds <= 0):
                self.reject("unknown CI usage")
            key = str(pair)
            row = dict(job=job, seconds=seconds, minutes=(seconds+59)//60)
            if jobs.get(key) == row:
                return
            if key in jobs or any(j["job"] == job for j in jobs.values()):
                self.reject("duplicate CI job")
            jobs[key] = row
            if seconds > 900:
                self.reject("CI timeout")
            self.save()
