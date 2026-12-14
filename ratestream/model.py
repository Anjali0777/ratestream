"""Shared definitions: what a validation issue is, and what a lookup returns.

Every implementation (naive and streaming) is checked against these same
rules, so tests can compare them answer for answer.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass

NEGOTIATED_TYPES = frozenset({"negotiated", "derived", "fee schedule", "percentage", "per diem"})
BILLING_CLASSES = frozenset({"professional", "institutional", "both"})
TOP_LEVEL_REQUIRED = ("reporting_entity_name", "reporting_entity_type", "last_updated_on", "version", "in_network")
ITEM_REQUIRED = ("negotiation_arrangement", "name", "billing_code_type", "billing_code", "negotiated_rates")

# Issues that block certifying a file as true, accurate and complete.
ERRORS = frozenset(
    {
        "malformed_json",
        "missing_field",
        "dangling_reference",
        "bad_npi",
        "negative_rate",
        "bad_date",
        "unknown_type",
        "unknown_billing_class",
        "conflicting_rate",
    }
)
# Issues worth reporting that don't make the data wrong.
WARNINGS = frozenset({"duplicate_price", "unused_reference"})


@dataclass(frozen=True, order=True)
class Issue:
    kind: str
    where: str  # e.g. "in_network[12].negotiated_rates[3]"
    detail: str = ""

    @property
    def is_error(self) -> bool:
        return self.kind in ERRORS


# A price term as returned by lookups: (rate, type, billing class, service codes, expiration).
Price = tuple[float, str, str, tuple[str, ...], str]


def price_of(p: dict) -> Price:
    return (
        float(p["negotiated_rate"]),
        str(p["negotiated_type"]),
        str(p["billing_class"]),
        tuple(p.get("service_code") or ()),
        str(p["expiration_date"]),
    )


def valid_date(s) -> bool:
    if not isinstance(s, str) or len(s) != 10:
        return False
    try:
        _dt.date.fromisoformat(s)
        return True
    except ValueError:
        return False


def check_prices(prices: list, where: str, issues: list[Issue]) -> None:
    """Per-price checks plus duplicate/conflict detection within one negotiated rate."""
    seen: dict[tuple, float] = {}
    for j, p in enumerate(prices):
        w = f"{where}.negotiated_prices[{j}]"
        rate = p.get("negotiated_rate")
        if not isinstance(rate, (int, float)) or isinstance(rate, bool):
            issues.append(Issue("missing_field", w, "negotiated_rate"))
            continue
        if rate < 0:
            issues.append(Issue("negative_rate", w, str(rate)))
        if p.get("negotiated_type") not in NEGOTIATED_TYPES:
            issues.append(Issue("unknown_type", w, str(p.get("negotiated_type"))))
        if p.get("billing_class") not in BILLING_CLASSES:
            issues.append(Issue("unknown_billing_class", w, str(p.get("billing_class"))))
        if not valid_date(p.get("expiration_date")):
            issues.append(Issue("bad_date", w, str(p.get("expiration_date"))))
        terms = (
            p.get("negotiated_type"),
            p.get("billing_class"),
            tuple(p.get("service_code") or ()),
            p.get("expiration_date"),
        )
        if terms in seen:
            if seen[terms] == rate:
                issues.append(Issue("duplicate_price", w))
            else:
                issues.append(Issue("conflicting_rate", w, f"{seen[terms]} vs {rate}"))
        else:
            seen[terms] = rate
