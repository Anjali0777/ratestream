Python 3.13.18, Linux x86_64, 2 CPUs. 1000 lookups per file (half hits). Each method runs in its own process with a 4 GB memory cap.

| file | in_network codes | rates | method | build | peak memory | lookup p50 | lookup p99 | answers |
|---:|---:|---:|---|---:|---:|---:|---:|---|
| 20 MB | 2,000 | 30,019 | naive: json.load + scan | 0.2 s | 159 MB | 113 µs | 404 µs | reference |
| 20 MB | 2,000 | 30,019 | naive: json.load + dict index | 4.7 s | 727 MB | 1 µs | 4 µs | match |
| 20 MB | 2,000 | 30,019 | ratestream: stream + validate + columnar index | 0.6 s | 52 MB | 17 µs | 70 µs | match |
|  |  |  | ↳ index on disk | 3.4 MB |  |  |  |  |
|  |  |  | ↳ issues found | 0 errors, 0 warnings |  |  |  |  |
|  |  |  | ↳ dedup | 60,229 price rows; 3,998 distinct provider groups |  |  |  |  |
| 76 MB | 8,000 | 120,372 | naive: json.load + scan | 1.0 s | 451 MB | 785 µs | 1,142 µs | reference |
| 76 MB | 8,000 | 120,372 | naive: json.load + dict index | 23.5 s | 2,614 MB | 2 µs | 6 µs | match |
| 76 MB | 8,000 | 120,372 | ratestream: stream + validate + columnar index | 1.8 s | 82 MB | 27 µs | 85 µs | match |
|  |  |  | ↳ index on disk | 8.1 MB |  |  |  |  |
|  |  |  | ↳ issues found | 0 errors, 0 warnings |  |  |  |  |
|  |  |  | ↳ dedup | 240,081 price rows; 4,000 distinct provider groups |  |  |  |  |
| 300 MB | 32,000 | 481,756 | naive: json.load + scan | 4.5 s | 1,695 MB | 3,883 µs | 7,533 µs | reference |
| 300 MB | 32,000 | 481,756 | naive: json.load + dict index | — | > 4 GB (out of memory) | — | — | — |
| 300 MB | 32,000 | 481,756 | ratestream: stream + validate + columnar index | 8.6 s | 193 MB | 34 µs | 84 µs | match |
|  |  |  | ↳ index on disk | 27.3 MB |  |  |  |  |
|  |  |  | ↳ issues found | 0 errors, 0 warnings |  |  |  |  |
|  |  |  | ↳ dedup | 963,486 price rows; 4,000 distinct provider groups |  |  |  |  |
| 1,194 MB | 128,000 | 1,920,525 | naive: json.load + scan | — | > 4 GB (out of memory) | — | — | — |
| 1,194 MB | 128,000 | 1,920,525 | naive: json.load + dict index | — | > 4 GB (out of memory) | — | — | — |
| 1,194 MB | 128,000 | 1,920,525 | ratestream: stream + validate + columnar index | 31.0 s | 624 MB | 34 µs | 245 µs | reference |
|  |  |  | ↳ index on disk | 103.0 MB |  |  |  |  |
|  |  |  | ↳ issues found | 0 errors, 0 warnings |  |  |  |  |
|  |  |  | ↳ dedup | 3,841,253 price rows; 4,000 distinct provider groups |  |  |  |  |


### Parse layer only (read every element, build nothing)

| file | parser | time | throughput | peak memory |
|---:|---|---:|---:|---:|
| 1,194 MB | json.load (whole document) | — | — | > 4 GB (out of memory) |
| 1,194 MB | ijson items (yajl2_cffi backend, 2 passes) | 241.4 s | 5 MB/s | 44 MB |
| 1,194 MB | ratestream walker + raw_decode | 8.0 s | 150 MB/s | 44 MB |

Peak memory is the worker process's max RSS (includes the Python interpreter, ~10 MB). "answers" compares a hash of every lookup result with the first method's.
