import io
import json
from collections import Counter

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ratestream import npi
from ratestream.generate import ERROR_KINDS, GenConfig, generate
from ratestream.index import RateIndex
from ratestream.naive import NaiveScan, load, validate_document
from ratestream.stream import process
from ratestream.streamjson import MalformedJSON, TopLevelReader

# ---------------------------------------------------------------- the walker

json_leaf = (
    st.none()
    | st.booleans()
    | st.integers(-(10**18), 10**18)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=20)  # includes escapes, quotes, non-ASCII, surrogates-free unicode
)
json_value = st.recursive(json_leaf, lambda c: st.lists(c, max_size=4) | st.dictionaries(st.text(max_size=6), c, max_size=4), max_leaves=20)


def read_all(text: str, stream: set[str], chunk: int):
    out: dict = {}
    for ev in TopLevelReader(io.StringIO(text), stream, chunk=chunk):
        if ev[0] == "value":
            out[ev[1]] = ev[2]
        elif ev[0] == "array":
            out[ev[1]] = []
        else:
            out[ev[1]].append(ev[3])
    return out


@settings(max_examples=400, suppress_health_check=[HealthCheck.too_slow])
@given(
    doc=st.dictionaries(st.text(max_size=8), json_value, max_size=5),
    arrays=st.dictionaries(st.sampled_from(["in_network", "provider_references"]), st.lists(json_value, max_size=6), max_size=2),
    chunk=st.integers(1, 64),
    indent=st.sampled_from([None, 0, 2]),
)
def test_walker_matches_json_loads_for_any_chunking(doc, arrays, chunk, indent):
    doc = {k: v for k, v in doc.items() if k not in arrays} | arrays
    text = json.dumps(doc, indent=indent, ensure_ascii=bool(chunk % 2))
    got = read_all(text, {"in_network", "provider_references"}, chunk)
    assert got == json.loads(text)


@settings(max_examples=200)
@given(doc=st.dictionaries(st.text(max_size=5), json_value, min_size=1, max_size=4), cut=st.floats(0, 1), chunk=st.integers(1, 32))
def test_every_truncation_is_reported_never_silently_accepted(doc, cut, chunk):
    text = json.dumps({"in_network": [doc, doc], **doc})
    end = int(len(text.rstrip()) * cut)
    if end >= len(text.rstrip()):
        end -= 1
    with pytest.raises(MalformedJSON):
        read_all(text[:end], {"in_network"}, chunk)


@pytest.mark.parametrize("bad", ['{"a": 1 "b": 2}', '{"in_network": [1, 2,, 3]}', '{"in_network": [{"x": 1}}', '{"a": tru}', '{"a": 1} trailing', '[1, 2]'])
def test_malformed_documents(bad):
    with pytest.raises(MalformedJSON):
        read_all(bad, {"in_network"}, 3)


def test_number_split_across_reads():
    text = '{"in_network": [12345678901234567890, 1.5e300], "v": 12345}'
    for chunk in range(1, 12):
        assert read_all(text, {"in_network"}, chunk) == {"in_network": [12345678901234567890, 1.5e300], "v": 12345}


# --------------------------------------------- streaming vs reference, files

def issue_counts(issues):
    return Counter((i.kind, i.detail) for i in issues)


@pytest.mark.parametrize("seed,refs_last", [(1, True), (2, False), (3, True), (4, False)])
def test_stream_matches_reference_on_generated_files(tmp_path, seed, refs_last):
    p = str(tmp_path / "f.json")
    s = generate(p, GenConfig(seed=seed, codes=150, groups=120, references_last=refs_last,
                              errors={k: 2 for k in ERROR_KINDS}, sample_queries=300))
    rep = process(p, chunk=1 << 12)
    assert issue_counts(rep.issues) == issue_counts(validate_document(load(p)))
    assert not rep.certifiable
    scan = NaiveScan(p)
    for n, code in s["queries"]:
        assert rep.index.lookup(n, code) == scan.lookup(n, code), (n, code)


def test_clean_file_is_certifiable(tmp_path):
    p = str(tmp_path / "f.json")
    generate(p, GenConfig(codes=80, groups=60))
    rep = process(p)
    assert rep.certifiable and rep.in_network == 80


def test_truncated_file_is_not_certifiable(tmp_path):
    p = tmp_path / "f.json"
    generate(str(p), GenConfig(codes=80, groups=60))
    data = p.read_bytes()
    p.write_bytes(data[: len(data) * 2 // 3])  # a download that died part way
    rep = process(str(p))
    assert [i.kind for i in rep.errors] == ["malformed_json"]


def test_index_round_trips_through_disk(tmp_path):
    p = str(tmp_path / "f.json")
    s = generate(p, GenConfig(codes=100, groups=80, sample_queries=200))
    idx = process(p).index
    idx.save(str(tmp_path / "idx"))
    loaded = RateIndex.load(str(tmp_path / "idx"), mmap=True)
    for n, code in s["queries"]:
        assert loaded.lookup(n, code) == idx.lookup(n, code)


# ----------------------------------------------- property: random documents

npis = st.integers(100_000_000, 299_999_999).map(npi.make)
group = st.builds(lambda ns, t: {"npi": sorted(set(ns)), "tin": {"type": "ein", "value": t}}, st.lists(npis, min_size=1, max_size=4), st.sampled_from(["1", "2"]))
price = st.builds(
    lambda r, t, c, s: {"negotiated_type": t, "negotiated_rate": r, "expiration_date": "9999-12-31", "service_code": s, "billing_class": c},
    st.floats(0, 5000, allow_nan=False).map(lambda x: round(x, 2)),
    st.sampled_from(["negotiated", "derived"]),
    st.sampled_from(["professional", "institutional"]),
    st.sampled_from([["11"], ["11", "22"]]),
)


@st.composite
def documents(draw):
    n_refs = draw(st.integers(0, 4))
    refs = [{"provider_group_id": i + 1, "provider_groups": draw(st.lists(group, min_size=1, max_size=2))} for i in range(n_refs)]
    items = []
    for c in range(draw(st.integers(1, 4))):
        rates = []
        for _ in range(draw(st.integers(1, 4))):
            nr = {"negotiated_prices": draw(st.lists(price, min_size=1, max_size=3))}
            mode = draw(st.sampled_from(["inline", "refs", "both"]) if n_refs else st.just("inline"))
            if mode in ("inline", "both"):
                nr["provider_groups"] = draw(st.lists(group, min_size=1, max_size=2))
            if mode in ("refs", "both"):
                nr["provider_references"] = draw(st.lists(st.integers(1, n_refs + 1), min_size=1, max_size=3))  # n_refs+1 dangles
            rates.append(nr)
        items.append({"negotiation_arrangement": "ffs", "name": "s", "billing_code_type": "CPT",
                      "billing_code": draw(st.sampled_from(["A1", "A2", "A3"])), "negotiated_rates": rates})
    head = {"reporting_entity_name": "x", "reporting_entity_type": "y", "last_updated_on": "2026-12-01", "version": "2.0.0"}
    if draw(st.booleans()):
        return head | {"provider_references": refs, "in_network": items}
    return head | {"in_network": items, "provider_references": refs}


@settings(max_examples=250, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(doc=documents())
def test_property_stream_equals_reference(tmp_path, doc):
    p = tmp_path / "d.json"
    p.write_text(json.dumps(doc))
    rep = process(str(p), chunk=64)
    assert issue_counts(rep.issues) == issue_counts(validate_document(doc))
    scan = NaiveScan(str(p))
    all_npis = {n for it in doc["in_network"] for nr in it["negotiated_rates"] for g in nr.get("provider_groups", []) for n in g["npi"]}
    all_npis |= {n for r in doc["provider_references"] for g in r["provider_groups"] for n in g["npi"]}
    for n in all_npis:
        for code in ("A1", "A2", "A3"):
            assert rep.index.lookup(n, code) == scan.lookup(n, code)


def test_missing_top_level_fields_block_certification(tmp_path):
    p = tmp_path / "f.json"
    p.write_text(json.dumps({"reporting_entity_type": "issuer", "in_network": [], "provider_references": []}))
    rep = process(str(p))
    missing = sorted(i.detail for i in rep.errors if i.kind == "missing_field")
    assert missing == ["last_updated_on", "reporting_entity_name", "version"]
    assert issue_counts(rep.issues) == issue_counts(validate_document(json.loads(p.read_text())))
