# Design

## The problem

On 5 October 2026, HHS, Labor and Treasury finalized updated Transparency in Coverage rules (CMS-9882-F). The rules took effect on **7 December 2026**, with the new file obligations applying from March 2027. The [CMS fact sheet](https://www.cms.gov/newsroom/fact-sheets/transparency-coverage-final-rules-cms-9882-f) names the first barrier to using the existing data as "inaccessibility due to the large size of the machine-readable files". The rules respond in three ways:

- one in-network rate file per **provider network** instead of per plan, to cut duplication;
- **JSON only**;
- a new **attestation**: a CEO, president or designated senior official must certify that each file is "true, accurate, and complete".

Coverage on 7 December ([Insurance Business](https://www.insurancebusinessmag.com/us/news/benefits/new-tic-rules-put-selfinsured-plan-sponsors-on-the-hook-for-data-accuracy-600122.aspx)) noted that self-insured plan sponsors stay on the hook even when a vendor produces the file.

That creates an engineering problem: **before anyone can honestly certify a multi-gigabyte JSON file, something has to read all of it, check it, and make it queryable, without needing a machine with 10× the file size in RAM.**

## What a file looks like

The CMS in-network-rates schema (the `price-transparency-guide` published by CMSgov) has:

- top-level reporting fields;
- a `provider_references` array, where each entry is an id mapped to provider groups (NPI lists plus a TIN);
- an `in_network` array, with one element per billing code holding negotiated rates.

Each negotiated rate names its providers either by reference id, or by repeating the provider groups inline. The inline form is what makes files huge: the same long NPI lists are copied across thousands of codes. `provider_references` may also legally come *after* `in_network`, so a reader can't resolve references until the end of the file.

The generator (`ratestream/generate.py`) reproduces both properties, and can plant seven kinds of certification-blocking errors.

## What "certifiable" means here

These checks are mine, not an official CMS validator. Each is something that makes a file not "true, accurate, and complete".

| kind | check |
|---|---|
| malformed_json | the file isn't valid JSON, e.g. a truncated upload |
| missing_field | required top-level or per-code fields are absent |
| dangling_reference | a rate points at a `provider_group_id` that is never defined |
| bad_npi | an NPI fails its Luhn check digit (computed with the 80840 prefix) |
| negative_rate, bad_date, unknown_type, unknown_billing_class | field-level validity |
| conflicting_rate | the same providers, code and terms carry two different prices |
| duplicate_price, unused_reference | warnings only |

The question a consumer asks: **what does this plan pay provider NPI X for billing code Y?** Every method returns the same answer, the sorted set of distinct price terms.

## Approaches

### 1. `json.load` + scan (baseline)

Load the whole document, then walk every code on each lookup.

- **Memory:** about 5.6× the file (1.7 GB for a 300 MB file).
- **Speed:** lookups grow with the file (3.9 ms at 300 MB).
- **Limit:** a 1.2 GB file doesn't fit in 4 GB.

### 2. `json.load` + dict index (baseline)

Build `{(npi, code): prices}`. Lookups take 1–2 µs, but the dict multiplies the inline-repetition problem: every NPI of every group gets an entry for every code.

- **Memory:** 34× the file (2.6 GB for 76 MB).
- **Speed:** 24 s to build.
- **Limit:** out of memory at 300 MB.

### 3. Event-streaming parser (ijson)

This is the textbook fix for memory: about 44 MB flat. But every token comes back to Python, and here only ijson's cffi backend was available. That makes it **5 MB/s**, or 4 minutes for 1.2 GB.

### 4. ratestream (chosen)

**Parse layer: a hand-written top-level walker plus `raw_decode`.** Only the outermost object is walked by hand (keys, colons, commas, brackets). Each element of `in_network` and `provider_references` goes to `json.JSONDecoder.raw_decode`, which parses it in C. Memory is bounded by the largest single element plus a 1 MB read buffer. That gives **150 MB/s at 44 MB flat, 30× faster than ijson**.

Buffer refills double in size, so retrying a decode costs amortized O(element). The hard part is telling "this element continues in the next read" from "this element is malformed":

- **Same error twice means malformed, with a margin.** The element is declared malformed only if the same error comes back at the same position after more data arrived *and* at least 64 characters follow it. My first version left out the margin. Hypothesis found within seconds that a literal split across reads (`nu` | `ll`) was then called malformed.
- **Numbers can end at a chunk boundary.** A number that ends within 64 characters of the buffer's end forces another read, because `1.5e` | `300` decodes as `1.5` and stops at the `e`.
- **Unterminated strings can span reads.** They're only called malformed at end of file, or once an element exceeds `max_item` (256 MB by default). That cap keeps memory bounded even for a malformed file.

**Validation in the same pass.** The rules are the same functions the reference validator applies to a loaded document (`model.py`), rearranged for one pass:

- provider groups are interned by content, so each distinct group's NPIs are checked once, not on every inline repetition;
- references used before their definition go into compact arrays (16 bytes each) and are resolved after the last byte.

**Index.** One row per negotiated price in typed arrays (about 24 bytes: code, target group set, rate, type, class, service codes, expiry). At the end, numpy CSR maps are built:

- NPI → groups → group sets
- code → contiguous row range

A lookup is a binary search on the NPI, a few small slices, and one vectorized `np.isin` over that code's rows: **26–34 µs p50**, roughly flat from 20 MB to 1.2 GB. The index saves as `.npy` files and opens with `mmap`, so a query process doesn't load it.

## Results

[results/bench.md](results/bench.md). Each method runs in its own process with a 4 GB cap, and answers are compared by hash.

| file | method | build | peak memory | lookup p50 / p99 |
|---:|---|---:|---:|---:|
| 76 MB | json.load + scan | 1.0 s | 451 MB | 785 µs / 1.1 ms |
| 76 MB | json.load + dict | 23.5 s | 2,614 MB | 2 µs / 6 µs |
| 76 MB | **ratestream** | 1.8 s | **82 MB** | 27 µs / 85 µs |
| 300 MB | json.load + scan | 4.5 s | 1,695 MB | 3.9 ms / 7.5 ms |
| 300 MB | json.load + dict | — | out of memory | — |
| 300 MB | **ratestream** | 8.6 s | **193 MB** | 34 µs / 84 µs |
| 1,194 MB | both baselines | — | out of memory | — |
| 1,194 MB | **ratestream** | 31 s | **624 MB** | 34 µs / 245 µs |

The index on disk is about 9% of the file (103 MB for 1.2 GB). In ratestream's build time, validation and indexing run in the same pass: 31 s for 1.2 GB, of which parsing is 8 s.

At 1.2 GB nothing else could run, so those answers aren't cross-checked by the benchmark. Equivalence with the reference is established by the tests (generated files and Hypothesis documents) at smaller sizes.

## Where the memory goes, and the honest limit

Parsing is flat at 44 MB. Building is not: at 300 MB the peak before `finish()` is 132 MB. That's 25 MB of row arrays, about 45 MB of interpreter and numpy, and the interning tables for distinct provider-reference combinations. My generator draws those nearly at random, which is pessimistic, since real files reuse curated reference ids. `finish()` then adds the numpy sort copies. So build memory is **O(price rows + distinct group sets)**, about 0.5× the file in these tests, not O(1).

## Tradeoffs accepted

- **Two copies of the rules would drift.** So there is one copy: the streaming validator calls the same `check_prices` and field lists as the reference validator, and the tests require identical issue multisets.
- **Python per-row work.** Each price still passes through Python once (about 120k rows/s), which is why 1.2 GB takes 31 s and not 8.
- **Set semantics.** Lookups return distinct price terms. Duplicates are reported by the validator, not returned twice.
- **The 64-character margin** means a malformed element is detected up to one extra read late. This only affects memory, not correctness, and `max_item` caps it.

## At 10× and 100×

Real files run from tens to hundreds of GB.

- **10× (about 10 GB):** spill row arrays to disk in sorted runs and k-way merge them (an external sort) instead of sorting in RAM. Then build memory is bounded by the run size. Move the per-price loop into a vectorized or compiled path (the Rust `serde_json` streaming deserializer, or `msgspec`) to get past the Python per-row cost.
- **100× (about 100 GB, many files a quarter):** split by byte range. `in_network` elements are independent, so a first pass records element offsets, and workers parse disjoint ranges in parallel. References resolve in a final merge. Store the result as partitioned Parquet keyed by billing code, so analysts can query with DuckDB.
- **Incremental:** quarterly files mostly repeat. Hash each `in_network` element and only re-validate and re-index the ones that changed.

## Tests

- **Walker:** a Hypothesis property that, for arbitrary JSON and any chunk size from 1 to 64 characters, the walker yields exactly what `json.loads` does; every truncation raises instead of returning partial data; plus malformed documents and numbers split across reads.
- **Equivalence:** streaming issues and lookups equal the reference validator and scan, on generated files (references before and after, every error kind planted) and on Hypothesis-generated documents (inline groups, references, both, dangling ids).
- **Certification:** a clean file is certifiable; a truncated download isn't; missing top-level fields block certification; the index round-trips through disk with `mmap`.
- **Mutation checks:** 10 planted bugs across the walker, validator and index, and all 10 are caught. One ("missing top-level fields not reported") survived at first. The test written for it then exposed a real bug: an *empty* `in_network` array was reported as missing.
