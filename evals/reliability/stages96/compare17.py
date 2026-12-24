"""Reconcile paired stage costs after the complete block, with no external calls."""
import json
from pathlib import Path
from compare13 import compare


def summary(report):
    if report["status"]!="complete" or set(report["variants"])!=set("ABCDE"):
        raise ValueError("incomplete block")
    result=compare(report)
    for variant, pair in result["pairs"].items():
        pair["delta"]=[t-a for t,a in zip(pair["trial"],pair["control"])]
        pair["manual_spec_edit"]="spec_amendment" in report["variants"][variant]
    return result


if __name__=="__main__":
    print(json.dumps(summary(json.loads(Path(__file__).with_name("block17_results.json").read_text())),
                     indent=2))
