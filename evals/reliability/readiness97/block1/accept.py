"""Controller-only oracle. Run with only the candidate product over a fresh frozen base."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deliver_engine import metrics, token_audit


def invalid(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("invalid input accepted")


def counters():
    for n in (0, 1, 17):
        valid = dict(input_tokens=n, cached_input_tokens=n, output_tokens=0)
        expected = dict(calls=1, input_tokens=n, cached_input_tokens=n,
                        uncached_input_tokens=0, output_tokens=0, total_tokens=n)
        for row in (valid, dict(valid, total_tokens=n)):
            assert token_audit.counts(row) == expected
        for bad in (False, True, float(n), str(n), None, n+1, -1):
            invalid(token_audit.counts, dict(valid, total_tokens=bad))
    invalid(token_audit.counts, dict(valid, cached_input_tokens=n+1))
    invalid(token_audit.counts, dict(valid, input_tokens=True))


def labels():
    for key in ("tokens", "manual_interventions", "cost_usd"):
        for bad in (10**400, -(10**400), True, float("inf"), float("nan")):
            invalid(metrics.validate_labels, {key:bad})
        for valid in (0, 2**64, 10**200):
            metrics.validate_labels({key:valid})
    invalid(metrics.validate_labels, dict(tokens=3.0))
    invalid(metrics.validate_labels, dict(missed=2, defects=1))
    metrics.validate_labels(dict(cost_usd=0.005, attempts=4, recoveries=4))


if __name__ == "__main__":
    {"01": counters, "02": labels}[sys.argv[1]]()
