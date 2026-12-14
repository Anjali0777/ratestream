"""ratestream command line.

  ratestream generate rates.json --codes 2000 --errors 3
  ratestream check rates.json                  # exit 1 if not certifiable
  ratestream index rates.json -o rates.rsidx   # validate + save the index
  ratestream lookup rates.rsidx --npi 1234567893 --code C10042
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time
from collections import Counter


def _peak_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def cmd_generate(a) -> int:
    from .generate import ERROR_KINDS, GenConfig, generate

    s = generate(a.out, GenConfig(seed=a.seed, codes=a.codes, groups=a.groups, errors={k: a.errors for k in ERROR_KINDS} if a.errors else {}))
    print(f"wrote {a.out}: {os.path.getsize(a.out) / 1e6:,.1f} MB, {s['codes']:,} codes, {s['rates']:,} negotiated rates")
    if a.errors:
        print("planted:", ", ".join(f"{k} x{v}" for k, v in s["injected"].items()))
    return 0


def _report(path: str):
    from .stream import process

    t0 = time.perf_counter()
    rep = process(path)
    secs = time.perf_counter() - t0
    mb = os.path.getsize(path) / 1e6
    print(f"{path}: {mb:,.1f} MB, {rep.in_network:,} codes, {rep.references:,} provider references "
          f"in {secs:.1f} s ({mb / secs:,.0f} MB/s), peak memory {_peak_mb():,.0f} MB")
    return rep


def cmd_check(a) -> int:
    rep = _report(a.file)
    counts = Counter(i.kind for i in rep.issues)
    if a.json:
        print(json.dumps({"certifiable": rep.certifiable, "counts": counts,
                          "issues": [i.__dict__ for i in rep.issues[: a.limit]]}, indent=2))
    else:
        for kind, n in sorted(counts.items()):
            tag = "ERROR" if kind in {i.kind for i in rep.errors} else "warn "
            print(f"  {tag} {kind:<22} {n:>7,}")
        for i in rep.issues[: a.limit]:
            print(f"    {i.kind}: {i.where} {i.detail}")
        print("CERTIFIABLE: no blocking errors" if rep.certifiable else f"NOT CERTIFIABLE: {len(rep.errors):,} blocking errors")
    return 0 if rep.certifiable else 1


def cmd_index(a) -> int:
    rep = _report(a.file)
    if rep.index is None:
        print("cannot index: the file is not valid JSON", file=sys.stderr)
        return 1
    size = rep.index.save(a.out)
    s = rep.index.stats
    print(f"index {a.out}: {size / 1e6:,.1f} MB, {s['rows']:,} price rows, {s['npis']:,} NPIs, "
          f"{s['distinct_groups']:,} distinct provider groups")
    if not rep.certifiable:
        print(f"note: {len(rep.errors):,} blocking errors (run `ratestream check`)")
    return 0


def cmd_lookup(a) -> int:
    from .index import RateIndex

    t0 = time.perf_counter()
    idx = RateIndex.load(a.index)
    t1 = time.perf_counter()
    prices = idx.lookup(a.npi, a.code)
    t2 = time.perf_counter()
    print(f"NPI {a.npi}, code {a.code}: {len(prices)} price(s)  (open {1000 * (t1 - t0):.0f} ms, lookup {1e6 * (t2 - t1):.0f} µs)")
    for rate, typ, cls, svc, exp in prices:
        print(f"  ${rate:>10,.2f}  {typ:<12} {cls:<13} service {','.join(svc):<8} expires {exp}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="ratestream", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="write a synthetic in-network rate file")
    g.add_argument("out")
    g.add_argument("--codes", type=int, default=2000)
    g.add_argument("--groups", type=int, default=2000)
    g.add_argument("--errors", type=int, default=0, help="plant this many of each error kind")
    g.add_argument("--seed", type=int, default=1)
    c = sub.add_parser("check", help="validate a file for certification")
    c.add_argument("file")
    c.add_argument("--json", action="store_true")
    c.add_argument("--limit", type=int, default=10, help="issues to list")
    i = sub.add_parser("index", help="validate and build a lookup index")
    i.add_argument("file")
    i.add_argument("-o", "--out", required=True)
    l = sub.add_parser("lookup", help="negotiated prices for an NPI and billing code")
    l.add_argument("index")
    l.add_argument("--npi", type=int, required=True)
    l.add_argument("--code", required=True)
    a = p.parse_args(argv)
    return {"generate": cmd_generate, "check": cmd_check, "index": cmd_index, "lookup": cmd_lookup}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
