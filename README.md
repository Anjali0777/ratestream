# Ratestream

> Stream, validate and index health-plan price-transparency rate files with bounded memory: certify a multi-GB file and answer rate lookups in microseconds.

## The news

On **7 December 2026**, the updated federal Transparency in Coverage rules took effect (CMS-9882-F, finalized 5 October; [CMS fact sheet](https://www.cms.gov/newsroom/fact-sheets/transparency-coverage-final-rules-cms-9882-f)).

- Regulators named the large size of the machine-readable files as a barrier to using them.
- They now require JSON-only, per-network files.
- They added an **attestation**: a senior official must certify each file as true, accurate and complete ([Insurance Business, 7 Dec 2026](https://www.insurancebusinessmag.com/us/news/benefits/new-tic-rules-put-selfinsured-plan-sponsors-on-the-hook-for-data-accuracy-600122.aspx)).

## The engineering problem

In-network rate files are huge, deeply nested JSON. The same long NPI lists are repeated inline across thousands of billing codes, and provider references may only be defined at the end of the file.

To certify one, you have to read all of it and check it. To use one, you have to answer "what does this plan pay NPI X for code Y?" quickly. `json.load` needs about 6× the file in RAM, and a dict index about 34×.

## Architecture

```
rates.json ──► streamjson.TopLevelReader ──► stream.process ───────────────► Report (issues, certifiable?)
  (GBs)         hand-walks the outer object,  same rules as the reference      │
                raw_decode() per element      validator (model.py), one pass   ▼
                (C speed, bounded buffer)     interns provider groups     index.Builder ──finish()──► RateIndex
                                              defers forward references   ~24 B per price row        numpy CSR maps:
                                                                                                      NPI→groups→group sets
                                                                                                      code→row range
                                                                                                      save/mmap .npy files
```

## Results

Each method runs in its own process with a 4 GB cap, 1,000 lookups per file, and every method's answers are compared ([full tables](results/bench.md)).

| file | json.load + scan | json.load + dict index | **ratestream** |
|---:|---|---|---|
| 76 MB | 451 MB, lookup 785 µs | 2,614 MB, built in 23.5 s | **82 MB**, built in 1.8 s, lookup 27 µs |
| 300 MB | 1,695 MB, lookup 3.9 ms | out of memory | **193 MB**, 8.6 s, lookup 34 µs |
| 1.2 GB | out of memory | out of memory | **624 MB**, 31 s, lookup 34 µs, index 103 MB |

Parse layer alone on 1.2 GB:

- **ratestream walker:** 150 MB/s at 44 MB.
- **ijson (cffi backend):** 5 MB/s at 44 MB.
- **`json.load`:** doesn't fit in 4 GB.

Build memory still grows with the number of price rows (about 0.5× the file here). [DESIGN.md](DESIGN.md) explains why, and how an external sort would bound it.

## Run it

```bash
pip install -e '.[dev]'                          # numpy; pytest + hypothesis for tests
ratestream generate rates.json --codes 2000 --errors 2
ratestream check rates.json                      # lists issues; exit 1 if not certifiable
ratestream index rates.json -o rates.rsidx && ratestream lookup rates.rsidx --npi <NPI> --code <CODE>
python -m pytest -q && python bench/run.py       # 24 tests (~6 s); full benchmark ~15 min (needs ijson for the parser comparison)
```

## Limitations

- The certification checks are mine, not an official CMS validator.
- The schema is a faithful subset: bundled codes, covered services and percentage-of-billed-charges details aren't modelled.
- Build memory is O(price rows), with no external sort yet.
- The test files are synthetic. Real files' redundancy patterns will differ.

## Next steps

- An external sort for the row arrays.
- Parallel byte-range parsing of `in_network`.
- Incremental re-validation of quarterly files by element hash.
- Parquet output for DuckDB.
- Validation against a published payer file.

MIT licensed.
