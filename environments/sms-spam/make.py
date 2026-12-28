"""SMS Spam Collection (Almeida and Hidalgo, 2011; CC BY 4.0): https://archive.ics.uci.edu/dataset/228/sms+spam+collection
Repeated messages are dropped, then the rest are split at random. A message that differs only in its digits counts as a repeat."""
import io, json, random, re, urllib.request, zipfile
U = "https://archive.ics.uci.edu/static/public/228/sms+spam+collection.zip"
seen, rows = set(), []
for i, l in enumerate(zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(U, timeout=60).read())).read("SMSSpamCollection").decode().splitlines()):
    label, text = l.split("\t", 1); k = re.sub(r"\d+|\W+", " ", text.lower()).strip()
    if k and k not in seen: seen.add(k); rows.append({"id": f"sms-{i}", "input": {"text": text}, "answer": {"label": label}})
random.Random(1).shuffle(rows); n = len(rows)
for k, a, b in (("search", 0, .5), ("gate", .5, .7), ("sealed", .7, 1)):
    v = rows[int(n * a):int(n * b)]; open(k + ".jsonl", "w").write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in v)); print(k, len(v), sum(r["answer"]["label"] == "spam" for r in v))
