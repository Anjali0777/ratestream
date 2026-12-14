"""One streaming pass: validate a rate file for certification and build its index.

The validation rules are the shared ones in model.py (the same rules the
naive reference validator applies to a fully loaded document), re-arranged
so nothing needs the whole file in memory:

- Provider groups are checked for bad NPIs only the first time each distinct
  group is seen (the Builder interns them), not on every inline repetition.
- provider_references may come before or after in_network. References used
  before they are defined go into compact arrays (code index, rate index,
  id: 16 bytes each) and are checked once the whole file has been read.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field

from . import npi as npimod
from .index import Builder, RateIndex
from .model import ITEM_REQUIRED, TOP_LEVEL_REQUIRED, Issue, check_prices
from .streamjson import MalformedJSON, TopLevelReader


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    index: RateIndex | None = None
    in_network: int = 0
    references: int = 0

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.is_error]

    @property
    def certifiable(self) -> bool:
        return not self.errors


def process(path: str, chunk: int = 1 << 20) -> Report:
    rep = Report()
    issues = rep.issues
    b = Builder()
    bad_npis: set[int] = set()
    defined: dict[int, bool] = {}
    pend_code, pend_rate, pend_id = array("i"), array("i"), array("q")
    seen_keys: set[str] = set()

    def intern_groups(groups: list, where: str) -> tuple[int, ...]:
        gids = []
        for g in groups:
            gid, new = b.group(g)
            if new:
                for n in g.get("npi", ()):
                    if not npimod.is_valid(n) and n not in bad_npis:
                        bad_npis.add(n)
                        issues.append(Issue("bad_npi", where, str(n)))
            gids.append(gid)
        return tuple(gids)

    try:
        with open(path, encoding="utf-8") as f:
            for ev in TopLevelReader(f, {"in_network", "provider_references"}, chunk=chunk):
                seen_keys.add(ev[1])
                if ev[0] != "item":
                    continue
                _, key, i, item = ev
                if key == "provider_references":
                    rep.references += 1
                    rid = item["provider_group_id"]
                    gids = intern_groups(item.get("provider_groups", []), f"provider_references[{i}]")
                    b.add_reference(rid, gids)
                    defined.setdefault(rid, False)
                    continue
                rep.in_network += 1
                w = f"in_network[{i}]"
                for k in ITEM_REQUIRED:
                    if k not in item:
                        issues.append(Issue("missing_field", w, k))
                code = item.get("billing_code")
                for j, nr in enumerate(item.get("negotiated_rates", [])):
                    wr = f"{w}.negotiated_rates[{j}]"
                    gids = intern_groups(nr.get("provider_groups", []), wr)
                    rids = tuple(nr.get("provider_references", ()))
                    for rid in rids:
                        if rid in defined:
                            defined[rid] = True
                        else:
                            pend_code.append(i)
                            pend_rate.append(j)
                            pend_id.append(rid)
                    if "provider_groups" not in nr and "provider_references" not in nr:
                        issues.append(Issue("missing_field", wr, "provider_groups|provider_references"))
                    prices = nr.get("negotiated_prices")
                    if not prices:
                        issues.append(Issue("missing_field", wr, "negotiated_prices"))
                        continue
                    check_prices(prices, wr, issues)
                    b.add_rate(code, gids, rids, prices)
    except MalformedJSON as e:
        issues.append(Issue("malformed_json", f"character {e.offset:,}", e.msg))
        return rep

    for k in TOP_LEVEL_REQUIRED:
        if k not in seen_keys:
            issues.append(Issue("missing_field", "$", k))
    for i, j, rid in zip(pend_code, pend_rate, pend_id):
        if rid in defined:
            defined[rid] = True
        else:
            issues.append(Issue("dangling_reference", f"in_network[{i}].negotiated_rates[{j}]", str(rid)))
    for rid, used in defined.items():
        if not used:
            issues.append(Issue("unused_reference", "provider_references", str(rid)))
    rep.index = b.finish()
    return rep


class StreamIndex:
    """Adapter with the same interface as the naive baselines (for the benchmark)."""

    def __init__(self, path: str):
        self.report = process(path)
        self.index = self.report.index

    def lookup(self, npi: int, billing_code: str):
        return self.index.lookup(npi, billing_code)

    def bench_extra(self) -> dict:
        import os
        import shutil
        import tempfile

        s = self.index.stats
        d = tempfile.mkdtemp(dir="bench/data")
        size = self.index.save(d)
        shutil.rmtree(d)
        return {
            "index on disk": f"{size / 1e6:,.1f} MB",
            "issues found": f"{len(self.report.errors)} errors, {len(self.report.issues) - len(self.report.errors)} warnings",
            "dedup": f"{s['rows']:,} price rows; {s['distinct_groups']:,} distinct provider groups",
        }
