"""Read the subtotal, the tax and the total from the words of an Indonesian receipt.

1. Words are grouped into printed lines, after undoing the tilt of the photo.
2. Each line gets a kind from its label (subtotal, tax, total, cash, ...) and an amount.
3. The three values are read from the labelled lines.
4. A value is accepted when its label is clear and the receipt's own arithmetic agrees.
"""
import re
from statistics import median

# ---------------------------------------------------------------- amounts

GROUPED = re.compile(r"(\d{1,3}(?:[.,]\d{3})+)(?:[.,](\d{1,2}))?")  # 36.000   8.500,00   226,500.00
PLAIN = re.compile(r"(\d+)(?:[.,](\d{2}))?")                        # 25000    500.00     0


def amount(text):
    """The rupiah amount a word holds, or None. Percentages, counts like x2 and prices like @500 are not amounts."""
    t = re.sub(r"^(rp|idr)[.:]*\s*", "", text.strip().lower())
    negative = t.startswith(("-", "(-")) or t.endswith("-") or re.fullmatch(r"\(.*\d.*\)", t) is not None
    t = t.strip(" -()[]:;=.,*'\"")
    m = GROUPED.fullmatch(t) or PLAIN.fullmatch(t)
    if not m or len(re.sub(r"\D", "", m[1])) > 9: return None
    value = int(re.sub(r"\D", "", m[1]))
    cents = int(m[2]) if m[2] else 0
    if cents: value += cents / 10 ** len(m[2])
    return -value if negative else value


def join_split_numbers(words):
    """Rejoin an amount that was read as two words: '36.' '000' or '36' ',000'."""
    out = []
    for w in words:
        if out:
            a, b = out[-1]["text"], w["text"]
            near = w["box"][0] - out[-1]["box"][2] < 1.2 * (w["box"][3] - w["box"][1])
            if near and (re.fullmatch(r"(rp\.?)?[\d.,]*\d[.,]", a.lower()) and re.fullmatch(r"\d{3}([.,]\d+)*", b)
                         or re.search(r"\d$", a) and re.fullmatch(r"[.,]\d{3}([.,]\d+)*", b)):
                out[-1] = {"text": a + b, "box": out[-1]["box"][:2] + w["box"][2:]}
                continue
        out.append(w)
    return out


# ---------------------------------------------------------------- lines

def tilt(words, height):
    """The slope of the printed lines: the one that stacks the words into the fewest, fullest rows."""
    def fullness(slope):
        bins = {}
        for w in words:
            x0, y0, x1, y1 = w["box"]
            place = ((y0 + y1) / 2 - slope * (x0 + x1) / 2) / (height / 2)
            low = int(place // 1)
            bins[low] = bins.get(low, 0) + 1 - (place - low)
            bins[low + 1] = bins.get(low + 1, 0) + place - low
        return sum(n * n for n in bins.values())
    slopes = [i / 200 for i in range(-50, 51)]
    return max(slopes, key=lambda s: (fullness(s) * (1 - abs(s) / 5), -abs(s)))


def read_lines(words):
    """The printed lines from top to bottom, each as its words from left to right."""
    words = [w for w in words if w["text"].strip()]
    if not words: return []
    height = median(w["box"][3] - w["box"][1] for w in words) or 1
    slope = tilt(words, height)
    level = lambda w: (w["box"][1] + w["box"][3]) / 2 - slope * (w["box"][0] + w["box"][2]) / 2
    rows = []
    for w in sorted(words, key=level):
        if rows and level(w) - median(map(level, rows[-1])) < 0.5 * height: rows[-1].append(w)
        else: rows.append([w])
    return [join_split_numbers(sorted(r, key=lambda w: w["box"][0])) for r in rows]


# ---------------------------------------------------------------- labels

# The first pattern that matches names the line, so the order matters. Some odd spellings are common misreadings.
# "items" counts the items, often with their sum. "base" is the amount the tax is taken on, which repeats another.
KINDS = [(kind, re.compile(pattern)) for kind, pattern in [
    ("subtotal", r"\bs?ub ?-?\.? ?t(ot|t|l)|\bsubt|net sales|harga jual|net total|^ta1\b|^st\b"),
    ("total", r"total ?\(qty"),
    ("items", r"^\W*items?\b\W*\d+\b|items? total|total ?(item|menu|pcs)|total \d+ items?|jumlah item"),
    ("count", r"total ?(qty|quantity)|\bqty\b(?!.*(total|amount))"),
    ("discount", r"\bdis[ck]|diskon|potongan|voucher|coupon|hemat|promo"),
    ("rounding", r"round|pembulatan"),
    ("base", r"\bdpp\b|taxable|dasar pengenaan"),
    ("service", r"\bserv|\bsv[co]\b|\bsc\b|\bsrv|\bs\.? ?charge|biaya"),
    ("tax", r"\btax|\bp[bp][ -]?[1lin]\b|\bppn|\bvat\b|pajak|\bp\.? ?rest|\bf\.? ?rest|\bpjk|\bphr\b|\bgst\b"
            r"|\btx\d?\b|\bpairk|\bppd\b|\bincl\b.*%"),
    ("change", r"change|kembali|\bcg\b|chance"),
    ("total", r"grand ?-?total|\btotal|\btl\b|\bdue?\b|\bamount\b|\bnetto\b|\bjumlah\b|\btotl|\botal|\btatal|\btt\b"),
    ("paid", r"cash|tunai|debit|debet|card|\bbca\b|bayar|payment|\bpaid\b|tender|visa|master|gopay|go-pay|\bovo\b|mandiri"
             r"|\bedc\b|flazz|\bbni\b|\bbri\b|credit|kredit"),
]]
NEED_AMOUNT = ("subtotal", "tax", "total", "service", "rounding", "discount")


class Line:
    def __init__(self, words):
        self.text = " ".join(w["text"] for w in words).lower()
        self.kind = next((kind for kind, pattern in KINDS if pattern.search(self.text)), None)
        self.value = None  # the last amount on the line: the column of line totals is the rightmost
        for w in words:
            a = amount(w["text"])
            # "Subtotal 4 pcs", "12 Total": a bare small number beside a label is a count.
            count = a and 0 < a < 100 and w["text"].strip().isdigit() and self.kind not in (None, "rounding", "discount", "change")
            if a is not None and not count: self.value = a
        self.needs_amount = self.kind in NEED_AMOUNT and self.value is None
        only_figures = re.fullmatch(r"([\d.,]+ ?%)?\W*((rp|idr)\W*)?[\d.,]+\W*", self.text)
        self.lone_amount = self.kind is None and self.value is not None and bool(only_figures)


def match_labels(lines, amount_above):
    """Give each label its amount, as (kind, value, text) entries.

    On a curled receipt a label and its amount fall on different lines, and the shift can run through
    several lines. So from a label without an amount, labels and amounts are collected until there are as
    many of one as of the other, and matched in printed order. With amount_above, an amount standing alone
    just above a label without one belongs to that label.
    """
    entries, i = [], 0
    while i < len(lines):
        line, below = lines[i], lines[i + 1] if i + 1 < len(lines) else None
        if amount_above and line.lone_amount and below and below.needs_amount:
            entries.append((below.kind, line.value, below.text))
            i += 2
            continue
        if line.needs_amount and line.kind in ("tax", "discount") and below and below.text.startswith("amount") and below.value is not None:
            # "PB1 10%" followed by "Amount 818": the second line holds the tax.
            entries.append((line.kind, below.value, line.text))
            i += 2
            continue
        if line.needs_amount:
            labels, amounts = [], []
            for j in range(i, min(i + 8, len(lines))):
                if lines[j].kind not in (None, "count", "items"): labels.append(lines[j])
                if lines[j].value is not None: amounts.append(lines[j].value)
                if len(labels) == len(amounts): break
            if len(labels) == len(amounts):
                entries += [(label.kind, a, label.text) for label, a in zip(labels, amounts)]
                i = j + 1
                continue
        entries.append((line.kind, line.value, line.text))
        i += 1
    return entries


# ---------------------------------------------------------------- the three values

def close(a, b, slack=2): return a is not None and b is not None and abs(a - b) <= slack


def resolve(entries):
    """Read the three values from the labelled amounts, and name the checks they pass."""
    entries = [e for e in entries if e[1] is not None]
    found = lambda kind: [v for k, v, _ in entries if k == kind]
    discounts, rounding = [abs(v) for v in found("discount")], [v for v in found("rounding") if abs(v) < 1000]
    service, paid, change = sum(found("service")), found("paid"), found("change")

    def adds_up(subtotal, tax, total):
        """Does subtotal + service + tax - discount + rounding make the total? Any of the middle ones may be
        printed for information only, so the sum is tried with and without them."""
        if subtotal is None or total is None: return False
        return any(close(subtotal + s + (tax or 0) - d + r, total)
                   for s in {0, service} for d in {0, sum(discounts), *discounts} for r in {0, *rounding})

    totals = [(v, text) for k, v, text in entries if k == "total" and v >= 100]
    grand = [v for v, text in totals if "grand" in text] or [v for v, _ in totals]
    total = grand[-1] if grand else None
    tax = (found("tax") or [None])[-1]

    # "Items total" is printed above the discount and "Subtotal" below it: the first is the one wanted.
    subtotals = [v for k, v, text in entries if k == "items" and v >= 100 and re.match(r"items? total\b", text)]
    subtotals = subtotals or [v for v in found("subtotal") if v >= 100] or [v for v in found("items") if v >= 1000]
    if not subtotals and tax is not None:
        # "Total" above the tax and "Grand total" below it: the first one is the subtotal.
        subtotals = [v for v, _ in totals[:-1] if v < total]
    # A receipt can print several subtotals, one for food and one for drinks: take the one that leads to the total.
    subtotal = next((s for s in subtotals if adds_up(s, tax, total)), subtotals[0] if subtotals else None)

    if total is None:
        # Some shops print a subtotal and then "Paid", which is the total.
        total = next((v for k, v, text in entries if k == "paid" and v and text.startswith("paid")), None)
    if total is None and subtotal is not None and tax is not None:
        # The total's own label is unreadable: take a printed amount that the sum confirms.
        total = next((v for _, v, _ in reversed(entries) if v > subtotal and adds_up(subtotal, tax, v)), None)

    proof = set()
    if adds_up(subtotal, tax, total): proof.add("sum")
    if any(close(p, total, 0) or any(close(p - abs(c), total) for c in change) for p in paid): proof.add("paid")
    if close(total, subtotal, 0): proof.add("same")
    if tax:  # 10% of what was bought, or already inside the total
        base = subtotal or 0
        if any(b and close(tax, b * 0.1, 3) for b in (base, base + service, base - sum(discounts))): proof.add("rate")
        if close(tax, (total or 0) / 11, 3): proof.add("rate")
    # Do the prices printed above the first sum add up to it?
    first = next((i for i, e in enumerate(entries) if e[0] in ("subtotal", "items", "total")), 0)
    prices = sum(v for k, v, _ in entries[:first] if k in (None, "discount"))
    if first and close(prices, total if subtotal is None else subtotal): proof.add("items")
    return subtotal, tax, total, proof


def run(input):
    lines = [Line(row) for row in read_lines(input["words"])]
    # Read it with and without amounts printed above their labels, and keep the reading that proves more.
    readings = [resolve(match_labels(lines, above)) for above in (True, False)]
    subtotal, tax, total, proof = max(readings, key=lambda r: len(r[3]))
    kinds = {line.kind for line in lines}

    total_ok = total is not None and bool(proof)
    if subtotal is not None: subtotal_ok = total_ok and bool(proof & {"sum", "same", "items"})
    else: subtotal_ok = total_ok and not kinds & {"subtotal", "tax"}  # none printed: no line may look like one
    if tax is not None: tax_ok = bool(proof & {"sum", "rate"})
    else: tax_ok = total_ok and "tax" not in kinds and (subtotal is None or "sum" in proof)  # and no gap left to explain

    whole = lambda v: None if v is None else int(v)  # the cents are dropped
    return {"subtotal": {"value": whole(subtotal), "accept": subtotal_ok},
            "tax": {"value": whole(tax), "accept": tax_ok},
            "total": {"value": whole(total), "accept": total_ok}}
