"""python bench/run.py [--quick]

Generates rate files of increasing size, then measures every method in a
separate process: index build time, peak memory, lookup latency, and a hash
of all answers (methods must agree). Writes results/bench.md on a full run.
"""

import json
import os
import platform
import subprocess
import sys
import time

sys.path.insert(0, ".")
from bench.methods import METHODS  # noqa: E402
from ratestream.generate import GenConfig, generate  # noqa: E402

quick = "--quick" in sys.argv
SIZES = [2_000, 8_000] if quick else [2_000, 8_000, 32_000, 128_000]  # in_network elements
QUERIES = 200 if quick else 1000
os.makedirs("bench/data", exist_ok=True)
lines = []
parse_rows = []


def out(s=""):
    print(s, flush=True)
    lines.append(s)


out(f"Python {platform.python_version()}, {platform.system()} {platform.machine()}, {os.cpu_count()} CPUs. "
    f"{QUERIES} lookups per file (half hits). Each method runs in its own process with a 4 GB memory cap.")
out()
out("| file | in_network codes | rates | method | build | peak memory | lookup p50 | lookup p99 | answers |")
out("|---:|---:|---:|---|---:|---:|---:|---:|---|")
for codes in SIZES:
    path = f"bench/data/rates-{codes}.json"
    summary = generate(path, GenConfig(seed=codes, codes=codes, groups=4000, sample_queries=QUERIES))
    qpath = path + ".queries.json"
    json.dump(summary["queries"], open(qpath, "w"))
    mb = os.path.getsize(path) / 1e6
    ref = None
    for name in METHODS:
        res_path = "bench/data/result.json"
        if os.path.exists(res_path):
            os.remove(res_path)
        proc = subprocess.run([sys.executable, "bench/worker.py", name, path, qpath, res_path])
        r = json.load(open(res_path)) if proc.returncode == 0 else {"oom": True}  # killed by the kernel: out of memory
        if r.get("oom"):
            out(f"| {mb:,.0f} MB | {codes:,} | {summary['rates']:,} | {name} | — | > 4 GB (out of memory) | — | — | — |")
            continue
        agree = "reference" if ref is None else ("match" if r["answers"] == ref else "MISMATCH")
        ref = ref or r["answers"]
        fmt = lambda us: f"{us:,.0f} µs" if us < 10_000 else f"{us / 1000:,.0f} ms"
        out(f"| {mb:,.0f} MB | {codes:,} | {summary['rates']:,} | {name} | {r['build_s']:.1f} s | {r['peak_rss_mb']:,.0f} MB | "
            f"{fmt(r['p50_us'])} | {fmt(r['p99_us'])} | {agree} |")
        for k, v in r.get("extra", {}).items():
            out(f"|  |  |  | ↳ {k} | {v} |  |  |  |  |")
    if codes == SIZES[-1] or quick:
        parse_rows.append((path, mb))
    else:
        os.remove(path)
out()
out()
out("### Parse layer only (read every element, build nothing)\n")
out("| file | parser | time | throughput | peak memory |")
out("|---:|---|---:|---:|---:|")
for path, mb in parse_rows[-1:]:
    for impl in ("json.load (whole document)", "ijson items (yajl2 backend, 2 passes)", "ratestream walker + raw_decode"):
        if os.path.exists("bench/data/parse.json"):
            os.remove("bench/data/parse.json")
        proc = subprocess.run([sys.executable, "bench/parse_worker.py", impl, path, "bench/data/parse.json"])
        r = json.load(open("bench/data/parse.json")) if proc.returncode == 0 else {"oom": True, "ijson_backend": "yajl2"}
        name = impl.replace("yajl2 backend", r["ijson_backend"] + " backend")
        if r.get("oom"):
            out(f"| {mb:,.0f} MB | {name} | — | — | > 4 GB (out of memory) |")
        else:
            out(f"| {mb:,.0f} MB | {name} | {r['seconds']:.1f} s | {mb / r['seconds']:,.0f} MB/s | {r['peak_rss_mb']:,.0f} MB |")
    os.remove(path)
out()
out("Peak memory is the worker process's max RSS (includes the Python interpreter, ~10 MB). "
    "\"answers\" compares a hash of every lookup result with the first method's.")
if not quick:
    os.makedirs("results", exist_ok=True)
    open("results/bench.md", "w").write("\n".join(lines) + "\n")
    print("\nWrote results/bench.md")
