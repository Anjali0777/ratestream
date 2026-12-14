import json
from collections import Counter

import pytest

from ratestream import npi
from ratestream.generate import ERROR_KINDS, GenConfig, generate
from ratestream.naive import NaiveDict, NaiveScan, load, validate_document


def test_npi_check_digit():
    assert npi.is_valid(1234567893)  # the CMS documentation example
    assert not npi.is_valid(1234567890)
    assert not npi.is_valid(123456789)  # 9 digits
    for first9 in (100000000, 123456789, 299999999):
        assert npi.is_valid(npi.make(first9))


def tiny_doc(tmp_path, refs_last=True):
    doc = {
        "reporting_entity_name": "X",
        "reporting_entity_type": "issuer",
        "last_updated_on": "2026-12-01",
        "version": "2.0.0",
        "in_network": [
            {
                "negotiation_arrangement": "ffs",
                "name": "Office visit",
                "billing_code_type": "CPT",
                "billing_code": "99213",
                "negotiated_rates": [
                    {
                        "provider_references": [1],
                        "negotiated_prices": [
                            {"negotiated_type": "negotiated", "negotiated_rate": 95.5, "expiration_date": "9999-12-31",
                             "service_code": ["11"], "billing_class": "professional"}
                        ],
                    },
                    {
                        "provider_groups": [{"npi": [1234567893], "tin": {"type": "ein", "value": "1"}}],
                        "negotiated_prices": [
                            {"negotiated_type": "negotiated", "negotiated_rate": 120.0, "expiration_date": "9999-12-31",
                             "service_code": ["22"], "billing_class": "institutional"}
                        ],
                    },
                ],
            }
        ],
        "provider_references": [
            {"provider_group_id": 1, "provider_groups": [{"npi": [1234567893, npi.make(111111111)], "tin": {"type": "ein", "value": "2"}}]}
        ],
    }
    p = tmp_path / "f.json"
    p.write_text(json.dumps(doc))
    return str(p)


@pytest.mark.parametrize("cls", [NaiveScan, NaiveDict])
def test_lookup_resolves_references_and_inline_groups(tmp_path, cls):
    idx = cls(tiny_doc(tmp_path))
    got = idx.lookup(1234567893, "99213")
    assert [p[0] for p in got] == [95.5, 120.0]
    assert idx.lookup(npi.make(111111111), "99213") == [(95.5, "negotiated", "professional", ("11",), "9999-12-31")]
    assert idx.lookup(1234567893, "00000") == []


def test_clean_file_has_no_errors(tmp_path):
    p = tmp_path / "g.json"
    generate(str(p), GenConfig(codes=60, groups=80))
    issues = validate_document(load(str(p)))
    assert not [i for i in issues if i.is_error]


def test_every_injected_error_is_found(tmp_path):
    p = tmp_path / "g.json"
    summary = generate(str(p), GenConfig(codes=120, groups=100, errors={k: 3 for k in ERROR_KINDS}))
    counts = Counter(i.kind for i in validate_document(load(str(p))))
    for kind in ERROR_KINDS:
        assert counts[kind] == summary["injected"][kind] == 3, (kind, counts)


def test_scan_and_dict_agree(tmp_path):
    p = tmp_path / "g.json"
    generate(str(p), GenConfig(codes=50, groups=60))
    scan, d = NaiveScan(str(p)), NaiveDict(str(p))
    pairs = list(d.index)[:300]
    for n, code in pairs:
        assert scan.lookup(n, code) == d.lookup(n, code)
