"""Synthetic in-network rate files in the Transparency in Coverage shape.

The layout follows the CMS in-network-rates schema: top-level reporting
fields, a `provider_references` array of provider groups (NPIs + TIN), and an
`in_network` array with one element per billing code, each holding
negotiated rates that point at provider groups either by reference id or by
repeating the groups inline.

What makes real files huge is reproduced on purpose: the same provider
groups (long NPI lists) are repeated inline across thousands of codes, and
`provider_references` can come after `in_network`, which is legal JSON and
forces a reader to resolve references only at the end.

Errors can be injected so validators have something to find.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field

from . import npi as npimod

NEGOTIATED_TYPES = ["negotiated", "derived", "fee schedule", "percentage", "per diem"]
BILLING_CLASSES = ["professional", "institutional"]
CODE_TYPES = ["CPT", "HCPCS", "MS-DRG", "RC"]


@dataclass
class GenConfig:
    seed: int = 1
    codes: int = 200  # in_network elements
    groups: int = 300  # distinct provider groups
    npis_per_group: tuple[int, int] = (3, 40)
    rates_per_code: tuple[int, int] = (5, 25)
    inline_fraction: float = 0.6  # negotiated_rates that repeat provider_groups inline
    references_last: bool = True
    # Error injection: how many of each to plant.
    errors: dict[str, int] = field(default_factory=dict)
    sample_queries: int = 0  # also return this many known (npi, billing_code) pairs


ERROR_KINDS = (
    "dangling_reference",  # provider_references id that is never defined
    "bad_npi",  # NPI failing its check digit
    "negative_rate",
    "bad_date",  # expiration_date that is not a date
    "unknown_type",  # negotiated_type outside the allowed set
    "duplicate_price",  # the same price row twice for the same providers
    "conflicting_rate",  # same code, providers and terms, two different rates
)


def generate(path: str, cfg: GenConfig) -> dict:
    """Write a file to `path`. Returns a summary including what was injected."""
    r = random.Random(cfg.seed)
    groups = []
    used_npis: set[int] = set()
    for gid in range(cfg.groups):
        n = r.randint(*cfg.npis_per_group)
        npis = []
        while len(npis) < n:
            v = npimod.make(r.randrange(100_000_000, 299_999_999))
            if v not in used_npis:
                used_npis.add(v)
                npis.append(v)
        groups.append({"npi": npis, "tin": {"type": "ein", "value": f"{r.randrange(10**8, 10**9):09d}"}})
    # Reference ids: each id bundles 1-3 groups (as real files do).
    refs = []
    for rid in range(1, cfg.groups // 2 + 1):
        k = r.randint(1, 3)
        refs.append({"provider_group_id": rid, "provider_groups": [groups[r.randrange(cfg.groups)] for _ in range(k)]})

    # Decide which (code, rate, price) slots get errors.
    plan: dict[str, set[int]] = {k: set() for k in ERROR_KINDS}
    total_rates_min = cfg.codes * cfg.rates_per_code[0]  # slots that certainly exist
    for kind, count in cfg.errors.items():
        if kind not in plan:
            raise ValueError(f"unknown error kind {kind!r}")
        plan[kind] = set(r.sample(range(max(total_rates_min, count)), count))

    injected = {k: 0 for k in ERROR_KINDS}
    queries: list[tuple[int, str]] = []
    qr = random.Random(cfg.seed + 1)
    q_prob = min(1.0, 4 * cfg.sample_queries / max(1, total_rates_min))
    rate_counter = 0
    with open(path, "w", encoding="utf-8") as out:
        out.write('{"reporting_entity_name": "Example Health Plan", "reporting_entity_type": "health insurance issuer",')
        out.write(' "last_updated_on": "2026-12-01", "version": "2.0.0",\n')
        if not cfg.references_last:
            _write_refs(out, refs)
            out.write(",\n")
        out.write('"in_network": [\n')
        for ci in range(cfg.codes):
            code_type = CODE_TYPES[ci % len(CODE_TYPES)]
            item = {
                "negotiation_arrangement": "ffs",
                "name": f"Service {ci}",
                "billing_code_type": code_type,
                "billing_code_type_version": "2026",
                "billing_code": f"{code_type[0]}{10000 + ci}",
                "description": f"Synthetic service number {ci} with a description of realistic length",
                "negotiated_rates": [],
            }
            for _ in range(r.randint(*cfg.rates_per_code)):
                idx = rate_counter
                rate_counter += 1
                nr: dict = {}
                inline = r.random() < cfg.inline_fraction
                if idx in plan["bad_npi"]:
                    inline = True
                elif idx in plan["dangling_reference"]:
                    inline = False
                if inline:
                    gs = [dict(groups[r.randrange(cfg.groups)]) for _ in range(r.randint(1, 2))]
                    if idx in plan["bad_npi"]:
                        g0 = dict(gs[0])
                        bad = g0["npi"][0] + (1 if g0["npi"][0] % 10 != 9 else -1)
                        g0["npi"] = [bad] + g0["npi"][1:]
                        gs[0] = g0
                        injected["bad_npi"] += 1
                    nr["provider_groups"] = gs
                else:
                    ids = sorted(r.sample(range(1, len(refs) + 1), r.randint(1, 3)))
                    if idx in plan["dangling_reference"]:
                        ids.append(len(refs) + 1000 + idx)
                        injected["dangling_reference"] += 1
                    nr["provider_references"] = ids
                prices = []
                seen_terms = set()
                want = r.randint(1, 3)
                while len(prices) < want:
                    p = {
                        "negotiated_type": r.choice(NEGOTIATED_TYPES[:3]),
                        "negotiated_rate": round(r.uniform(20, 4000), 2),
                        "expiration_date": "9999-12-31",
                        "service_code": sorted(r.sample(["11", "21", "22", "23", "81"], 2)),
                        "billing_class": r.choice(BILLING_CLASSES),
                    }
                    terms = (p["negotiated_type"], p["billing_class"], tuple(p["service_code"]))
                    if terms not in seen_terms:  # distinct terms: no accidental conflicts
                        seen_terms.add(terms)
                        prices.append(p)
                p0 = prices[0]
                if idx in plan["negative_rate"]:
                    p0["negotiated_rate"] = -abs(p0["negotiated_rate"])
                    injected["negative_rate"] += 1
                if idx in plan["bad_date"]:
                    p0["expiration_date"] = "12/31/2026"
                    injected["bad_date"] += 1
                if idx in plan["unknown_type"]:
                    p0["negotiated_type"] = "best guess"
                    injected["unknown_type"] += 1
                if idx in plan["duplicate_price"]:
                    prices.append(dict(prices[-1]))
                    injected["duplicate_price"] += 1
                if idx in plan["conflicting_rate"]:
                    q = dict(prices[-1])
                    q["negotiated_rate"] = round(q["negotiated_rate"] + 1.0, 2)
                    prices.append(q)
                    injected["conflicting_rate"] += 1
                nr["negotiated_prices"] = prices
                if cfg.sample_queries and qr.random() < q_prob:
                    gs = nr.get("provider_groups") or [g for rid in nr["provider_references"] if rid <= len(refs) for g in refs[rid - 1]["provider_groups"]]
                    if gs:
                        queries.append((qr.choice(qr.choice(gs)["npi"]), item["billing_code"]))
                item["negotiated_rates"].append(nr)
            out.write(json.dumps(item, separators=(",", ":")))
            out.write(",\n" if ci + 1 < cfg.codes else "\n")
        out.write("]")
        if cfg.references_last:
            out.write(",\n")
            _write_refs(out, refs)
        out.write("}\n")
    qr.shuffle(queries)
    queries = queries[: cfg.sample_queries // 2]
    while len(queries) < cfg.sample_queries:  # misses: real NPIs, codes they don't bill
        g = groups[qr.randrange(cfg.groups)]
        queries.append((qr.choice(g["npi"]), f"X{qr.randrange(10**5)}"))
    return {"codes": cfg.codes, "rates": rate_counter, "groups": cfg.groups, "references": len(refs),
            "injected": injected, "queries": queries}


def _write_refs(out, refs) -> None:
    out.write('"provider_references": [\n')
    for i, ref in enumerate(refs):
        out.write(json.dumps(ref, separators=(",", ":")))
        out.write(",\n" if i + 1 < len(refs) else "\n")
    out.write("]")
