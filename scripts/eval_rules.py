"""Score the rule engine on the 300-example test set (data/test.jsonl).

The model's labels name a specific IC for `decoupling`; the rule engine names the rail.
Because the netlist cannot tell which IC is missing its capacitor, decoupling is scored
as "did you detect a decoupling problem on this board" for both.
"""
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from reviewer.convert import parse_text  # noqa: E402
from reviewer.rules import check  # noqa: E402


def norm(issues):
    return {("decoupling", "*") if i["rule"] == "decoupling" else (i["rule"], i["ref"]) for i in issues}


def main(path=os.path.join(os.path.dirname(__file__), "..", "data", "test.jsonl")):
    rows = [json.loads(line) for line in open(path)]
    exact = 0
    tp, fp, fn = Counter(), Counter(), Counter()
    for r in rows:
        gold = norm(json.loads(r["answer"])["issues"])
        pred = norm(check(*parse_text(r["netlist"])))
        exact += pred == gold
        for k in pred & gold: tp[k[0]] += 1
        for k in pred - gold: fp[k[0]] += 1
        for k in gold - pred: fn[k[0]] += 1
    print(f"Rule engine on {len(rows)} test boards: exact match {exact}/{len(rows)} = {exact/len(rows):.1%}")
    for rule in sorted(set(tp) | set(fp) | set(fn)):
        p = tp[rule] / max(tp[rule] + fp[rule], 1)
        rc = tp[rule] / max(tp[rule] + fn[rule], 1)
        print(f"  {rule:13} precision {p:.1%}  recall {rc:.1%}  (tp {tp[rule]}, fp {fp[rule]}, fn {fn[rule]})")


if __name__ == "__main__":
    main(*sys.argv[1:])
