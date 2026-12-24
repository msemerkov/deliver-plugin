"""Reconcile the three completed blocks and pool only the paired stages."""
import json
from pathlib import Path
from compare17 import summary
from replay import MUTATIONS

HERE = Path(__file__).parent


def aggregate(blocks):
    if set(blocks) != set(MUTATIONS):
        raise ValueError("missing block")
    paired = {n: summary(r) for n, r in blocks.items()}
    for n, report in blocks.items():
        if report["sessions"] != 16 or sum(len(v["roles"]) for v in report["variants"].values()) != 17:
            raise ValueError("incomplete turns")
        for key, row in report["variants"].items():
            if row["tokens"] != sum(r["total"] for r in row["roles"].values()):
                raise ValueError("token mismatch")
            if row["cli_ms"] != sum(r["ms"] for r in row["roles"].values()):
                raise ValueError("time mismatch")
            if key != "E":
                allowed = {m[0] for m in MUTATIONS[n]}
                for field in ("hits", "supplemental_hits"):
                    hits = row["checks"].get(field) or []
                    if len(set(hits)) != len(hits) or not set(hits) <= allowed:
                        raise ValueError("invalid mutation result")
    totals = {k:sum(r[k] for r in blocks.values()) for k in ("responses","sessions","tokens")}
    totals.update({k:sum(b["totals"][k] for b in paired.values()) for k in ("new","cached","output","ms")})
    variants = {}
    for key in "ABCDE":
        rows = [r["variants"][key] for r in blocks.values()]
        v = variants[key] = {k:sum(r[k] for r in rows) for k in ("tokens","cli_ms","issues")}
        if key != "E":
            v["gate_b"] = sum(r["step"]=="gate_b" for r in rows)
            v["primary_hits"] = sum(len(r["checks"]["hits"] or []) for r in rows)
            v["primary_scored"] = sum(len(MUTATIONS[n]) for n,r in blocks.items()
                                      if r["variants"][key]["checks"]["hits"] is not None)
        if key == "A":
            continue
        pairs = [p["pairs"][key] for p in paired.values()]
        for side in ("control","trial"):
            v[side] = [sum(p[side][i] for p in pairs) for i in range(2)]
        v["delta"] = [t-a for t,a in zip(v["trial"], v["control"])]
        v["pct"] = [round(100*d/a,2) for d,a in zip(v["delta"], v["control"])]
    return dict(totals=totals, variants=variants)


if __name__=="__main__":
    data={n:json.loads((HERE/f"block{n}_results.json").read_text()) for n in MUTATIONS}
    print(json.dumps(aggregate(data),indent=2))
