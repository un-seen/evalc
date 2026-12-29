"""Receipts from CORD v2 (Park et al., 2019, NAVER Clova; CC BY 4.0): https://huggingface.co/datasets/naver-clova-ix/cord-v2
Needs: pip install pyarrow fsspec aiohttp requests. Downloads the labels only, not the photos.

What is kept: each printed word and its box, in reading order. CORD's own label for each word is left out, since it gives the answer away.
search and gate come from CORD's train split; sealed is its validation and test splits.

CORD has some receipts more than once, as another photo or another order of the same things. Each is kept only in the first of search, gate and sealed that has it.
corrections.jsonl lists the answers changed after a look at the photo, with the old answer, the new one and the reason. "left out" means the amount is not graded."""
import collections, json, os, re, sys
B = "https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/main/data/"
FILES = [("train", "train-00000-of-00004-b4aaeceff1d90ecb"), ("train", "train-00001-of-00004-7dbbe248962764c5"), ("train", "train-00002-of-00004-688fe1305a55e5cc"),
         ("train", "train-00003-of-00004-2d0cd200555ed7fd"), ("validation", "validation-00000-of-00001-cc3c5779fe22e8ca"), ("test", "test-00000-of-00001-9c204eb3f4e11791")]
def download():
    import fsspec, pyarrow.parquet as pq
    for split, f in FILES:
        with fsspec.open(B + f + ".parquet").open() as h:
            for x in pq.ParquetFile(h).read(columns=["ground_truth"])["ground_truth"].to_pylist(): yield split, json.loads(x)
def amount(v):
    """'144,695' and 'Rp 144.695,00' are 144695. Cents are dropped.
    Returns False when the label is not one clear amount, and the field is then not graded."""
    if v is None: return None
    if not isinstance(v, str): return False
    v = re.sub(r"^.*%", "", v)  # '10% 4,818' is a rate and then the amount
    d = re.sub(r"[^\d.,]", "", v).strip(".,")
    if re.search(r"[.,]\d{4,}$", d): return False  # '57,0000' has a digit too many
    d = re.sub(r"\D", "", re.sub(r"[.,]\d{2}$", "", d))
    return int(d) if d and "-" not in v else False
def case(i, split, g):
    words = [{"text": w["text"], "box": [w["quad"][k] for k in ("x1", "y1", "x3", "y3")]} for l in g["valid_line"] for w in l["words"]]
    words.sort(key=lambda w: (w["box"][1], w["box"][0])); p = g["gt_parse"]; t, s = p.get("total"), p.get("sub_total")
    if not isinstance(t, dict) or isinstance(s, list): return None
    a = {"subtotal": amount((s or {}).get("subtotal_price")), "tax": amount((s or {}).get("tax_price")), "total": amount(t.get("total_price"))}
    return {"id": f"{split}-{i}", "input": {"words": words}, "answer": {k: v for k, v in a.items() if v is not False}}
def correct(sets):
    cases = {c["id"]: c["answer"] for v in sets.values() for c in v}
    for x in map(json.loads, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "corrections.jsonl"))):
        a, f = cases[x["id"]], x["field"]
        if a.get(f, "left out") != x["was"]: sys.exit(f"{x['id']}: {f} is {a.get(f)}, and corrections.jsonl expects {x['was']}")
        if x["now"] == "left out": del a[f]
        else: a[f] = x["now"]
def once(sets):
    """Leaves a receipt out of gate and sealed when an earlier set has one with the same answers and at least 70% of the same words."""
    kept, bag = [], lambda c: collections.Counter(re.sub(r"\W", "", w["text"]).lower() for w in c["input"]["words"])
    for k in ("search", "gate", "sealed"):
        new = [(c, bag(c)) for c in sets[k]]
        new = [(c, b) for c, b in new if not any(c["answer"] == d["answer"] and sum((b & e).values()) >= 0.7 * sum((b | e).values()) for d, e in kept)]
        print(k, len(sets[k]) - len(new), "repeats left out"); sets[k] = [c for c, _ in new]; kept += new
def main(rows):
    sets, seen = {"search": [], "gate": [], "sealed": []}, set()
    for i, (split, g) in enumerate(rows):
        c = case(i, split, g)
        if not c or not c["answer"]: continue
        key = " ".join(sorted(w["text"] for w in c["input"]["words"]))
        if key in seen: continue
        seen.add(key); sets["sealed" if split != "train" else "gate" if i % 4 == 3 else "search"].append(c)
    correct(sets); once(sets)
    for k, v in sets.items(): open(k + ".jsonl", "w").write("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in v)); print(k, len(v))
if __name__ == "__main__":
    main(((r["split"], r["gt"]) for r in map(json.loads, open(sys.argv[1]))) if len(sys.argv) > 1 else download())
