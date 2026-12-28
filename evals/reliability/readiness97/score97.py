"""Descriptive statistics only for the offline #97 first block."""
from dataclasses import dataclass, replace
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify97

ORDER = (("01", "light"), ("01", "full"), ("02", "full"), ("02", "light"))
STATES = ("gate_b", "failed", "cancelled", "open", "stalled")
MEASURES = ("tokens", "cli_ms", "active_ms", "operator_ms", "cost_micros")
DELIVERY = ("queue_ms", "ci_ms", "done_ms", "calendar_ms", "publication_micros")


@dataclass(frozen=True)
class Attempt:
    pair: str
    arm: str
    state: str
    accepted: bool | None
    tokens: int | None
    cli_ms: int | None = None
    elapsed_ms: int | None = None  # Through Gate B or stop, including operator waits
    operator_ms: int | None = None
    cost_micros: int | None = None  # Direct, reconciled, before publication
    interventions: int | None = None
    defects: int | None = None
    missed: int | None = None
    missed_blockers: int | None = None
    findings: int | None = None
    false_findings: int | None = None
    incidents: int | None = None
    simulated_ci: bool = False
    queue_ms: int | None = None
    ci_ms: int | None = None
    done_ms: int | None = None
    calendar_ms: int | None = None
    publication_micros: int | None = None  # Including CI

    def __post_init__(self):
        if (self.pair, self.arm) not in ORDER or self.state not in STATES:
            raise ValueError("unexpected attempt")
        if type(self.simulated_ci) is not bool or (self.accepted is not None and type(self.accepted) is not bool):
            raise ValueError("invalid outcome")
        for key, value in vars(self).items():
            if key not in ("pair", "arm", "state", "accepted", "simulated_ci"):
                count(value)
        for part, total in ((self.operator_ms, self.elapsed_ms), (self.missed, self.defects),
                            (self.missed_blockers, self.missed),
                            (self.false_findings, self.findings), (self.done_ms, self.calendar_ms)):
            if part is not None and total is not None and part > total:
                raise ValueError("inconsistent measurements")
        if any(getattr(self, k) is not None for k in DELIVERY) and not self.simulated_ci:
            raise ValueError("unmarked delivery")
        if self.arm == "full" and (self.simulated_ci or any(getattr(self, k) is not None for k in DELIVERY)):
            raise ValueError("full has no delivery")
        if self.simulated_ci and self.state != "gate_b":
            raise ValueError("CI before Gate B")

    @property
    def active_ms(self):
        if self.elapsed_ms is not None and self.operator_ms is not None:
            return self.elapsed_ms - self.operator_ms

    @property
    def solved(self):
        if self.state in ("open", "stalled"):
            return None
        return self.accepted if self.state == "gate_b" else False


def count(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("invalid counter")
    return value


def total(values):
    values = list(values)
    return sum(values) if values and None not in values else None


def ratio(a, b):
    return a / b if a is not None and b else None


def distribution(values):
    # Nearest rank. Never silently exclude an unmeasured attempt.
    n = len(values)
    result = {"total": total(values), "p50": None, "p95": None}
    if result["total"] is not None:
        ordered = sorted(values)
        for p in (50, 95):
            result[f"p{p}"] = ordered[(p * n - 1) // 100]
    return result


def summarize(attempts, shared_micros):
    attempts = list(attempts)
    if [(r.pair, r.arm) for r in attempts] != list(ORDER[:len(attempts)]):
        raise ValueError("missing, duplicate or reordered attempt")
    if set(shared_micros) - {r.pair for r in attempts}:
        raise ValueError("unknown pair")
    report = {"offline": True, "external_ci_successes": None, "delivery_cost": None,
              "pairs": {}, "arms": {}}
    for r in attempts:
        shared = count(shared_micros.get(r.pair))
        cost = None if shared is None or r.cost_micros is None else r.cost_micros + shared / 2
        fields = {k: getattr(r, k) for k in MEASURES}
        fields.update(cost_micros=cost, state=r.state, solved=r.solved)
        report["pairs"].setdefault(r.pair, {})[r.arm] = fields
    for pair in report["pairs"].values():
        pair["discordant"] = None
        if all(pair.get(k, {}).get("solved") is not None for k in ("light", "full")):
            pair["discordant"] = pair["light"]["solved"] != pair["full"]["solved"]
    for arm in ("light", "full"):
        rows = [r for r in attempts if r.arm == arm]
        fields = [report["pairs"][r.pair][arm] for r in rows]
        metrics = {k: distribution([f[k] for f in fields]) for k in MEASURES}
        solved = total(r.solved for r in rows)
        metrics.update(attempts=len(rows), solved=solved,
                       states={s: sum(r.state == s for r in rows) for s in STATES},
                       interventions=total(r.interventions for r in rows),
                       incidents=total(r.incidents for r in rows),
                       cost_per_solution=ratio(metrics["cost_micros"]["total"], solved),
                       missed_blockers=total(r.missed_blockers for r in rows),
                       missed_rate=ratio(total(r.missed for r in rows), total(r.defects for r in rows)),
                       false_rate=ratio(total(r.false_findings for r in rows), total(r.findings for r in rows)))
        if arm == "light":
            metrics["simulated_ci"] = sum(r.simulated_ci for r in rows)
            metrics.update({k: distribution([getattr(r, k) for r in rows]) for k in DELIVERY})
        report["arms"][arm] = metrics
    return report


def read_times(book, reviews):
    """Read only the ordered, sealed offline block after the ledger reopens."""
    import gate97
    import pair97
    import timing97

    with book.mutex:
        book.check()
        timers = book.data.get("timing", {})
        if ([r.key for r in reviews] != list(ORDER) or len({r.flow for r in reviews}) != len(ORDER)
                or set(timers) != {f"{p}-{a}" for p, a in ORDER}):
            raise ValueError("incomplete timed block")
        times = {}
        last = boot = None
        for review in reviews:
            pair, arm = review.key
            key = f"{pair}-{arm}"
            row = timers[key]
            active, operator = timing97.completed(row, key)
            matches = [r for r in pair97.records(book, pair) if r["arm"] == arm]
            if (len(matches) != 1 or matches[0]["flow"] != review.flow
                    or matches[0].get("timer") != gate97.digest(row)
                    or (last is not None and (boot != row["boot"] or last > row["start"]))):
                raise ValueError("unmatched Gate B measurement")
            times[review.key] = (active, operator)
            last, boot = row["last"], row["boot"]
        return times


def with_times(rows, times):
    if list(times) != list(ORDER) or [(r.pair, r.arm) for r in rows] != list(ORDER):
        raise ValueError("incomplete timing data")
    result = []
    for row in rows:
        active, operator = times[row.pair, row.arm]
        if (row.state != "gate_b" or count(active) is None or count(operator) is None
                or row.elapsed_ms is not None or row.operator_ms is not None):
            raise ValueError("invalid timing target")
        result.append(replace(row, elapsed_ms=active + operator, operator_ms=operator))
    return result


def control_rows():
    protocol, gateway = verify97.block_evidence()
    verify97.verify_block(protocol, gateway, verify97.load()[0])
    rows = []
    previous = 0
    for row in map(json.loads, protocol.splitlines()):
        current = row["budget"]["tokens"]
        rows.append(Attempt(row["pair"], row["arm"], row["events"][-1], row["acceptance"],
                            current - previous, simulated_ci=row["ci"] is not None))
        previous = current
    return rows


def rehearsal():
    return summarize(control_rows(), {})


if __name__ == "__main__":
    print(json.dumps(rehearsal(), indent=2, allow_nan=False))
