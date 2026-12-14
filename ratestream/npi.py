"""National Provider Identifier check digits.

An NPI is 10 digits; the last is a Luhn check digit computed over the first
nine with the health-industry prefix 80840 in front (CMS NPI standard).
"""


def _luhn_sum(digits: str) -> int:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2 == 0:  # rightmost digit of the payload is doubled
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total


def check_digit(first9: str) -> int:
    return (10 - _luhn_sum("80840" + first9) % 10) % 10


def is_valid(npi: int) -> bool:
    s = str(npi)
    return len(s) == 10 and s[0] in "12" and check_digit(s[:9]) == ord(s[9]) - 48


def make(first9: int) -> int:
    s = f"{first9:09d}"
    return int(s + str(check_digit(s)))
