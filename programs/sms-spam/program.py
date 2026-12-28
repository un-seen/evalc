"""Decide whether a text message is spam or ham (a message from a person).

A logistic regression over words, word pairs, pieces of words and a few signs of
bulk messaging. fit.py learns the weights from labelled messages and writes them to
weights.json. Messages with a middling score are held for a person.
"""
import json
import math
import os
import re

WEIGHTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weights.json")

# Every number is replaced by its kind, so that the model learns "a premium-rate
# number" and not one particular number. The order matters: first match wins.
NUMBER_KINDS = [
    ("EMAIL", r"\b[\w.]+@[\w-]+\.[\w.]+\b"),
    ("URL", r"(?:https?://|www\.)\S+|\b[\w-]+\.(?:com|co\.uk|net|org|biz|tv|info)\b\S*"),
    ("MONEY", r"(?:£|\$|€|#(?=\d{3}))\s?\d[\d,.]*k?|\b\d+(?:\.\d+)?\s?(?:pounds?|gbp|dollars?)\b"),
    ("PENCE", r"\b\d+(?:\.\d+)?\s?p(?:pm|pw|/?\s?(?:min|msg|txt|text|sms|per|day|week|wk|tone|call)\w*)?\b"),
    ("PREMIUMPHONE", r"\b0?(?:9\d|87|84)\d(?:[\s-]?\d){6,8}"),  # UK 09, 087 and 084 numbers
    ("FREEPHONE", r"\b0?80\d(?:[\s-]?\d){6,8}"),
    ("PHONE", r"\+?\b\d(?:[\s-]?\d){8,13}"),
    ("ADULTSONLY", r"\b1[68]\s?(?:\+|yrs?\b)|\bage\s?1[68]\b"),
    ("SHORTCODE", r"\b[4-8]\d{4}\b"),  # the 5 digit numbers that companies text from
    ("POSTCODE", r"\b[a-z]{1,2}\d{1,2}[a-z]?\s?\d[a-z]{2}\b"),
    ("NUMBER", r"\d+"),
]
NUMBER_PATTERN = re.compile("|".join(f"(?P<{k}>{p})" for k, p in NUMBER_KINDS), re.I)
# "Reply YES", "txt WIN to 80000", "send STOP": a machine reads the answer.
KEYWORD_REPLY = re.compile(r"\b(?i:reply|txt|text|send)\s+(?i:with\s+|the word\s+)?[\"']?[A-Z]{2,}\d*\b"
                           r"|\b(?i:reply|txt|text|send)\s[^.!?]{1,40}\bto\s+[4-8]\d{4}\b")
TOKEN = re.compile(r"<[A-Z]+>|[a-z]+(?:'[a-z]+)?|[£$€!?*]|\.\.+")

# Numbers, prices and links that are common in spam and rare between people. A message
# that has one is never accepted as ham, however friendly it sounds.
BUSINESS = {"<URL>", "<MONEY>", "<PENCE>", "<PREMIUMPHONE>", "<FREEPHONE>", "<PHONE>",
            "<SHORTCODE>", "<ADULTSONLY>"}

SHORT = 140  # see features()
SCALE = 3    # weight of the words against the measures of the whole message


def tokens(text):
    """Lower-case words, some punctuation, and <KIND> in place of each number or link."""
    parts, end = [], 0
    for m in NUMBER_PATTERN.finditer(text):
        parts += [text[end:m.start()].lower(), f" <{m.lastgroup}> "]
        end = m.end()
    return TOKEN.findall("".join(parts) + text[end:].lower())


def features(text):
    """The set of features present in a message, each with its size."""
    words = tokens(text)
    found = {"word " + w for w in words}
    found |= {f"pair {a} {b}" for a, b in zip(words, words[1:])}
    for w in words:
        if w[0].isalpha():
            padded = f"_{w}_"
            found |= {"piece " + padded[i:i + 4] for i in range(len(padded) - 3)}
    # Shrink long messages, so that they do not score high only by being long. Below
    # SHORT features nothing is scaled up: a few words are weak evidence.
    size = 1 / math.sqrt(max(len(found), SHORT))
    row = dict.fromkeys(found, SCALE * size)

    letters = [c for c in text if c.isalpha()]
    row["share of capitals"] = sum(c.isupper() for c in letters) / (len(letters) or 1)
    row["share of digits"] = 5 * sum(c.isdigit() for c in text) / (len(text) or 1)
    row["length"] = min(len(text), 160) / 160  # one text message holds 160 characters
    row["asks for a keyword"] = float(bool(KEYWORD_REPLY.search(text)))
    row["kinds of number"] = len({w for w in words if w[0] == "<"} - {"<NUMBER>"}) / 3
    return row


def spam_probability(text, model):
    """The model's estimate, from 0 to 1, that the message is spam."""
    weights = model["weights"]
    score = model["bias"] + sum(weights.get(f, 0) * x for f, x in features(text).items())
    return 1 / (1 + math.exp(-max(-30, min(30, score))))


def decide(text, model):
    """Accept only outside the band where messages of both kinds are found."""
    p = spam_probability(text, model)
    if p >= 0.5:
        return {"value": "spam", "accept": p >= model["spam_above"]}
    return {"value": "ham", "accept": p <= model["ham_below"] and not BUSINESS.intersection(tokens(text))}


_model = None


def run(input):
    global _model
    if _model is None:
        with open(WEIGHTS, encoding="utf-8") as f:
            _model = json.load(f)
    return {"label": decide(input["text"], _model)}
