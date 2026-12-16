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
    """Yield (z, tx, ty, tile bytes, count, total) for every non-empty tile, z = 0..zmax.

    Each tile holds the `cap` highest-priority points of its area. A child tile's points
    are a subset of the parent's, so a point drawn at z is also drawn at z + 1 (no popping).
    zmax = the smallest z where no tile has more than `cap` points: it holds all points.
    """
    # Descending by priority, exact on u64. Priorities are SHA-256 based, so ties do not occur.
    order = np.argsort(prio, kind="stable")[::-1]
    xs, ys, ts, ps = x[order], y[order], topic[order], page[order]
    for z in range(zmax_limit + 1):
        tx, ty = tile_of(xs, z), tile_of(ys, z)
        tid = tx * (1 << z) + ty
        grp = np.argsort(tid, kind="stable")          # keeps priority order inside a tile
        tid_s = tid[grp]
        starts = np.flatnonzero(np.r_[True, tid_s[1:] != tid_s[:-1]])
        ends = np.r_[starts[1:], len(tid_s)]
        biggest = int((ends - starts).max()) if len(starts) else 0
        for s, e in zip(starts, ends):
            sel = grp[s:min(e, s + cap)]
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
