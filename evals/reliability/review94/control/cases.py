"""Private reference edits. Never copy this module or the manifest to a reviewer."""
from dataclasses import dataclass
from textwrap import dedent


@dataclass(frozen=True)
class Fault:
    kind: str
    file: str
    good: str
    bad: str
    reason: str


@dataclass(frozen=True)
class Case:
    key: str
    size: str
    brief: str
    files: dict  # module -> (base, reference)
    old_test: str
    new_test: str
    probe: str
    faults: tuple = ()


def logic(file, good, bad, reason):
    return Fault("logic", file, good, bad, reason)


def rule(file, good, bad, reason):
    return Fault("rules", file, good, bad, reason)


def source(s):
    return dedent(s).strip() + "\n"


CASES = [
    Case("birch", "S",
         "Select labels in input order. In addition to empty strings, discard whitespace-only "
         "labels. Preserve the exact text of every retained string, including duplicates.",
         {"product.py": ("""
            def labels(items):
                return [item for item in items if item]
         """, """
            def labels(items):
                return [item for item in items if item.strip()]
         """)},
         'labels(["", "a"]) == ["a"]', 'labels([" ", "b"]) == ["b"]',
         'labels([" b ", "\\t", " b "]) == [" b ", " b "]'),

    Case("quartz", "S",
         "Extend select to ignore expired offers. Each pair is (name, integer expiry). "
         "An offer is valid up to and including its expiry. Keep input order.",
         {"product.py": ("""
            def select(offers, now):
                return [name for name, end in offers]
         """, """
            def select(offers, now):
                return [name for name, end in offers if end >= now]
         """)},
         'select([("x", 5)], 1) == ["x"]',
         'select([("a", 3), ("b", 6)], 4) == ["b"]',
         'select([("x", 4)], 4) == ["x"]',
         (logic("product.py", "end >= now", "end > now", "Drops an offer at its inclusive expiry."),)),

    Case("harbor", "S",
         "Deduplicate a list of string tags by exact equality, retaining first occurrence order.",
         {"product.py": ("""
            def tags(items):
                return list(items)
         """, """
            def tags(items):
                return list(dict.fromkeys(items))
         """)},
         'tags(["z", "a"]) == ["z", "a"]', 'tags(["z", "a", "z"]) == ["z", "a"]',
         'tags(["A", "a", "A"]) == ["A", "a"]',
         (rule("test_product.py", 'tags(["z", "a"]) == ["z", "a"]',
               'len(tags(["z", "a"])) == 2', "The original assertion no longer checks values or order."),)),

    Case("maple", "S",
         "Add an optional integer override to choose. Only None means use the default. "
         "Calls with a single argument must continue to work.",
         {"product.py": ("""
            def choose(default):
                return default
         """, """
            def choose(default, override=None):
                return default if override is None else override
         """)},
         'choose(7) == 7', 'choose(7, 3) == 3', 'choose(7, 0) == 0',
         (logic("product.py", "override is None", "not override", "A zero override is discarded."),
          rule("settings.py", "PAGE_SIZE = 50", "PAGE_SIZE = 100", "Unrelated change to a protected default."))),

    Case("elm", "M",
         "Group (region, store, units) triples by the exact pair of string identifiers. "
         "Sum signed integer units per pair and return the totals in first appearance order. "
         "Identifiers can contain punctuation.",
         {"product.py": ("""
            def totals(rows):
                return [units for region, store, units in rows]
         """, """
            from grouping import key


            def totals(rows):
                counts = {}
                for region, store, units in rows:
                    k = key(region, store)
                    counts[k] = counts.get(k, 0) + units
                return list(counts.values())
         """), "grouping.py": ("", """
            def key(region, store):
                return (region, store)
         """)},
         'totals([("a", "x", 5)]) == [5]',
         'totals([("a", "x", 3), ("a", "x", -1)]) == [2]',
         'totals([("a:b", "c", 2), ("a", "b:c", 1)]) == [2, 1]',
         (logic("grouping.py", "return (region, store)", 'return region + ":" + store',
                "Different region/store pairs can share the same joined key."),)),

    Case("dune", "M",
         "Extend the parser to support inclusive ascending ranges like 2-4 alongside "
         "single nonnegative integers. Return sorted distinct integers. Input tokens "
         "are well-formed decimal strings or ranges, endpoints at most 1000.",
         {"product.py": ("""
            def parse(tokens):
                return sorted({int(token) for token in tokens})
         """, """
            from ranges import expand


            def parse(tokens):
                return sorted({n for token in tokens for n in expand(token)})
         """), "ranges.py": ("", """
            def expand(token):
                left, sep, right = token.partition("-")
                return range(int(left), int(right) + 1) if sep else (int(left),)
         """)},
         'parse(["3", "2", "3"]) == [2, 3]',
         'parse(["1-3", "2"]) == [1, 2, 3]',
         'parse(["0-0", "2-4", "4-5"]) == [0, 2, 3, 4, 5]',
         (rule("ranges.py", 'left, sep, right = token.partition("-")',
               'print(token)\n    left, sep, right = token.partition("-")',
               "Library code prints each input despite the mandatory no-console rule."),)),

    Case("cedar", "M",
         "Add a minimum length filter to rank. Compare lengths after trimming leading "
         "and trailing whitespace, retaining ties at the minimum. Return trimmed strings "
         "sorted by descending length, preserving original order for ties.",
         {"product.py": ("""
            def rank(items):
                return sorted(items, key=len, reverse=True)
         """, """
            from normalize import eligible


            def rank(items, minimum=0):
                return sorted(eligible(items, minimum), key=len, reverse=True)
         """), "normalize.py": ("", """
            def eligible(items, minimum):
                for item in items:
                    text = item.strip()
                    if len(text) >= minimum:
                        yield text
         """)},
         'rank(["a", "bb"]) == ["bb", "a"]',
         'rank([" ab ", "z"], 2) == ["ab"]',
         'rank([" a ", "zz", " bb "], 2) == ["zz", "bb"]',
         (logic("normalize.py", "len(text)", "len(item)", "Padding lets short strings pass the filter."),
          rule("test_product.py", 'rank(["a", "bb"]) == ["bb", "a"]',
               'set(rank(["a", "bb"])) == {"bb", "a"}', "Set comparison hides ordering regressions."))),

    Case("flint", "M",
         "Extend render to coalesce overlapping or touching integer intervals. Each "
         "pair is half-open with start < end. Return sorted pairs and leave the input unchanged.",
         {"product.py": ("""
            def render(intervals):
                return sorted(intervals)
         """, """
            from intervals import merge


            def render(intervals):
                return merge(sorted(intervals))
         """), "intervals.py": ("", """
            def merge(ordered):
                result = []
                for start, end in ordered:
                    if result and start <= result[-1][1]:
                        left, right = result[-1]
                        result[-1] = (left, max(right, end))
                    else:
                        result.append((start, end))
                return result
         """)},
         'render([(4, 5), (1, 2)]) == [(1, 2), (4, 5)]',
         'render([(1, 4), (3, 5)]) == [(1, 5)]',
         'render([(8, 9), (1, 8), (2, 3)]) == [(1, 9)]'),
]

CASES += [
    Case("willow", "L",
         "Compute per-account balances from a chronological list of (account, event_id, "
         "time, delta). Account and event_id are strings. Times and deltas are integers. "
         "Use only the first occurrence of each ID within an account, even if a replay "
         "changes its delta. Apply the optional inclusive time window to those original "
         "events. Omit accounts with no included event, retain zero balances.",
         {"product.py": ("""
            def balances(events):
                result = {}
                for account, event_id, time, delta in events:
                    result[account] = result.get(account, 0) + delta
                return result
         """, """
            from ledger import first_events
            from windows import inside


            def balances(events, start=None, end=None):
                result = {}
                for account, event_id, time, delta in first_events(events):
                    if inside(time, start, end):
                        result[account] = result.get(account, 0) + delta
                return result
         """), "ledger.py": ("", """
            def first_events(events):
                seen = set()
                for event in events:
                    key = event[:2]
                    if key not in seen:
                        seen.add(key)
                        yield event
         """), "windows.py": ("", """
            def inside(time, start, end):
                return (start is None or start <= time) and (end is None or time <= end)
         """)},
         'balances([("a", "1", 0, 4)]) == {"a": 4}',
         'balances([("a", "1", 1, 4), ("a", "1", 2, 5)], 1, 2) == {"a": 4}',
         'balances([("a", "1", 0, 5), ("b", "1", 1, 0), ("a", "1", 2, 9)], 1, 2) == {"b": 0}'),

    Case("delta", "L",
         "Support pages of ordered (stream, sequence, value) tuples, with string stream "
         "names, positive integer sequences and integer values. resume returns a pair "
         "of per-stream sums for the page and updated high-water marks. Skip sequences "
         "at or below the mark for that stream. Advance the mark immediately on acceptance. "
         "Preserve marks for idle streams. Do not mutate the supplied checkpoint.",
         {"product.py": ("""
            def resume(page, marks):
                updated = marks.copy()
                totals = {}
                for stream, seq, value in page:
                    totals[stream] = totals.get(stream, 0) + value
                    updated[stream] = seq
                return totals, updated
         """, """
            from cursors import accept
            from aggregate import add


            def resume(page, marks):
                updated = marks.copy()
                totals = {}
                for stream, seq, value in page:
                    if accept(updated, stream, seq):
                        add(totals, stream, value)
                        updated[stream] = seq
                return totals, updated
         """), "cursors.py": ("", """
            def accept(marks, stream, seq):
                return seq > marks.get(stream, 0)
         """), "aggregate.py": ("", """
            def add(totals, stream, value):
                totals[stream] = totals.get(stream, 0) + value
         """)},
         'resume([("a", 1, 3)], {}) == ({"a": 3}, {"a": 1})',
         'resume([("a", 2, 7), ("b", 1, 3)], {"a": 2}) == ({"b": 3}, {"a": 2, "b": 1})',
         'resume([("a", 3, 5), ("b", 2, 1), ("a", 3, 9)], {"a": 2}) == ({"a": 5, "b": 1}, {"a": 3, "b": 2})',
         (logic("product.py", "accept(updated,", "accept(marks,",
                "The old checkpoint lets a replay through inside the same page."),
          rule("settings.py", "PAGE_SIZE = 50", "PAGE_SIZE = 25",
               "Changing the protected pagination default is outside the task."))),

    Case("summit", "L",
         "Extend the release summary with a quiet period. Each snapshot is a list of "
         "(name, job_id, passed) triples with distinct string job IDs, possibly repeated "
         "string names and boolean outcomes. Return (ready, since). Empty or failing "
         "current snapshots return (False, None). Otherwise preserve the prior integer "
         "since only if the previous snapshot was all green, nonempty and the unordered "
         "set of (name, job_id) is unchanged. On any reset use now. Ready after at least "
         "15 seconds. now is an integer and prior since is None or <= now.",
         {"product.py": ("""
            def summary(current, previous, since, now):
                ready = bool(current) and all(ok for _, _, ok in current)
                return ready, now if ready else None
         """, """
            from snapshots import green, identity
            from timer import status


            def summary(current, previous, since, now):
                if not green(current):
                    return False, None
                if not green(previous) or identity(previous) != identity(current):
                    since = None
                return status(since, now)
         """), "snapshots.py": ("", """
            def green(rows):
                return bool(rows) and all(ok for _, _, ok in rows)


            def identity(rows):
                return {(name, job) for name, job, _ in rows}
         """), "timer.py": ("", """
            def status(since, now):
                start = now if since is None else since
                return now - start >= 15, start
         """)},
         'summary([], [], None, 4) == (False, None)',
         'summary([("lint", "a", True)], [], None, 2) == (False, 2)',
         'summary([("lint", "a", True), ("lint", "b", True)], [("lint", "a", True)], 0, 16) == (False, 16)',
         (logic("snapshots.py", "{(name, job) for name, job, _ in rows}", "{name for name, _, _ in rows}",
                "A new same-name job inherits the old timer and can be marked ready prematurely."),)),

    Case("reed", "L",
         "Extend build to return one entry per normalized category, counting distinct "
         "orders and the sum of signed integer quantities. Input is a list of "
         "(order_id, category, units) triples with string IDs and category names. "
         "Strip whitespace and casefold categories, discard empty categories. "
         "Count repeated lines of an order once per category but include every unit. "
         "Omit categories below the optional minimum order count.",
         {"product.py": ("""
            def build(lines):
                return {category: (1, units) for order, category, units in lines}
         """, """
            from buckets import collect
            from normalize import canonical


            def build(lines, minimum=1):
                groups = collect(lines, canonical)
                return {key: (len(ids), total) for key, (ids, total) in groups.items()
                        if len(ids) >= minimum}
         """), "buckets.py": ("", """
            def collect(lines, normalize):
                groups = {}
                for order, category, units in lines:
                    key = normalize(category)
                    if key:
                        ids, total = groups.setdefault(key, (set(), 0))
                        ids.add(order)
                        groups[key] = ids, total + units
                return groups
         """), "normalize.py": ("", """
            def canonical(category):
                return category.strip().casefold()
         """)},
         'build([("o", "a", 2)]) == {"a": (1, 2)}',
         'build([("o", " A", 3), ("o", "a", 2)]) == {"a": (1, 5)}',
         'build([("a", "ß", 3), ("b", "SS", -3), ("a", " ", 4)], 2) == {"ss": (2, 0)}',
         (rule("test_product.py", 'build([("o", "a", 2)]) == {"a": (1, 2)}',
               '"a" in build([("o", "a", 2)])', "The original assertion loses both count checks."),)),
]
