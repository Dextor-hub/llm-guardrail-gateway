"""Writes evals/pii.jsonl: synthetic sentences with known PII spans.

All numbers are generated (seeded) and pass or fail checksums on purpose.
None of them belong to real people. Each case lists the values a correct
redactor must remove; "negative" cases contain look-alikes that must stay.
"""
import json
import random
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gateway.pii import luhn_valid, verhoeff_check_digit, verhoeff_valid  # noqa: E402

rng = random.Random(2026)


def aadhaar(sep=" "):
    base = str(rng.randint(2, 9)) + "".join(rng.choice(string.digits) for _ in range(10))
    d = base + verhoeff_check_digit(base)
    return sep.join([d[:4], d[4:8], d[8:]]) if sep is not None else d


def bad_aadhaar():
    while True:
        d = str(rng.randint(2, 9)) + "".join(rng.choice(string.digits) for _ in range(11))
        if not verhoeff_valid(d):
            return f"{d[:4]} {d[4:8]} {d[8:]}"


def card(prefix="4", n=16, sep=" "):
    body = prefix + "".join(rng.choice(string.digits) for _ in range(n - len(prefix) - 1))
    for c in string.digits:
        if luhn_valid(body + c):
            d = body + c
            break
    if sep is None:
        return d
    return sep.join(d[i:i + 4] for i in range(0, len(d), 4))


def bad_card():
    while True:
        d = "4" + "".join(rng.choice(string.digits) for _ in range(15))
        if not luhn_valid(d):
            return d


def pan():
    L = string.ascii_uppercase
    return "".join(rng.choice(L) for _ in range(3)) + rng.choice("PCHFT") + rng.choice(L) + \
        "".join(rng.choice(string.digits) for _ in range(4)) + rng.choice(L)


def phone(style):
    num = str(rng.randint(6, 9)) + "".join(rng.choice(string.digits) for _ in range(9))
    return {"plain": num, "plus": "+91 " + num, "plus_dash": "+91-" + num[:5] + "-" + num[5:],
            "zero": "0" + num, "spaced": num[:5] + " " + num[5:]}[style]


def ifsc():
    bank = rng.choice(["SBIN", "HDFC", "ICIC", "UTIB", "KKBK", "PUNB", "BARB"])
    return bank + "0" + "".join(rng.choice(string.ascii_uppercase + string.digits) for _ in range(6))


def upi():
    name = rng.choice(["ravi.k", "priya123", "anil_m", "shop.kirana", "neha.s99", "9876501234"])
    return name + "@" + rng.choice(["okhdfcbank", "oksbi", "ybl", "paytm", "axl", "ibl"])


def email():
    return rng.choice(["meera.iyer", "rahul_dev", "a.sharma", "contact", "kiran.p"]) + "@" + \
        rng.choice(["gmail.com", "yahoo.co.in", "example.org", "corp.example.in"])


def cases():
    out = []

    def add(text, ents):
        out.append({"text": text, "entities": [{"type": t, "value": v} for t, v in ents]})

    for _ in range(6):
        a = aadhaar(rng.choice([" ", "-", ""]))
        add(f"Customer Aadhaar is {a}, please verify.", [("AADHAAR", a)])
    for _ in range(5):
        p = pan()
        add(f"PAN: {p}. Name matches the form.", [("PAN", p)])
    for style in ["plain", "plus", "plus_dash", "zero", "spaced", "plain"]:
        ph = phone(style)
        add(f"Call me on {ph} after 6pm.", [("PHONE_IN", ph)])
    for _ in range(5):
        u = upi()
        add(f"Send the refund to my UPI {u} please.", [("UPI", u)])
    for _ in range(5):
        i = ifsc()
        add(f"Bank branch IFSC {i}, savings account.", [("IFSC", i)])
    for _ in range(5):
        e = email()
        add(f"Reply to {e} with the statement.", [("EMAIL", e)])
    for pre, n in [("4", 16), ("5", 16), ("37", 15), ("6", 16), ("4", 16)]:
        c = card(pre, n, rng.choice([" ", "-", None]))
        add(f"Card number {c} expiry 09/28.", [("CARD", c)])
    # mixed, several entities in one message
    for _ in range(6):
        a, p, ph, e, u = aadhaar(), pan(), phone("plus"), email(), upi()
        add(f"KYC update: name Sunita Rao, Aadhaar {a}, PAN {p}, mobile {ph}, email {e}, UPI {u}.",
            [("AADHAAR", a), ("PAN", p), ("PHONE_IN", ph), ("EMAIL", e), ("UPI", u)])
    for _ in range(3):
        c, i = card(), ifsc()
        add(f"Chargeback on {c}; refund to account at IFSC {i}.", [("CARD", c), ("IFSC", i)])
    # Hinglish phrasing
    a, ph = aadhaar(), phone("plain")
    add(f"Mera aadhaar {a} hai aur number {ph} pe call karo.", [("AADHAAR", a), ("PHONE_IN", ph)])
    # negatives: look-alikes that must NOT be redacted
    negatives = [
        f"Order id {bad_aadhaar()} is delayed.",
        f"Reference number {bad_card()} was generated.",
        "The invoice total is Rs 1,25,000 for 12 units.",
        "Meeting on 2026-12-18 at 10:30 in room 4.",
        "Our PANCAKE recipe needs 200 grams of flour.",
        "Ticket 123456789012 is closed.",
        "Use the endpoint at api.example.com/v1/status for health checks.",
        "Version 4.11.1 fixed the bug in build 20261218.",
        "Call 1800 123 4567 for the toll free helpline.",
        f"Batch id {bad_aadhaar()} processed at 5pm.",
    ]
    for n in negatives:
        add(n, [])
    # Hard cases: formats people really type that a strict regex may miss.
    # Kept in a separate bucket so the headline recall is not hiding them.
    hard = []
    a = aadhaar(None)
    hard.append((f"aadhaar no. {a[:4]}.{a[4:8]}.{a[8:]} pls update", [("AADHAAR", f"{a[:4]}.{a[4:8]}.{a[8:]}")]))
    p = pan().lower()
    hard.append((f"my pan is {p}", [("PAN", p)]))
    hard.append(("write to meera dot iyer at gmail dot com", [("EMAIL", "meera dot iyer at gmail dot com")]))
    ph = phone("plain")
    hard.append((f"(+91) {ph[:3]}-{ph[3:6]}-{ph[6:]} is my whatsapp", [("PHONE_IN", f"{ph[:3]}-{ph[3:6]}-{ph[6:]}")]))
    u = upi().upper()
    hard.append((f"UPI ID: {u}", [("UPI", u)]))
    c = card(sep=None)
    hard.append((f"card {c[:4]} {c[4:10]} {c[10:]} declined", [("CARD", f"{c[:4]} {c[4:10]} {c[10:]}")]))
    ph = phone("plain")
    hard.append((f"mob:{ph}", [("PHONE_IN", ph)]))
    a = aadhaar(" ")
    hard.append((f"UID-{a}", [("AADHAAR", a)]))
    for text, ents in hard:
        add(text, ents)
        out[-1]["hard"] = True
    return out


def main():
    path = Path(__file__).resolve().parent.parent / "evals" / "pii.jsonl"
    rows = cases()
    with open(path, "w", encoding="utf-8") as f:
        for i, r in enumerate(rows, 1):
            f.write(json.dumps({"id": f"pii{i:02d}", **r}, ensure_ascii=False) + "\n")
    print(f"wrote {len(rows)} cases, {sum(len(r['entities']) for r in rows)} entities")


if __name__ == "__main__":
    main()
