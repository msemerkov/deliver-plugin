"""Separate native negative controls against the pinned Rust engine, offline only."""
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
import block97 as block
from block97 import require


def exercise(root, book, pair, arm, case, expected):
    root.mkdir(mode=0o700)
    trial = block.Trial(root,pair,arm,book)
    trial.review_control = case
    trial.capture_review = True
    try:
        trial.run()
    except ValueError as exc:
        reason = exc.args[0]
        if expected == "review":
            require(reason in ("missing or oversized review","incomplete or foreign review"), reason)
        else:
            require(reason == ("review blocked",expected),reason)
    else:
        raise AssertionError("unexpected Gate B")
    charge = book.data["calls"][trial.branch+"/reviewer"]
    require(charge["tokens"] == 90 and charge["receipt"] and not book.data["pending"],
            "review not accounted")
    state = block.gate97.read(trial.work)
    require(state["step"] == expected and state["gates"]["gate_b"] != "approved",state["step"])
    require(not (root/"calls").exists() and not block.pilot.git(trial.work,"remote"),"forge touched")
    reports = list((trial.data/"reports").glob("*-deliver-correctness-reviewer.json"))
    if expected == "review":
        require(not reports,"unexpected report")
    else:
        require(trial.review_evidence.claims == ("C1",) and trial.review_evidence.verdict == "OBJECTIONS",
                "lost blind claim")
        require(len(reports)==1 and json.loads(reports[0].read_bytes())["issues"][0]["severity"]==case,
                "lost finding")
    print(pair,arm,case,expected,flush=True)


def run():
    require(block.batch97.digest(block.ENGINE.read_bytes()) ==
            json.loads(block.FROZEN.read_bytes())["engine_sha256"],"wrong engine")
    cases = [("01","light","MAJOR","implement"),("01","full","BLOCKER","tests"),
             ("02","full","refused","review"),("02","light","stale","review"),
             ("01","light","incomplete","review")]
    for pair, arm, case, expected in cases:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            quota = block.quota97.OfflineSource(89)
            with block.budget97.Ledger.create(root/"book","subscription",quota=quota) as book:
                exercise(root/"trial",book,pair,arm,case,expected)
                book.check()


if __name__ == "__main__":
    run()
