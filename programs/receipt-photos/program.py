"""Read the subtotal, the tax and the total from a photo of an Indonesian receipt.

1. RapidOCR finds the pieces of text in the photo.
2. Pieces on the same printed line become one row: a label and an amount.
3. The label says what the amount is (subtotal, tax, service, total, cash, change ...).
4. Receipts repeat themselves: subtotal + tax = total, cash - change = total, the items add up.
   A value is accepted only when such a check agrees with it.
5. A photo that does not pass is read again, smaller and with more contrast.
"""
import difflib
import itertools
import re
from collections import namedtuple
from statistics import median

Piece = namedtuple("Piece", "x y height slope text")
Row = namedtuple("Row", "kind amount text")            # amount is None when the row has none that can be read

# ---------------------------------------------------------------- photo -> rows of text

_reader = None


def read_pieces(photo):
    """Every piece of text in the photo, given as pixels."""
    global _reader
    if _reader is None:
        from rapidocr import RapidOCR
        _reader = RapidOCR(params={"Global.log_level": "error"})
    found = _reader(photo)
    if found.boxes is None:
        return []
    return [to_piece(box, text) for box, text in zip(found.boxes.tolist(), found.txts)]


def to_piece(box, text):
    """box holds the corners: top left, top right, bottom right, bottom left."""
    x = sum(p[0] for p in box) / 4
    y = sum(p[1] for p in box) / 4
    height = (box[3][1] + box[2][1] - box[0][1] - box[1][1]) / 2
    width = box[1][0] - box[0][0]
    slope = (box[1][1] - box[0][1]) / width if width > 3 * height > 0 else None      # short pieces say little about it
    return Piece(x, y, height, slope, text)


def possible_slopes(pieces):
    """How far the printed lines may lean. Paper curls, so the label and its amount may lean differently."""
    middle = median([p.slope for p in pieces if p.slope is not None] or [0])
    return [middle] + [middle + d for d in (0.03, -0.03, 0.06, -0.06)] + [0]


def level(pieces, slope):
    return [p._replace(y=p.y - slope * p.x) for p in pieces]


def group(pieces):
    """Pieces at about the same height, left to right."""
    lines = []
    for piece in sorted(pieces, key=lambda p: p.y):
        if lines and piece.y - sum(p.y for p in lines[-1]) / len(lines[-1]) < 0.5 * piece.height:
            lines[-1].append(piece)
        else:
            lines.append([piece])
    return [sorted(line, key=lambda p: p.x) for line in lines]


# ---------------------------------------------------------------- one row -> its kind and its amount

# 12,000   12.000   1.234.000   12,000.00   12.000,00   Rp 12.000   12000   (4.200)   250-   0
AMOUNT = re.compile(r"(?<![\w.,])(?:rp\.?|idr)?\s*[.·:(\-]*(\d{1,3}(?:[.,:' ]\d{3})+|\d+)(?:[.,]\d{2})?[.)\-*]*$", re.I)
RATE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:%|[xz]\b)", re.I)       # "10 %", often read as "10z" or "10x"


def amount_at_end(text):
    """(amount, the text before it), or (None, text)."""
    match = AMOUNT.search(text)
    if not match or RATE.fullmatch(text.strip()):
        return None, text
    return int(re.sub(r"\D", "", match[1])), text[:match.start()]


# Checked from top to bottom, on the letters of the label only. The first match wins.
KINDS = [(kind, re.compile(pattern)) for kind, pattern in [
    ("other", r"^(TOTAL(ITEM|MENU|PCS)S?|ITEMS?|QTY|PCS|DISC(OUNT)?ITEM|AMOUNT)$|^DASARPENGENAAN"),
    ("subtotal", r"^(SUBT+O?T?[AO]?[LI1]?|(QTY|ITEMS?|PCS)?SUBTOTAL(RP)?|NETSALES?|HARGAJUAL|ITEMS?TOTAL|"
                 r"ITEMSAMOUNT|TOTALITEMAMOUNT)$"),
    ("adjust", r"^(TOTAL)?(DIS[CK]|MEMBERDIS|PROMO|VOUCHER|COUPON|KUPON)"),
    ("total", r"^(TAKEAWAY|FORHERE|DINEIN)TOTAL$"),
    ("tax", r"(TAX|PB[1I]|^PBL?$|PPN|^VAT|VAT$|PAJAK|^PRES|^FREST)"),
    ("adjust", r"^(SERV|SERY|SVC|SUC|SC$|SCHARGE|BIAYA|ROUND|PEMBULATAN|OTHERS?$|DELIVERY|TAKEAWAY)"),
    ("change", r"^(CHANGE([DT]|DUE|RP|IDR)?$|KEMBALI|CG$|SISABAYAR)"),
    ("paid", r"^(PAY)?(CASH|TUNAI|(DI)?BAYAR|PAYMENT|PAID|TENDERED|DEBI?T|DEBET|CARD|CREDIT|"
             r"KARTU|OVO|GOPAY|BCA|MANDIRI|VISA|FLAZZ|EDC|TCASH|EOC|"
             r"CUSTOMERPAID|CASHPAYMENT|TOTALBAYAR|TOTALPAID|NONTUNAI)"),
    ("total", r"^(GRAND)?(TOTAL|TOTALI|TOTAI|TOTL|TTL|TL|NETTO|JUMLAH|QTYAMOUNT|"
              r"(TOTAL)?(AMOUNT)?DUE|TOTAL(RP|RUPIAH|SALES|BELANJA|AMOUNT|QTY)|GRTOTAL|GRANDTOTAL|TOTALIDR)$"),
]]
# A label with a letter or two misread still counts as the word it is closest to.
WORDS = {"SUBTOTAL": "subtotal", "ITEMSTOTAL": "subtotal", "GRANDTOTAL": "total", "TOTAL": "total",
         "KEMBALI": "change", "KEMBALIAN": "change", "CHANGE": "change", "TUNAI": "paid", "TENDERED": "paid",
         "SERVICE": "adjust", "SERVICECHARGE": "adjust", "DISCOUNT": "adjust"}


def kind_of(label):
    words = re.sub(r"\bPB 1\b", "PB1", RATE.sub(" ", label.upper()))
    words = re.sub(r"(?<![A-Z])[\d.,]+(?![A-Z])", " ", words)          # numbers that stand alone
    letters = re.sub(r"[^A-Z1]", "", words.replace("0", "O"))
    letters = re.sub(r"(?<!PB)1", "", letters)          # a 1 only matters in PB1, the restaurant tax
    for kind, pattern in KINDS:
        if pattern.search(letters):
            return kind
    close = difflib.get_close_matches(letters, WORDS, 1, 0.8) if len(letters) >= 4 else []
    return WORDS[close[0]] if close else "other"


def split(line):
    """"Pay Cash 80,000   Change: 11,000" is two rows printed on one line."""
    parts = [[]]
    for piece in line:
        if parts[-1] and amount_at_end(parts[-1][-1].text)[0] is not None and kind_of(amount_at_end(piece.text)[1]) != "other":
            parts.append([])
        parts[-1].append(piece)
    return parts


def parse_row(line):
    """The last amount of the row is its value, and the text before it is the label."""
    text = " ".join(p.text for p in line)
    amount, label = amount_at_end(line[-1].text)
    if amount is None:
        return Row(kind_of(text), None, text)
    label = " ".join([p.text for p in line[:-1]] + [label])
    kind = kind_of(label)
    # "ITEMS:2   69,000" and "Total 7 item   366.000" print the sum of the items: a subtotal.
    if re.fullmatch(r"\W*(total\W*)?(\d+\W*)?ite\w*\W*(\d+\W*)?", label, re.I) and amount >= 100:
        kind = "subtotal"
    # "Total Qty 3" counts things. It is no price.
    if kind in ("subtotal", "total") and amount < 100:
        return Row(kind if amount == 0 else "other", None, text)
    return Row(kind, amount, text)


def parse(pieces):
    return [parse_row(part) for line in group(pieces) for part in split(line)]


# ---------------------------------------------------------------- rows -> the three values

def amounts(rows, kind):
    return [r.amount for r in rows if r.kind == kind and r.amount is not None]


def find_values(rows):
    """What the labels say: (subtotal, tax, total, rows of service, discount and rounding)."""
    subtotal = tax = total = None
    start = end = None
    for i, row in enumerate(rows):
        if row.kind == "subtotal" and row.amount is not None and subtotal is None:
            subtotal, start = row.amount, i
        elif row.kind == "tax" and row.amount is not None and (tax is None or tax == 0):
            tax = row.amount
        elif row.kind == "total" and row.amount is not None:
            # "TOTAL, TAX, GRAND TOTAL": the first of the two totals is the subtotal, even if the second cannot be read.
            taxes = [r for r in rows[i + 1:] if r.kind == "tax"]
            again = any(r.kind == "total" for r in rows[i + 1:])
            if subtotal is None and tax is None and taxes and (again or tax_is_ten_percent(row.amount, taxes[0].amount or 0, [])):
                subtotal, start = row.amount, i
            else:
                total, end = row.amount, i
    extras = [r.amount for r in rows[(start or 0) + 1:end] if r.kind == "adjust" and r.amount] if start is not None else []
    return subtotal, tax, total, extras


def adds_up(subtotal, tax, total, extras):
    """subtotal + tax + service - discount = total, where each extra may be added, taken off or already counted."""
    return any(subtotal + tax + sum(s * e for s, e in zip(signs, extras)) == total
               for signs in itertools.product((0, 1, -1), repeat=min(len(extras), 4)))


def rounded(subtotal, tax, total, extras):
    """The total is the sum rounded to a full hundred, with no row for the rounding."""
    return total % 100 == 0 and abs(subtotal + tax + sum(extras) - total) < 100


def tax_is_ten_percent(subtotal, tax, extras):
    """The restaurant tax is 10 % of the subtotal, after service or discount where there is one."""
    bases = [subtotal] + [subtotal + s * e for e in extras for s in (1, -1)]
    return tax > 0 and any(abs(base / 10 - tax) < 1 for base in bases)


def paid_exactly(rows, total):
    """The payment says the same: cash - change = total, or a card was charged the total."""
    paid, change = amounts(rows, "paid"), amounts(rows, "change")
    return total in paid or any(p - c == total for p in paid for c in change)


def items_add_up_to(rows, value):
    """The amounts above the first summary row add up to the value."""
    items = list(itertools.takewhile(lambda r: r.kind not in ("subtotal", "total", "tax"), rows))
    return value > 0 and sum(amounts(items, "other")) == value


def fill_gaps(rows, subtotal, tax, total, extras):
    """Find the one value whose label could not be read: a row prints exactly the amount that the other two ask for."""
    unread = {r.amount for r in rows if r.kind == "other"}
    if min(v for v in (subtotal, tax, total) if v is not None) <= 0:
        return subtotal, tax, total
    # Service and discount count as printed, or not at all where they are already in the subtotal.
    shifts = {sum(e * s for e, s in zip(extras, signs)) for signs in itertools.product((1, 0, -1), repeat=min(len(extras), 4))}
    found = set()
    for shift in shifts:
        if subtotal is None:
            new = total - tax - shift
            whole = (new, tax, total)
        elif tax is None:
            new = total - subtotal - shift
            whole = (subtotal, new, total)
        else:
            new = subtotal + tax + shift
            whole = (subtotal, tax, new)
            unread |= set(amounts(rows, "paid"))
        if new in unread and tax_is_ten_percent(whole[0], whole[1], extras):
            found.add(whole)
    return found.pop() if len(found) == 1 else (subtotal, tax, total)


def decide(rows):
    subtotal, tax, total, extras = find_values(rows)
    kinds = {r.kind for r in rows}
    if total is None and "total" in kinds and not tax and subtotal and paid_exactly(rows, subtotal):
        total = subtotal                    # the word Total is there, its amount is not, and the payment gives it
    if [subtotal, tax, total].count(None) == 1:
        subtotal, tax, total = fill_gaps(rows, subtotal, tax, total, extras)

    both = None not in (subtotal, total)
    same = both and subtotal == total       # no tax, or a tax that is already in the prices
    # A tax that is already in the prices is 1/11 of the total. It is printed but not added.
    included = bool(tax and total) and (subtotal is None or abs(subtotal - total) < 100) and abs(total / 11 - tax) < 1
    added = 0 if included else tax or 0
    sums = both and adds_up(subtotal, added, total, extras)
    ten = bool(subtotal and tax) and tax_is_ten_percent(subtotal, tax, extras)
    sure_total = total is not None and (sums or same or ten and rounded(subtotal, tax, total, extras)
                                        or paid_exactly(rows, total) or items_add_up_to(rows, total))

    if subtotal is not None:
        sure_subtotal = sums or same or ten or items_add_up_to(rows, subtotal)
    else:                                   # null: nothing on the receipt looks like a subtotal
        sure_subtotal = sure_total and not kinds & {"subtotal", "tax"} and not hidden_tax(rows, total)
    if tax is not None:
        sure_tax = ten or included or sums
    else:                                   # null: no word for tax, and nothing left over for one
        nothing_left = subtotal is None or sums or sure_total and total <= subtotal
        sure_tax = sure_total and "tax" not in kinds and nothing_left and not hidden_tax(rows, total)
    if tax is not None and total is not None and not tax < total:
        sure_total = False
    return {"subtotal": {"value": subtotal, "accept": sure_subtotal},
            "tax": {"value": tax, "accept": sure_tax},
            "total": {"value": total, "accept": sure_total}}


def hidden_tax(rows, total):
    """Two rows with no readable label that look like a subtotal and its tax of 10 %."""
    unread = amounts(rows, "other")
    return any(a + b == total and abs(a / 10 - b) < 1 for a, b in zip(unread, unread[1:]))


def best_decision(pieces):
    """Line the pieces up in a few ways and keep the one that the arithmetic supports most."""
    decisions = [decide(parse(level(pieces, slope))) for slope in possible_slopes(pieces)]
    return max(decisions, key=accepted)


def accepted(decision):
    return sum(field["accept"] for field in decision.values())


def readings(path):
    """The photo as it is, then smaller, then with its contrast evened out. Each reading makes different mistakes."""
    import cv2
    photo = cv2.imread(path)
    yield read_pieces(photo)
    for size in (0.7, 0.5):
        yield read_pieces(cv2.resize(photo, None, fx=size, fy=size, interpolation=cv2.INTER_AREA))
    grey = cv2.createCLAHE(3, (8, 8)).apply(cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY))
    yield read_pieces(cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR))


def cross_check(decision, decisions):
    """Withdraw from a decision what another reading of the same photo speaks against."""
    def holds(name, field):
        others = [d[name] for d in decisions]
        if field["value"] is not None:
            return all(o["value"] == field["value"] for o in others if o["accept"])
        # One reading that saw a value is enough doubt, and so is a subtotal that differs from the total.
        gap = name == "tax" and any(d["subtotal"]["value"] not in (None, decision["total"]["value"]) for d in decisions)
        return not gap and all(o["value"] is None for o in others)
    return {name: {"value": field["value"], "accept": field["accept"] and holds(name, field)} for name, field in decision.items()}


def run(input):
    decisions = []
    for pieces in readings(input["photo"]):
        decisions.append(best_decision(pieces))
        best = max((cross_check(d, decisions) for d in decisions), key=accepted)
        if accepted(best) == 3:
            break
    return best
