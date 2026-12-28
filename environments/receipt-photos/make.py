"""The receipts environment again, from the photos. CORD v2 (Park et al., 2019, NAVER Clova; CC BY 4.0): https://huggingface.co/datasets/naver-clova-ix/cord-v2
Needs: pip install pyarrow pillow. Downloads 1.4 GB and writes about 100 MB to photos/, which is not in the repository.

  python make.py            downloads the four files it needs, then makes the photos
  python make.py FOLDER     uses the files already in FOLDER

The answers and the split are those of ../receipts. search and gate use the first 400 training photos; sealed is all of validation and test.
Photos are made at most 1600 pixels on the longer side and saved as JPEG, without the metadata they came with."""
import io, json, os, sys, tempfile, urllib.request
B = "https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/main/data/"
FILES = [("train", 0, "train-00000-of-00004-b4aaeceff1d90ecb"), ("train", 200, "train-00001-of-00004-7dbbe248962764c5"),
         ("validation", 800, "validation-00000-of-00001-cc3c5779fe22e8ca"), ("test", 900, "test-00000-of-00001-9c204eb3f4e11791")]
def main(folder):
    import pyarrow.parquet as pq
    from PIL import Image, ImageOps
    where = {}
    for k in ("search", "gate", "sealed"):
        for l in open(f"../receipts/{k}.jsonl"): c = json.loads(l); where[c["id"]] = (k, c["answer"])
        os.makedirs(f"photos/{k}", exist_ok=True)
    out = {"search": [], "gate": [], "sealed": []}
    for split, first, name in FILES:
        path = os.path.join(folder, name + ".parquet")
        if not os.path.exists(path): print("downloading", name); urllib.request.urlretrieve(B + name + ".parquet", path)
        i = first
        for batch in pq.ParquetFile(path).iter_batches(batch_size=20, columns=["image"]):
            for x in batch["image"].to_pylist():
                k, answer = where.get(f"{split}-{i}", (None, None))
                if k:
                    im = ImageOps.exif_transpose(Image.open(io.BytesIO(x["bytes"]))).convert("RGB"); im.thumbnail((1600, 1600)); f = f"photos/{k}/{split}-{i}.jpg"
                    im.save(f, quality=85); out[k].append({"id": f"{split}-{i}", "input": {"photo": {"file": f}}, "answer": answer})
                i += 1
        print(name, "ended at row", i)
    for k, v in out.items(): open(k + ".jsonl", "w").write("".join(json.dumps(c) + "\n" for c in v)); print(k, len(v))
if __name__ == "__main__":
    if len(sys.argv) > 1: main(sys.argv[1])
    else:
        with tempfile.TemporaryDirectory() as d: main(d)
