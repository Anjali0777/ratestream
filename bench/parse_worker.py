"""Parse-layer ablation: read every in_network element and provider reference, nothing else.

python bench/parse_worker.py IMPL FILE OUT.json
"""

import json
import resource
import sys
import time

sys.path.insert(0, ".")
impl, path, outpath = sys.argv[1:4]
limit = int(6 * 1024**3)
resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
t0 = time.perf_counter()
n = 0
try:
    if impl == "json.load (whole document)":
        doc = json.load(open(path, encoding="utf-8"))
        n = len(doc["in_network"]) + len(doc["provider_references"])
    elif impl == "ijson items (yajl2 backend, 2 passes)":
        import ijson

        for prefix in ("in_network.item", "provider_references.item"):
            with open(path, "rb") as f:
                for _ in ijson.items(f, prefix, use_float=True):
                    n += 1
    elif impl == "ratestream walker + raw_decode":
        from ratestream.streamjson import TopLevelReader

        with open(path, encoding="utf-8") as f:
            for ev in TopLevelReader(f, {"in_network", "provider_references"}):
                n += ev[0] == "item"
    res = {"seconds": time.perf_counter() - t0, "elements": n}
except MemoryError:
    res = {"oom": True}
res["peak_rss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
import ijson as _ij  # noqa: E402  (report which backend ijson actually used)
res["ijson_backend"] = _ij.backend
json.dump(res, open(outpath, "w"))
