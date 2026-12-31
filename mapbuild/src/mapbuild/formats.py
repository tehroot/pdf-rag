"""Binary file formats of one map generation (plan §4.1 M4/M6, §4.2 M5). numpy only.

All numbers are little-endian. Keys are UUIDs as 16 bytes in the order of their canonical
hex string (`uuid.UUID(s).bytes`). Map space is [0, 1]^2, x to the right, y down.

Files:
  lookup.bin                 CMLK v1, server side (§4.2)
  tiles/{z}/{tx}/{ty}.bin    CMTL v1, public (§4.1 M4)
  pages/{shard}.bin          CMPG v1, public (§4.1 M6): page index -> page
  docs.bin                   CMDC v1, public: doc_id -> accession
"""
import hashlib
import os
import re
import struct

import numpy as np

# ---------------------------------------------------------------- fixed point

def to_u16(v):
    """Map-space float in [0, 1] -> u16 fixed point, u = round(65535 * v).

    Rounding: round half up (floor(65535 v + 0.5)); for v >= 0 this is round half away
    from zero. Values outside [0, 1] are clamped. Computed in float64.
    """
    v = np.clip(np.asarray(v, dtype=np.float64), 0.0, 1.0)
    return np.floor(v * 65535.0 + 0.5).astype("<u2")


# ---------------------------------------------------------------- lookup.bin (M5)

LOOKUP_MAGIC = b"CMLK"
LOOKUP_ENTRY = np.dtype([("key", "V16"), ("x", "<u2"), ("y", "<u2"), ("topic", "<u2")])
assert LOOKUP_ENTRY.itemsize == 22


def _gen_bytes(generation):
    g = generation.encode("ascii")
    if len(g) > 16:
        raise ValueError(f"generation id longer than 16 bytes: {generation!r}")
    return g.ljust(16, b"\0")


def sort_keys(keys):
    """Indices that sort (N, 16) uint8 keys in unsigned byte order."""
    k = np.ascontiguousarray(keys, dtype=np.uint8)
    # Two big-endian u64 halves compare exactly like the 16 bytes.
    hi = k[:, :8].copy().view(">u8").ravel()
    lo = k[:, 8:].copy().view(">u8").ravel()
    return np.lexsort((lo, hi))


def encode_lookup(generation, keys, x, y, topic):
    """keys (N, 16) uint8; x, y map-space floats; topic u16. Returns the file bytes."""
    keys = np.ascontiguousarray(keys, dtype=np.uint8)
    n = len(keys)
    order = sort_keys(keys)
    e = np.empty(n, dtype=LOOKUP_ENTRY)
    e["key"] = keys[order].view("V16").ravel()
    e["x"] = to_u16(np.asarray(x)[order])
    e["y"] = to_u16(np.asarray(y)[order])
    e["topic"] = np.asarray(topic)[order].astype("<u2")
    if n > 1:
        sk = keys[order]
        if np.any(np.all(sk[1:] == sk[:-1], axis=1)):
            raise ValueError("duplicate keys in lookup")
    head = LOOKUP_MAGIC + struct.pack("<HH", 1, 22) + _gen_bytes(generation) + struct.pack("<Q", n)
    return head + e.tobytes()


def decode_lookup(buf):
    """Returns (generation, entries structured array). Checks the header."""
    if buf[:4] != LOOKUP_MAGIC:
        raise ValueError("not a CMLK file")
    ver, size = struct.unpack_from("<HH", buf, 4)
    if (ver, size) != (1, 22):
        raise ValueError(f"lookup version/entry size {ver}/{size}")
    gen = buf[8:24].rstrip(b"\0").decode("ascii")
    (n,) = struct.unpack_from("<Q", buf, 24)
    if len(buf) != 32 + 22 * n:
        raise ValueError(f"lookup length {len(buf)} != {32 + 22 * n}")
    return gen, np.frombuffer(buf, dtype=LOOKUP_ENTRY, count=n, offset=32)


# ---------------------------------------------------------------- tiles (M4)

TILE_MAGIC = b"CMTL"
TILE_HEADER = 24
TILE_RECORD = np.dtype([("x", "<u2"), ("y", "<u2"), ("topic", "<u2"), ("reserved", "<u2"),
                        ("page", "<u4")])
assert TILE_RECORD.itemsize == 12


def priority(keys):
    """u64 per key: the first 8 bytes of SHA-256(key bytes), big-endian. Larger = drawn first."""
    keys = np.ascontiguousarray(keys, dtype=np.uint8)
    out = np.empty(len(keys), dtype=np.uint64)
    for i, k in enumerate(keys):
        out[i] = int.from_bytes(hashlib.sha256(k.tobytes()).digest()[:8], "big")
    return out


def tile_local(v, z, t):
    """u16 local coordinate of map-space v inside tile t at zoom z."""
    loc = np.floor((np.asarray(v, dtype=np.float64) * (1 << z) - t) * 65536.0)
    return np.clip(loc, 0, 65535).astype("<u2")


def tile_of(v, z):
    n = 1 << z
    return np.clip(np.floor(np.asarray(v, dtype=np.float64) * n), 0, n - 1).astype(np.int64)


def encode_tile(z, tx, ty, x, y, topic, page, total):
    """Points already in draw order (highest priority first)."""
    r = np.empty(len(x), dtype=TILE_RECORD)
    r["x"] = tile_local(x, z, tx)
    r["y"] = tile_local(y, z, ty)
    r["topic"] = topic
    r["reserved"] = 0
    r["page"] = page
    head = TILE_MAGIC + struct.pack("<HHHHHHII", 1, 12, z, tx, ty, 0, len(r), total)
    assert len(head) == TILE_HEADER
    return head + r.tobytes()


def decode_tile(buf):
    if buf[:4] != TILE_MAGIC:
        raise ValueError("not a CMTL file")
    ver, size, z, tx, ty, _, count, total = struct.unpack_from("<HHHHHHII", buf, 4)
    if (ver, size) != (1, 12):
        raise ValueError(f"tile version/record size {ver}/{size}")
    rec = np.frombuffer(buf, dtype=TILE_RECORD, count=count, offset=TILE_HEADER)
    return {"z": z, "tx": tx, "ty": ty, "count": count, "total": total, "records": rec}


def build_tiles(x, y, topic, page, prio, cap, zmax_limit=16):
    """Yield (z, tx, ty, tile bytes, count, total) for every emitted tile, z = 0..zmax.

    Uses a global uniform priority threshold per zoom level z:
      thresh(z) = max over tiles t with total(t) > cap of the cap-th highest priority in t
      (or 0 when biggest(z) <= cap).
    Every tile at zoom z keeps all points with prio >= thresh(z) (capped at `cap`). Because
    every tile at zoom z shares the same global threshold, spatial sampling density is uniform
    across tile boundaries (no rectangular density steps). Because child tiles are subsets of
    parent tiles, thresh(z + 1) <= thresh(z), so every point drawn at z is also drawn at z + 1
    (no popping). zmax = the smallest z where biggest(z) <= cap: it holds all points.
    """
    # Descending by priority, exact on u64. Priorities are SHA-256 based, so ties do not occur.
    order = np.argsort(prio, kind="stable")[::-1]
    ps_prio = np.asarray(prio, dtype=np.uint64)[order]
    xs, ys, ts, ps = x[order], y[order], topic[order], page[order]
    for z in range(zmax_limit + 1):
        tx, ty = tile_of(xs, z), tile_of(ys, z)
        tid = tx * (1 << z) + ty
        grp = np.argsort(tid, kind="stable")          # keeps priority order inside a tile
        tid_s = tid[grp]
        starts = np.flatnonzero(np.r_[True, tid_s[1:] != tid_s[:-1]])
        ends = np.r_[starts[1:], len(tid_s)]
        counts = ends - starts
        biggest = int(counts.max()) if len(counts) else 0
        if biggest <= cap:
            thresh = None
        else:
            over = np.flatnonzero(counts > cap)
            thresh = ps_prio[grp[starts[over] + cap - 1]].max()
        for s, e in zip(starts, ends):
            if thresh is None:
                sel = grp[s:e]
            else:
                hi = min(e, s + cap)
                tile_prios = ps_prio[grp[s:hi]]
                k_keep = len(tile_prios) - int(np.searchsorted(tile_prios[::-1], thresh, side="left"))
                if k_keep == 0:
                    continue
                sel = grp[s:s + k_keep]
            t = int(tid_s[s])
            ttx, tty = t >> z, t & ((1 << z) - 1)
            yield z, ttx, tty, encode_tile(z, ttx, tty, xs[sel], ys[sel], ts[sel], ps[sel],
                                           e - s), len(sel), int(e - s)
        if biggest <= cap:
            return
    raise ValueError(f"a tile still holds more than {cap} points at z={zmax_limit}")


# ---------------------------------------------------------------- Hilbert order (page index)

def hilbert_d(ux, uy, order=16):
    """Hilbert curve index of integer grid points (0 .. 2^order - 1), vectorized."""
    x = np.asarray(ux, dtype=np.int64).copy()
    y = np.asarray(uy, dtype=np.int64).copy()
    d = np.zeros_like(x)
    s = 1 << (order - 1)
    while s > 0:
        rx = ((x & s) > 0).astype(np.int64)
        ry = ((y & s) > 0).astype(np.int64)
        d += s * s * ((3 * rx) ^ ry)
        # rotate the quadrant
        flip = ry == 0
        swap_neg = flip & (rx == 1)
        x = np.where(swap_neg, s - 1 - x, x)
        y = np.where(swap_neg, s - 1 - y, y)
        x, y = np.where(flip, y, x), np.where(flip, x, y)
        s >>= 1
    return d


def page_index(x, y, keys):
    """u32 page index = rank in Hilbert order of (u16 x, u16 y); ties broken by key."""
    d = hilbert_d(to_u16(x), to_u16(y))
    k = np.ascontiguousarray(keys, dtype=np.uint8)
    hi = k[:, :8].copy().view(">u8").ravel()
    lo = k[:, 8:].copy().view(">u8").ravel()
    order = np.lexsort((lo, hi, d))
    idx = np.empty(len(d), dtype=np.uint32)
    idx[order] = np.arange(len(d), dtype=np.uint32)
    return idx


# ---------------------------------------------------------------- page table (M6)

PAGES_MAGIC = b"CMPG"
PAGE_ENTRY = np.dtype([("key", "V16"), ("doc", "V16"), ("page_number", "<u4")])
assert PAGE_ENTRY.itemsize == 36
PAGES_PER_SHARD = 4096


def encode_page_shards(keys, docs, pagenos, pidx, per_shard=PAGES_PER_SHARD):
    """Yield (shard number, bytes). Entries in page index order."""
    n = len(keys)
    inv = np.empty(n, dtype=np.int64)
    inv[pidx.astype(np.int64)] = np.arange(n)
    e = np.empty(n, dtype=PAGE_ENTRY)
    e["key"] = np.ascontiguousarray(keys, dtype=np.uint8)[inv].view("V16").ravel()
    e["doc"] = np.ascontiguousarray(docs, dtype=np.uint8)[inv].view("V16").ravel()
    e["page_number"] = np.asarray(pagenos)[inv].astype("<u4")
    for s in range(0, n, per_shard):
        part = e[s:s + per_shard]
        head = PAGES_MAGIC + struct.pack("<HHII", 1, 36, s, len(part))
        yield s // per_shard, head + part.tobytes()


def decode_page_shard(buf):
    if buf[:4] != PAGES_MAGIC:
        raise ValueError("not a CMPG file")
    ver, size, first, count = struct.unpack_from("<HHII", buf, 4)
    if (ver, size) != (1, 36):
        raise ValueError(f"page shard version/entry size {ver}/{size}")
    return first, np.frombuffer(buf, dtype=PAGE_ENTRY, count=count, offset=16)


# ---------------------------------------------------------------- doc table

DOCS_MAGIC = b"CMDC"
DOC_ENTRY = np.dtype([("doc", "V16"), ("accession", "S16")])
assert DOC_ENTRY.itemsize == 32
_ACC = re.compile(r"^[A-Z]{2,4}[0-9]{4,8}$")


def accession(filename):
    """Accession from a payload filename. The same rule as server-search
    PublicHitMapper.accession: basename only; upper-case; strip a trailing ".PDF"; strip a
    leading "DTIC_"; the rest must match ^[A-Z]{2,4}[0-9]{4,8}$. Else '' (16 zero bytes in
    docs.bin), never other filename text."""
    if not filename:
        return ""
    base = os.path.basename(str(filename).replace("\\", "/")).upper()
    if base.endswith(".PDF"):
        base = base[:-4]
    if base.startswith("DTIC_"):
        base = base[5:]
    return base if _ACC.fullmatch(base) else ""


def encode_docs(doc_keys, accessions):
    k = np.ascontiguousarray(doc_keys, dtype=np.uint8)
    order = sort_keys(k)
    e = np.empty(len(k), dtype=DOC_ENTRY)
    e["doc"] = k[order].view("V16").ravel()
    e["accession"] = np.asarray([accessions[i].encode("ascii") for i in order], dtype="S16")
    return DOCS_MAGIC + struct.pack("<HHII", 1, 32, len(e), 0) + e.tobytes()


def decode_docs(buf):
    if buf[:4] != DOCS_MAGIC:
        raise ValueError("not a CMDC file")
    ver, size, count, _ = struct.unpack_from("<HHII", buf, 4)
    if (ver, size) != (1, 32):
        raise ValueError(f"docs version/entry size {ver}/{size}")
    return np.frombuffer(buf, dtype=DOC_ENTRY, count=count, offset=16)


# ---------------------------------------------------------------- M7 relationships (§4.5)

EDGES_MAGIC = b"CMEG"
EDGES_HEADER = 24
NO_EDGE = 0xFFFFFFFF


def quantize_u8(s, lo, hi):
    """Similarity -> u8: q = round(255 * clamp((s - lo) / (hi - lo), 0, 1)), round half up,
    in float64. Decode: s ~ lo + q * (hi - lo) / 255."""
    v = np.clip((np.asarray(s, dtype=np.float64) - lo) / (hi - lo), 0.0, 1.0)
    return np.floor(v * 255.0 + 0.5).astype(np.uint8)


def encode_edge_shard(first, nbr, dup_group, sim_q, lo, hi):
    """One CMEG v1 shard; rows = pages first .. first + n - 1. Body (struct of arrays):
    nbr u32[n k] row-major, dup_group u32[n] (smallest page index of the page's exact-
    duplicate group, NO_EDGE if unique), q u8[n k]. Both u32 blocks start 4-aligned."""
    nbr = np.ascontiguousarray(nbr, dtype="<u4")
    dup = np.ascontiguousarray(dup_group, dtype="<u4")
    sim_q = np.ascontiguousarray(sim_q, dtype=np.uint8)
    n, k = nbr.shape
    assert sim_q.shape == (n, k) and dup.shape == (n,)
    head = EDGES_MAGIC + struct.pack("<HHIIff", 1, k, first, n, lo, hi)
    assert len(head) == EDGES_HEADER
    return head + nbr.tobytes() + dup.tobytes() + sim_q.tobytes()


def decode_edge_shard(buf):
    if buf[:4] != EDGES_MAGIC:
        raise ValueError("not a CMEG file")
    ver, k, first, n, lo, hi = struct.unpack_from("<HHIIff", buf, 4)
    if ver != 1:
        raise ValueError(f"edges version {ver}")
    if len(buf) != EDGES_HEADER + 5 * n * k + 4 * n:
        raise ValueError(f"edges length {len(buf)} != {EDGES_HEADER + 5 * n * k + 4 * n}")
    o = EDGES_HEADER
    nbr = np.frombuffer(buf, "<u4", n * k, o).reshape(n, k)
    dup = np.frombuffer(buf, "<u4", n, o + 4 * n * k)
    q = np.frombuffer(buf, np.uint8, n * k, o + 4 * n * k + 4 * n).reshape(n, k)
    return {"first": first, "k": k, "lo": lo, "hi": hi, "nbr": nbr, "dup_group": dup, "q": q}


DUPS_MAGIC = b"CMDU"
DUPS_HEADER = 16


def encode_dup_groups(group_ids, offsets, members):
    """CMDU v1, CSR: group ids u32[G] ascending (= the smallest member page index),
    offsets u32[G + 1], members u32[M] (page indices, ascending inside a group)."""
    g = np.ascontiguousarray(group_ids, dtype="<u4")
    off = np.ascontiguousarray(offsets, dtype="<u4")
    mem = np.ascontiguousarray(members, dtype="<u4")
    assert len(off) == len(g) + 1 and off[0] == 0 and off[-1] == len(mem)
    head = DUPS_MAGIC + struct.pack("<HHII", 1, 0, len(g), len(mem))
    return head + g.tobytes() + off.tobytes() + mem.tobytes()


def decode_dup_groups(buf):
    if buf[:4] != DUPS_MAGIC:
        raise ValueError("not a CMDU file")
    ver, _, G, M = struct.unpack_from("<HHII", buf, 4)
    if ver != 1 or len(buf) != DUPS_HEADER + 4 * (2 * G + 1 + M):
        raise ValueError("dup groups version/length")
    o = DUPS_HEADER
    g = np.frombuffer(buf, "<u4", G, o)
    off = np.frombuffer(buf, "<u4", G + 1, o + 4 * G)
    mem = np.frombuffer(buf, "<u4", M, o + 4 * (2 * G + 1))
    return {"group_ids": g, "offsets": off, "members": mem}


DOCGRAPH_MAGIC = b"CMDG"
DOCGRAPH_HEADER = 16


def encode_doc_graph(rel, strength, dup):
    """CMDG v1. rel (c, m) u32 doc indices (docs.bin order; NO_EDGE = empty slot);
    strength (c, m) float in [0, 1] -> u16 round(65535 s), round half up;
    dup (c, m) u16 = exact-duplicate groups the two documents share (capped 65535).
    Body: rel u32[c m], strength u16[c m], dup u16[c m]."""
    rel = np.ascontiguousarray(rel, dtype="<u4")
    c, m = rel.shape
    q = np.floor(np.clip(np.asarray(strength, np.float64), 0, 1) * 65535.0 + 0.5).astype("<u2")
    d = np.clip(np.asarray(dup), 0, 65535).astype("<u2")
    empty = rel == NO_EDGE
    q[empty] = 0
    d[empty] = 0
    head = DOCGRAPH_MAGIC + struct.pack("<HHII", 1, m, c, 0)
    return head + rel.tobytes() + np.ascontiguousarray(q).tobytes() + np.ascontiguousarray(d).tobytes()


def decode_doc_graph(buf):
    if buf[:4] != DOCGRAPH_MAGIC:
        raise ValueError("not a CMDG file")
    ver, m, c, _ = struct.unpack_from("<HHII", buf, 4)
    if ver != 1 or len(buf) != DOCGRAPH_HEADER + 8 * c * m:
        raise ValueError("doc graph version/length")
    o = DOCGRAPH_HEADER
    rel = np.frombuffer(buf, "<u4", c * m, o).reshape(c, m)
    q = np.frombuffer(buf, "<u2", c * m, o + 4 * c * m).reshape(c, m)
    d = np.frombuffer(buf, "<u2", c * m, o + 6 * c * m).reshape(c, m)
    return {"m": m, "count": c, "rel": rel, "q": q, "dup": d}


DOCPATH_MAGIC = b"CMDP"
DOCPATH_HEADER = 16
DOCPATH_DOC = np.dtype([("doc", "V16"), ("first", "<u4"), ("count", "<u4")])
DOCPATH_REC = np.dtype([("page_number", "<u4"), ("page", "<u4"), ("x", "<u2"), ("y", "<u2"),
                        ("topic", "<u2"), ("reserved", "<u2")])
assert DOCPATH_DOC.itemsize == 24 and DOCPATH_REC.itemsize == 16


def encode_docpath_shard(doc_keys, counts, page_numbers, pages, x16, y16, topics):
    """CMDP v1: the page path of each document of one shard (shard = first byte of doc_id).
    doc_keys (D, 16) sorted by bytes; counts (D,) pages per document; the page arrays are
    concatenated per document in that order, each document in page-number order."""
    D = len(doc_keys)
    counts = np.asarray(counts, np.int64)
    d = np.empty(D, DOCPATH_DOC)
    d["doc"] = np.ascontiguousarray(doc_keys, np.uint8).view("V16").ravel()
    d["first"] = np.r_[0, np.cumsum(counts)[:-1]] if D else []
    d["count"] = counts
    P = int(counts.sum())
    r = np.empty(P, DOCPATH_REC)
    r["page_number"], r["page"] = page_numbers, pages
    r["x"], r["y"], r["topic"], r["reserved"] = x16, y16, topics, 0
    head = DOCPATH_MAGIC + struct.pack("<HHII", 1, 16, D, P)
    return head + d.tobytes() + r.tobytes()


def decode_docpath_shard(buf):
    if buf[:4] != DOCPATH_MAGIC:
        raise ValueError("not a CMDP file")
    ver, rs, D, P = struct.unpack_from("<HHII", buf, 4)
    if (ver, rs) != (1, 16) or len(buf) != DOCPATH_HEADER + 24 * D + 16 * P:
        raise ValueError("doc path version/length")
    docs = np.frombuffer(buf, DOCPATH_DOC, D, DOCPATH_HEADER)
    recs = np.frombuffer(buf, DOCPATH_REC, P, DOCPATH_HEADER + 24 * D)
    return {"docs": docs, "records": recs}


POSITIONS_MAGIC = b"CMPO"
POSITIONS_HEADER = 16
POSITION_REC = np.dtype([("x", "<u2"), ("y", "<u2"), ("topic", "<u2"), ("reserved", "<u2")])
assert POSITION_REC.itemsize == 8


def encode_positions_shard(first, x16, y16, topic):
    """CMPO v1: map position and topic per page index (the same shards as pages/ and edges/).
    x16, y16 = the lookup.bin u16 fixed point (x = u / 65535)."""
    r = np.empty(len(x16), POSITION_REC)
    r["x"], r["y"], r["topic"], r["reserved"] = x16, y16, topic, 0
    head = POSITIONS_MAGIC + struct.pack("<HHII", 1, 8, first, len(r))
    return head + r.tobytes()


def decode_positions_shard(buf):
    if buf[:4] != POSITIONS_MAGIC:
        raise ValueError("not a CMPO file")
    ver, rs, first, n = struct.unpack_from("<HHII", buf, 4)
    if (ver, rs) != (1, 8) or len(buf) != POSITIONS_HEADER + 8 * n:
        raise ValueError("positions version/length")
    return {"first": first, "records": np.frombuffer(buf, POSITION_REC, n, POSITIONS_HEADER)}


# ---------------------------------------------------------------- page type add-ons (plan page-type-v1 §5.1)

PAGETYPES_MAGIC = b"CMPT"
PAGESCORES_MAGIC = b"CMPS"
PAGE_ADDON_HEADER = 16
PAGETYPES_PER_SHARD = 65536     # the filter loads all shards: few, larger files
PAGESCORES_PER_SHARD = 4096     # a selection card loads one shard: small files
N_SCORES = 12


def encode_pagetypes_shard(first, field):
    """CMPT v1: the page-type field (u16: bits 0-3 primary type, flags above; layout in
    pagetype.py) per page index. Header: magic, u16 version 1, u16 record size 2, u32 first,
    u32 count."""
    f = np.asarray(field, dtype="<u2")
    return PAGETYPES_MAGIC + struct.pack("<HHII", 1, 2, first, len(f)) + f.tobytes()


def decode_pagetypes_shard(buf):
    if buf[:4] != PAGETYPES_MAGIC:
        raise ValueError("not a CMPT file")
    ver, rs, first, n = struct.unpack_from("<HHII", buf, 4)
    if (ver, rs) != (1, 2) or len(buf) != PAGE_ADDON_HEADER + 2 * n:
        raise ValueError("pagetypes version/length")
    return {"first": first, "field": np.frombuffer(buf, "<u2", n, PAGE_ADDON_HEADER)}


def encode_pagescores_shard(first, scores):
    """CMPS v1: 12 x u8 per page index, round(255 * s_k), in the score order that names.json
    lists. Header as CMPT with record size 12."""
    s = np.ascontiguousarray(np.asarray(scores, dtype=np.uint8))
    if s.ndim != 2 or s.shape[1] != N_SCORES:
        raise ValueError("scores must be (n, 12) u8")
    return PAGESCORES_MAGIC + struct.pack("<HHII", 1, N_SCORES, first, len(s)) + s.tobytes()


def decode_pagescores_shard(buf):
    if buf[:4] != PAGESCORES_MAGIC:
        raise ValueError("not a CMPS file")
    ver, rs, first, n = struct.unpack_from("<HHII", buf, 4)
    if (ver, rs) != (1, N_SCORES) or len(buf) != PAGE_ADDON_HEADER + N_SCORES * n:
        raise ValueError("pagescores version/length")
    return {"first": first,
            "scores": np.frombuffer(buf, np.uint8, n * N_SCORES, PAGE_ADDON_HEADER).reshape(n, N_SCORES)}
