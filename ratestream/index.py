"""Compact, query-ready index of negotiated rates.

Building (Builder) works in one pass over a stream of in_network elements
and provider_references, in either order:

- Provider groups are interned by content (TIN + sorted NPIs). Real files
  repeat the same long NPI lists inline across thousands of codes; each
  distinct group is stored once.
- A negotiated rate points at a *group set*: either an interned tuple of
  inline groups, or an interned tuple of provider_reference ids that is
  resolved at the end (references may come after in_network).
- Each negotiated price becomes one row in typed arrays (array module, ~24
  bytes/row): code, target set, rate, type, class, service codes, expiry.

Finishing converts everything to numpy CSR structures:

    npi_keys[i] -> groups via npi_off      (NPI -> groups containing it)
    group -> group sets via grp_gs_off     (group -> sets that include it)
    rows sorted by code; code_off[c]..code_off[c+1] are code c's rows

lookup(npi, code) = binary search the NPI, gather its group sets (tiny),
then one vectorised np.isin over that code's rows. O(log N + rows for the
code), independent of file size otherwise.
"""

from __future__ import annotations

import json
import os
from array import array

import numpy as np

from .model import Price


class Builder:
    def __init__(self) -> None:
        self.codes: dict[str, int] = {}
        self.groups: dict[tuple, int] = {}
        self.group_npis: list[tuple[int, ...]] = []
        self.groupsets: dict[tuple[int, ...], int] = {}
        self.refsets: dict[tuple[int, ...], int] = {}
        self.ref_groups: dict[int, tuple[int, ...]] = {}
        self.types: dict[str, int] = {}
        self.classes: dict[str, int] = {}
        self.svcs: dict[tuple[str, ...], int] = {}
        self.exps: dict[str, int] = {}
        # One row per negotiated price.
        self.r_code = array("i")
        self.r_target = array("i")  # >= 0: group set id; < 0: ~refset id (resolved at finish)
        self.r_rate = array("d")
        self.r_type = array("B")
        self.r_cls = array("B")
        self.r_svc = array("i")
        self.r_exp = array("i")

    @staticmethod
    def _intern(d: dict, key) -> int:
        v = d.get(key)
        if v is None:
            v = d[key] = len(d)
        return v

    def group(self, g: dict) -> tuple[int, bool]:
        """Intern a provider group; returns (id, first time seen)."""
        npis = tuple(sorted(g.get("npi", ())))
        tin = g.get("tin") or {}
        key = (tin.get("type"), tin.get("value"), npis)
        gid = self.groups.get(key)
        if gid is not None:
            return gid, False
        gid = self.groups[key] = len(self.group_npis)
        self.group_npis.append(npis)
        return gid, True

    def add_reference(self, rid: int, gids: tuple[int, ...]) -> None:
        self.ref_groups[rid] = gids

    def add_rate(self, code: str, gids: tuple[int, ...], rids: tuple[int, ...], prices: list[dict]) -> None:
        c = self._intern(self.codes, code)
        if rids and not gids:
            target = ~self._intern(self.refsets, tuple(sorted(set(rids))))
        elif rids:  # both inline groups and references: resolve the references now if we can, else defer the mix
            target = ~self._intern(self.refsets, tuple(sorted(set(rids))) + (-1,) + tuple(sorted(set(gids))))
        else:
            target = self._intern(self.groupsets, tuple(sorted(set(gids))))
        for p in prices:
            rate = p.get("negotiated_rate")
            if not isinstance(rate, (int, float)) or isinstance(rate, bool):
                continue  # reported by the validator; not indexable
            self.r_code.append(c)
            self.r_target.append(target)
            self.r_rate.append(float(rate))
            self.r_type.append(self._intern(self.types, str(p.get("negotiated_type"))))
            self.r_cls.append(self._intern(self.classes, str(p.get("billing_class"))))
            self.r_svc.append(self._intern(self.svcs, tuple(p.get("service_code") or ())))
            self.r_exp.append(self._intern(self.exps, str(p.get("expiration_date"))))

    def finish(self) -> "RateIndex":
        # Resolve reference sets into group sets (undefined ids contribute nothing).
        refset_to_gs = np.empty(len(self.refsets), dtype=np.int32)
        for key, rsid in self.refsets.items():
            if -1 in key:
                cut = key.index(-1)
                rids, inline = key[:cut], key[cut + 1 :]
            else:
                rids, inline = key, ()
            gids = set(inline)
            for rid in rids:
                gids.update(self.ref_groups.get(rid, ()))
            refset_to_gs[rsid] = self._intern(self.groupsets, tuple(sorted(gids)))
        target = np.frombuffer(self.r_target, dtype=np.int32).copy()
        neg = target < 0
        target[neg] = refset_to_gs[~target[neg]]
        code = np.frombuffer(self.r_code, dtype=np.int32)
        order = np.argsort(code, kind="stable")
        n_codes = len(self.codes)
        code_off = np.zeros(n_codes + 1, dtype=np.int64)
        np.cumsum(np.bincount(code, minlength=n_codes), out=code_off[1:])

        # group set -> groups, inverted to group -> group sets
        gs_groups = [()] * len(self.groupsets)
        for key, gsid in self.groupsets.items():
            gs_groups[gsid] = key
        pairs_g = np.fromiter((g for gs in gs_groups for g in gs), dtype=np.int32)
        pairs_s = np.fromiter((s for s, gs in enumerate(gs_groups) for _ in gs), dtype=np.int32)
        grp_gs, grp_gs_off = _csr(pairs_g, pairs_s, len(self.group_npis))

        # group -> npis, inverted to npi -> groups
        npi_flat = np.fromiter((n for g in self.group_npis for n in g), dtype=np.int64)
        npi_grp = np.fromiter((gid for gid, g in enumerate(self.group_npis) for _ in g), dtype=np.int32)
        o = np.argsort(npi_flat, kind="stable")
        npi_sorted, npi_grp = npi_flat[o], npi_grp[o]
        npi_keys, starts = np.unique(npi_sorted, return_index=True)
        npi_off = np.append(starts, len(npi_sorted)).astype(np.int64)

        def vocab(d):
            out = [None] * len(d)
            for k, v in d.items():
                out[v] = k
            return out

        return RateIndex(
            arrays={
                "row_target": target[order],
                "row_rate": np.frombuffer(self.r_rate, dtype=np.float64)[order],
                "row_type": np.frombuffer(self.r_type, dtype=np.uint8)[order],
                "row_cls": np.frombuffer(self.r_cls, dtype=np.uint8)[order],
                "row_svc": np.frombuffer(self.r_svc, dtype=np.int32)[order],
                "row_exp": np.frombuffer(self.r_exp, dtype=np.int32)[order],
                "code_off": code_off,
                "npi_keys": npi_keys,
                "npi_off": npi_off,
                "npi_grp": npi_grp,
                "grp_gs": grp_gs,
                "grp_gs_off": grp_gs_off,
            },
            vocab={
                "codes": vocab(self.codes),
                "types": vocab(self.types),
                "classes": vocab(self.classes),
                "svcs": [list(s) for s in vocab(self.svcs)],
                "exps": vocab(self.exps),
            },
            stats={
                "rows": len(self.r_rate),
                "distinct_groups": len(self.group_npis),
                "group_sets": len(self.groupsets),
                "npis": int(len(npi_keys)),
            },
        )


def _csr(keys: np.ndarray, vals: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    o = np.argsort(keys, kind="stable")
    off = np.zeros(n + 1, dtype=np.int64)
    np.cumsum(np.bincount(keys, minlength=n), out=off[1:])
    return vals[o], off


class RateIndex:
    def __init__(self, arrays: dict[str, np.ndarray], vocab: dict, stats: dict):
        self.a = arrays
        self.vocab = vocab
        self.stats = stats
        self.code_id = {c: i for i, c in enumerate(vocab["codes"])}
        self.svcs = [tuple(s) for s in vocab["svcs"]]

    def lookup(self, npi: int, billing_code: str) -> list[Price]:
        c = self.code_id.get(billing_code)
        a = self.a
        if c is None:
            return []
        keys = a["npi_keys"]
        i = int(np.searchsorted(keys, npi))
        if i == len(keys) or keys[i] != npi:
            return []
        gids = a["npi_grp"][a["npi_off"][i] : a["npi_off"][i + 1]]
        off = a["grp_gs_off"]
        gs = np.concatenate([a["grp_gs"][off[g] : off[g + 1]] for g in gids])
        lo, hi = int(a["code_off"][c]), int(a["code_off"][c + 1])
        hit = np.flatnonzero(np.isin(a["row_target"][lo:hi], gs)) + lo
        v = self.vocab
        out = {
            (float(a["row_rate"][r]), v["types"][a["row_type"][r]], v["classes"][a["row_cls"][r]],
             self.svcs[a["row_svc"][r]], v["exps"][a["row_exp"][r]])
            for r in hit
        }
        return sorted(out)

    # -- persistence ---------------------------------------------------------
    def save(self, directory: str) -> int:
        """Write to a directory; returns total bytes on disk."""
        os.makedirs(directory, exist_ok=True)
        for name, arr in self.a.items():
            np.save(os.path.join(directory, name + ".npy"), arr)
        with open(os.path.join(directory, "meta.json"), "w") as f:
            json.dump({"vocab": self.vocab, "stats": self.stats}, f)
        return sum(os.path.getsize(os.path.join(directory, n)) for n in os.listdir(directory))

    @classmethod
    def load(cls, directory: str, mmap: bool = True) -> "RateIndex":
        arrays = {}
        for n in os.listdir(directory):
            if n.endswith(".npy"):
                arrays[n[:-4]] = np.load(os.path.join(directory, n), mmap_mode="r" if mmap else None)
        with open(os.path.join(directory, "meta.json")) as f:
            meta = json.load(f)
        return cls(arrays, meta["vocab"], meta["stats"])
