"""Pairwise differences on the scored record without any host access."""
import json
from pathlib import Path


def compare(report):
    groups=report["variants"]
    def part(v,roles):
        rows=[groups[v]["roles"][key] for key in roles]
        return [sum(r[key] for r in rows) for key in ("total","ms")]
    comparisons={}
    for v,roles in (("B","TR"),("C","TR"),("D","S"),("E","V")):
        if v not in groups or not set(roles)<=groups[v]["roles"].keys():
            continue
        control=part("A",roles)
        trial=part(v,roles)
        comparisons[v]=dict(roles=roles,control=control,trial=trial,
            change_pct=[round(100*(t/a-1),2) for t,a in zip(trial,control)])
        if v!="E" and "verdict" in groups[v]:
            comparisons[v]["overall_change_pct"]=[
                round(100*(groups[v][k]/groups["A"][k]-1),2) for k in ("tokens","cli_ms")]
    totals={k:sum(r[k] for g in groups.values() for r in g["roles"].values())
            for k in ("new","cached","output","ms")}
    if sum(totals[k] for k in ("new","cached","output"))!=report["tokens"]:
        raise ValueError("unreconciled total")
    return dict(pairs=comparisons,totals=totals)


if __name__=="__main__":
    print(json.dumps(compare(json.loads(Path(__file__).with_name("block13_results.json").read_text())),
                     indent=2))
