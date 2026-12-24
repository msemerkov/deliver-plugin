"""Admission control for sequential Codex pilot attempts. No prompts in output."""
import argparse
import json
from pathlib import Path
import time

STOP = 1_800_000
WINDOW = 258_400


def session(directory, thread, checkpoint, expected=()):
    # Discover root turns anew, including turns after a chat reply or midnight.
    roots = sorted(directory.rglob(f"*-{thread}.jsonl"))
    if not roots:
        raise ValueError("missing session")
    turns = set()
    for path in roots:
        with path.open() as stream:
            lines = [line for line in stream if 'token_usage_record' in line]
        for line in lines:
            row = json.loads(line)
            if row["type"] == "token_usage_record":
                p = row["payload"]
                if p["thread_id"] == thread and p["turn_id"] == p["root_turn_id"]:
                    turns.add(p["turn_id"])
    paths = (path for path in directory.rglob("*.jsonl")
             if path.parent >= roots[0].parent)
    seen = {}
    counts = ledger(paths, turns, seen, thread)
    if set(expected) - counts.keys():
        raise ValueError("missing expected worker")
    snapshot = json.dumps(dict(thread=thread, responses=seen))
    if checkpoint.exists():
        old = json.loads(checkpoint.read_text())
        if old["thread"] != thread or any(list(seen.get(k, ())) != v
                                          for k, v in old["responses"].items()):
            raise ValueError("lost or changed telemetry")
    temporary = checkpoint.with_suffix(".tmp")
    temporary.write_text(snapshot)
    temporary.replace(checkpoint)
    return counts


def ledger(paths, turn, seen=None, owner=None):
    seen = {} if seen is None else seen
    threads = {}
    turns = {turn} if isinstance(turn, str) else turn
    root = False
    for path in paths:
        with path.open() as stream:
            for line in stream:
                if 'token_usage_record' not in line:
                    continue
                row = json.loads(line)
                if row["type"] != "token_usage_record":
                    continue
                p = row["payload"]
                if p["root_turn_id"] not in turns:
                    continue
                thread = p["thread_id"]
                if thread not in path.name:  # inherited response
                    continue
                root |= p["turn_id"] == p["root_turn_id"] and owner in (None, thread)
                u = p["usage"]
                i, c, o, total = [u[k] for k in ("input_tokens", "cached_input_tokens",
                                                  "output_tokens", "total_tokens")]
                if any(type(n) is not int or n < 0 for n in (i, c, o, total)) or c > i or i+o != total:
                    raise ValueError("invalid counters")
                key = p["response_id"]
                if not key:
                    raise ValueError("missing response id")
                record = thread, i-c, c, o, p["root_turn_id"], p["turn_id"]
                if key in seen:
                    if seen[key] != record:
                        raise ValueError("conflicting response")
                    continue
                seen[key] = record
                counts = threads.setdefault(thread, [0, 0, 0])
                for j, value in enumerate(record[1:4]):
                    counts[j] += value
    if not root:
        raise ValueError("no root telemetry")
    return threads


def admit(threads, allocation, stop=STOP, reserve=2*WINDOW):
    if allocation <= 0 or reserve < 0 or not threads:
        raise ValueError("invalid reservation")
    used = sum(map(sum, threads.values()))
    return used, used + allocation + reserve < stop


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("turn")
    parser.add_argument("allocation", type=int)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--session-checkpoint", type=Path,
                        help="use session thread ID instead of turn and scan date directories")
    parser.add_argument("--expect", action="append", default=[])
    parser.add_argument("--stop", type=int, default=STOP)
    args = parser.parse_args()
    if args.expect and not args.session_checkpoint:
        parser.error("--expect requires session mode")
    previous = {}
    while True:
        threads = (session(args.directory, args.turn, args.session_checkpoint, args.expect)
                   if args.session_checkpoint else ledger(args.directory.glob("*.jsonl"), args.turn))
        if any(t not in threads or any(a < b for a,b in zip(threads[t], counts))
               for t, counts in previous.items()):
            raise ValueError("lost telemetry")
        used, ok = admit(threads, args.allocation, args.stop)
        if previous != threads:
            print(json.dumps(dict(used=used, admit=ok, threads=threads)), flush=True)
        if not ok:
            return 2
        if not args.watch:
            return 0
        previous = threads
        time.sleep(2)


if __name__ == "__main__":
    raise SystemExit(main())
