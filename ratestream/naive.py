"""Baselines: load the whole file with json.load, then answer from Python objects.

NaiveScan
    json.load, then every lookup walks every in_network element.
    Memory: the whole document as Python objects (several times the file).
    Lookup: O(total negotiated rates).

NaiveDict
    json.load, then build {(npi, billing_code): set of prices}.
    Lookup is a dict hit, but the dict multiplies the inline-repetition
    problem: every NPI in every group gets its own entry per code.

validate_document runs the shared rules over a loaded document. It is the
reference the streaming validator is tested against.
"""

from __future__ import annotations

import json
from collections import defaultdict

from . import npi as npimod
from .model import ITEM_REQUIRED, TOP_LEVEL_REQUIRED, Issue, Price, check_prices, price_of


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _ref_map(doc: dict) -> dict[int, list[dict]]:
    return {ref["provider_group_id"]: ref.get("provider_groups", []) for ref in doc.get("provider_references", [])}


def _groups_of(nr: dict, refs: dict[int, list[dict]]) -> list[dict]:
    groups = list(nr.get("provider_groups", []))
    for rid in nr.get("provider_references", []):
        groups.extend(refs.get(rid, []))
    return groups


class NaiveScan:
    def __init__(self, path: str):
        self.doc = load(path)
        self.refs = _ref_map(self.doc)

    def lookup(self, npi: int, billing_code: str) -> list[Price]:
        out: set[Price] = set()
        for item in self.doc["in_network"]:
            if item.get("billing_code") != billing_code:
                continue
            for nr in item["negotiated_rates"]:
                if any(npi in g["npi"] for g in _groups_of(nr, self.refs)):
                    out.update(price_of(p) for p in nr["negotiated_prices"])
        return sorted(out)


class NaiveDict:
    def __init__(self, path: str):
        doc = load(path)
        refs = _ref_map(doc)
        self.index: dict[tuple[int, str], set[Price]] = defaultdict(set)
        for item in doc["in_network"]:
            code = item.get("billing_code")
            for nr in item["negotiated_rates"]:
                prices = [price_of(p) for p in nr["negotiated_prices"]]
                for g in _groups_of(nr, refs):
                    for n in g["npi"]:
                        self.index[(n, code)].update(prices)

    def lookup(self, npi: int, billing_code: str) -> list[Price]:
        return sorted(self.index.get((npi, billing_code), ()))


def validate_document(doc: dict) -> list[Issue]:
    issues: list[Issue] = []
    for k in TOP_LEVEL_REQUIRED:
        if k not in doc:
            issues.append(Issue("missing_field", "$", k))
    defined = {}
    bad_npis: set[int] = set()

    def check_groups(groups, where):
        for g in groups:
            for n in g.get("npi", []):
                if not npimod.is_valid(n) and n not in bad_npis:
                    bad_npis.add(n)
                    issues.append(Issue("bad_npi", where, str(n)))

    for i, ref in enumerate(doc.get("provider_references", [])):
        defined[ref["provider_group_id"]] = False
        check_groups(ref.get("provider_groups", []), f"provider_references[{i}]")
    for i, item in enumerate(doc.get("in_network", [])):
        w = f"in_network[{i}]"
        missing = [k for k in ITEM_REQUIRED if k not in item]
        for k in missing:
            issues.append(Issue("missing_field", w, k))
        for j, nr in enumerate(item.get("negotiated_rates", [])):
            wr = f"{w}.negotiated_rates[{j}]"
            check_groups(nr.get("provider_groups", []), wr)
            for rid in nr.get("provider_references", []):
                if rid in defined:
                    defined[rid] = True
                else:
                    issues.append(Issue("dangling_reference", wr, str(rid)))
            if "provider_groups" not in nr and "provider_references" not in nr:
                issues.append(Issue("missing_field", wr, "provider_groups|provider_references"))
            if not nr.get("negotiated_prices"):
                issues.append(Issue("missing_field", wr, "negotiated_prices"))
            else:
                check_prices(nr["negotiated_prices"], wr, issues)
    for rid, used in defined.items():
        if not used:
            issues.append(Issue("unused_reference", "provider_references", str(rid)))
    return issues
