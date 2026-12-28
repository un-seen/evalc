"""Fit weights.json from ../search.jsonl.

  python3 fit.py          check on the cases kept aside, then fit on every case and save
  python3 fit.py --check  5-fold check inside the other cases, with its misses; saves nothing
"""
import collections
import json
import math
import os
import random
import sys
import zlib

from program import WEIGHTS, decide, features

CASES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "search.jsonl")
BAND = {"ham_below": 0.07, "spam_above": 0.6}  # chosen with --check
PENALTY = 1e-3       # pulls weights towards zero
PASSES = 15
SMALLEST = 0.1       # weights nearer zero than this are left out of the file
SEEN_IN = 2          # a feature must be in at least this many messages


def fit(cases):
    """Logistic regression by stochastic gradient descent with AdaGrad steps."""
    rows = [(features(c["input"]["text"]), c["answer"]["label"] == "spam") for c in cases]
    count = collections.Counter(f for x, _ in rows for f in x)
    rows = [([(f, v) for f, v in x.items() if count[f] >= SEEN_IN], y) for x, y in rows]
    weights, squares = collections.defaultdict(float), collections.defaultdict(lambda: 1e-2)
    bias, rng = 0.0, random.Random(0)
    for step in range(PASSES):
        rng.shuffle(rows)
        for x, y in rows:
            score = bias + sum(weights[f] * v for f, v in x)
            error = 1 / (1 + math.exp(-max(-30, min(30, score)))) - y
            bias -= 0.05 * error / (1 + step)
            for f, v in x:
                g = error * v + PENALTY * weights[f]
                squares[f] += g * g
                weights[f] -= 0.1 * g / math.sqrt(squares[f])
    small = {f: round(w, 2) for f, w in sorted(weights.items()) if abs(w) >= SMALLEST}
    return {"bias": round(bias, 3), **BAND, "weights": small}


def report(name, scored):
    """scored: (case, decision) pairs from a model that never saw the case."""
    n, good, bad = len(scored), 0, 0
    for c, d in scored:
        right = d["value"] == c["answer"]["label"]
        good += d["accept"] and right
        bad += d["accept"] and not right
    print(f"{name}: {n} cases, right and accepted {good / n:.2%}, wrong but accepted {bad / n:.2%} ({bad})")


def main():
    with open(CASES, encoding="utf-8") as f:
        cases = [json.loads(line) for line in f if line.strip()]
    # A fixed fifth of the cases is kept aside, chosen by a hash of the id.
    aside = [c for c in cases if zlib.crc32(c["id"].encode()) % 5 == 0]
    rest = [c for c in cases if zlib.crc32(c["id"].encode()) % 5 != 0]

    if "--check" in sys.argv:
        scored = []
        for k in range(5):
            model = fit([c for i, c in enumerate(rest) if i % 5 != k])
            scored += [(c, decide(c["input"]["text"], model)) for c in rest[k::5]]
        report("5-fold", scored)
        for c, d in sorted(scored, key=lambda s: not s[1]["accept"]):
            if not d["accept"] or d["value"] != c["answer"]["label"]:
                print(f"  {'accepted' if d['accept'] else 'held'} as {d['value']}, is {c['answer']['label']}"
                      f"  {c['id']}  {c['input']['text'][:150]}")
        return

    model = fit(rest)
    report("kept aside", [(c, decide(c["input"]["text"], model)) for c in aside])
    with open(WEIGHTS, "w", encoding="utf-8") as f:
        json.dump(fit(cases), f, ensure_ascii=False, indent=0)


if __name__ == "__main__":
    main()
