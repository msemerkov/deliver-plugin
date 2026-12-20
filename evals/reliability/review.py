"""Replay paired independent review findings without changing delivery policy."""
import json
from pathlib import Path


def replay(cases, adaptive):
    missed = defects = false = clean = assignments = 0
    for case in cases:
        # Decide before examining findings. Mandatory reviewers always run.
        extra = case["class"] == "major" or (adaptive and case["rollback_risk"])
        assignments += 1 + extra
        findings = set(case["first"])
        if extra:
            findings.update(case["extra"])
        planted = set(case["defects"])
        missed += len(planted - findings)
        defects += len(planted)
        if not planted:
            clean += 1
            false += bool(findings)
    return dict(n=len(cases), assignments=assignments, missed=missed, defects=defects,
                false_objections=false, clean=clean, seconds=None, usd=None)


if __name__ == "__main__":
    examples = json.loads(Path(__file__).with_name("holdout.json").read_text())
    print(json.dumps(dict(source="paired_agent_batches", fixed=replay(examples, False),
                          recommendation=replay(examples, True)), indent=2))
