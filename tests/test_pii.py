from gateway.pii import detect, luhn_valid, redact, verhoeff_check_digit, verhoeff_valid


def test_verhoeff_known_value():
    # standard worked example from the Verhoeff algorithm description
    assert verhoeff_check_digit("236") == "3"
    assert verhoeff_valid("2363")
    assert not verhoeff_valid("2364")


def test_luhn_known_cards():
    assert luhn_valid("4111111111111111")
    assert luhn_valid("5555555555554444")
    assert not luhn_valid("4111111111111112")


def _aadhaar(prefix="23456789012"):
    return prefix + verhoeff_check_digit(prefix)


def test_aadhaar_needs_valid_checksum():
    good = _aadhaar()
    bad = good[:-1] + str((int(good[-1]) + 1) % 10)
    assert [f.entity for f in detect(f"id {good[:4]} {good[4:8]} {good[8:]}")] == ["AADHAAR"]
    assert detect(f"order {bad}") == []


def test_aadhaar_after_hyphen_prefix():
    # regression: the first lookbehind refused any match preceded by "-"
    good = _aadhaar()
    assert [f.entity for f in detect(f"UID-{good}")] == ["AADHAAR"]


def test_card_needs_luhn():
    assert [f.entity for f in detect("card 4111 1111 1111 1111 exp 09/28")] == ["CARD"]
    assert detect("ref 4111111111111112") == []


def test_india_formats():
    text = ("PAN ABCPE1234F, IFSC HDFC0001234, call +91 98765 43210, "
            "upi ravi.k@okhdfcbank, mail ravi.k@example.com")
    assert sorted(f.entity for f in detect(text)) == ["EMAIL", "IFSC", "PAN", "PHONE_IN", "UPI"]


def test_email_is_not_counted_as_upi():
    assert [f.entity for f in detect("write to a.b@gmail.com")] == ["EMAIL"]


def test_redact_reuses_placeholder_for_same_value():
    out, found = redact("call 9876543210, again 9876543210, or 9123456780")
    assert out == "call <PHONE_IN_1>, again <PHONE_IN_1>, or <PHONE_IN_2>"
    assert len(found) == 3


def test_plain_numbers_left_alone():
    for t in ["Ticket 123456789012 is closed", "Total Rs 1,25,000", "build 20261218", "PANCAKE mix"]:
        # 123456789012 starts with 1, so it can never be an Aadhaar
        assert detect(t) == [], t
