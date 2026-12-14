"""One measurement in a fresh process: build an index, answer queries, report.

python bench/worker.py METHOD FILE QUERIES.json OUT.json
Peak memory is this process's max RSS, so each method is measured alone.
"""

import hashlib
import json
import resource
import sys
import time

sys.path.insert(0, ".")
from bench.methods import METHODS  # noqa: E402

method, path, qpath, outpath = sys.argv[1:5]
limit = int(4 * 1024**3)  # 4 GB address-space cap: report OOM instead of taking the machine down
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
queries = [tuple(q) for q in json.load(open(qpath))]
result = {"method": method}
try:
    t0 = time.perf_counter()
    idx = METHODS[method](path)
    result["build_s"] = time.perf_counter() - t0
    lat, h, hits = [], hashlib.sha256(), 0
    for npi, code in queries:
        s = time.perf_counter()
        ans = idx.lookup(npi, code)
        lat.append(time.perf_counter() - s)
        hits += bool(ans)
        h.update(repr((npi, code, ans)).encode())
    lat.sort()
    result.update(p50_us=lat[len(lat) // 2] * 1e6, p99_us=lat[int(len(lat) * 0.99)] * 1e6,
                  answers=h.hexdigest()[:16], hits=hits, extra=getattr(idx, "bench_extra", lambda: {})())
except MemoryError:
    result["oom"] = True
result["peak_rss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
json.dump(result, open(outpath, "w"))
