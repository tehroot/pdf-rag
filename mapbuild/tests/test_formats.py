import uuid

import numpy as np
import pytest

from mapbuild import formats as F

GOLDEN_HEX = (
    "434d4c4b01001600673000000000000000000000000000000200000000000000"
    "0123abcd00005000800000000000000a0040ffbf0700f0e1d2c3b4a559688776"
    "655443322110ffff0000ffff"
)


def keys_of(*ids):
    return np.frombuffer(b"".join(uuid.UUID(s).bytes for s in ids), dtype=np.uint8).reshape(-1, 16)


def test_lookup_golden_vector():
    # Rows in reverse key order: the writer must sort them.
    keys = keys_of("f0e1d2c3-b4a5-5968-8776-655443322110", "0123abcd-0000-5000-8000-00000000000a")
    buf = F.encode_lookup("g0", keys, [1.0, 0.25], [0.0, 0.75], [65535, 7])
    assert len(buf) == 76
    assert buf.hex() == GOLDEN_HEX
    gen, e = F.decode_lookup(buf)
    assert gen == "g0"
    assert list(e["x"]) == [16384, 65535] and list(e["y"]) == [49151, 0]
    assert list(e["topic"]) == [7, 65535]


def test_lookup_rejects_duplicates():
    keys = keys_of("0123abcd-0000-5000-8000-00000000000a", "0123abcd-0000-5000-8000-00000000000a")
    with pytest.raises(ValueError):
        F.encode_lookup("g0", keys, [0, 0], [0, 0], [0, 0])


def test_sort_keys_unsigned_byte_order():
    rng = np.random.default_rng(1)
    k = rng.integers(0, 256, size=(500, 16), dtype=np.uint8)
    got = [bytes(r) for r in k[F.sort_keys(k)]]
    assert got == sorted(bytes(r) for r in k)


def test_to_u16_rounding_and_clamp():
    assert list(F.to_u16([0.0, 0.25, 0.75, 1.0, -0.1, 1.2])) == [0, 16384, 49151, 65535, 0, 65535]
    # an exact .5 case rounds up (half away from zero for v >= 0)
    assert F.to_u16([0.5 / 65535])[0] == 1


def _points(n=20000, seed=3):
    rng = np.random.default_rng(seed)
    # clumped, like a UMAP layout
    c = rng.random((30, 2))
    x = np.clip(c[rng.integers(0, 30, n)] + rng.normal(0, 0.01, (n, 2)), 0, 1)
    keys = rng.integers(0, 256, size=(n, 16), dtype=np.uint8)
    topic = rng.integers(0, 140, n).astype(np.uint16)
    return x[:, 0], x[:, 1], keys, topic


def test_tiles_lod_subset_and_complete():
    x, y, keys, topic = _points()
    pidx = F.page_index(x, y, keys)
    prio = F.priority(keys)
    cap = 512
    by_z = {}
    max_count_by_z = {}
    for z, tx, ty, buf, count, total in F.build_tiles(x, y, topic, pidx, prio, cap):
        t = F.decode_tile(buf)
        assert (t["z"], t["tx"], t["ty"], t["count"], t["total"]) == (z, tx, ty, count, total)
        assert 1 <= count <= min(total, cap)
        max_count_by_z[z] = max(max_count_by_z.get(z, 0), count)
        by_z.setdefault(z, {})[(tx, ty)] = set(t["records"]["page"].tolist())
    zmax = max(by_z)
    for z in range(zmax):
        assert max_count_by_z[z] == cap                       # densest tile hits cap exactly
    deepest = set().union(*by_z[zmax].values())
    assert deepest == set(range(len(x)))                      # all points at zmax
    for z in range(zmax):                                     # no popping
        for (tx, ty), pages in by_z[z].items():
            child = set()
            for dx in (0, 1):
                for dy in (0, 1):
                    child |= by_z[z + 1].get((2 * tx + dx, 2 * ty + dy), set())
            assert pages <= child


def test_tiles_uniform_density_across_seams():
    # 16,000 points in quadrant (0, 0) and 2,000 in quadrant (1, 1): at z=1 with cap=1000,
    # both quadrants must sample at ~1000/16000 = 6.25% (no rectangular density jump).
    rng = np.random.default_rng(7)
    x = np.r_[rng.uniform(0.05, 0.45, 16000), rng.uniform(0.55, 0.95, 2000)]
    y = np.r_[rng.uniform(0.05, 0.45, 16000), rng.uniform(0.55, 0.95, 2000)]
    keys = rng.integers(0, 256, size=(len(x), 16), dtype=np.uint8)
    topic = np.zeros(len(x), dtype=np.uint16)
    pidx = F.page_index(x, y, keys)
    prio = F.priority(keys)
    z1 = {(tx, ty): (count, total)
          for z, tx, ty, _, count, total in F.build_tiles(x, y, topic, pidx, prio, cap=1000)
          if z == 1}
    assert z1[(0, 0)] == (1000, 16000)
    c_sparse, tot_sparse = z1[(1, 1)]
    assert tot_sparse == 2000
    # Expected ~125 points (6.25%), certainly nowhere near 1000 (50%)!
    assert 80 <= c_sparse <= 180


def test_tile_records_round_trip_position():
    x, y, keys, topic = _points(2000)
    pidx = F.page_index(x, y, keys)
    inv = np.empty(len(x), dtype=np.int64)
    inv[pidx] = np.arange(len(x))
    for z, tx, ty, buf, *_ in F.build_tiles(x, y, topic, pidx, F.priority(keys), 4096):
        r = F.decode_tile(buf)["records"]
        src = inv[r["page"]]
        gx = (tx + (r["x"] + 0.5) / 65536.0) / (1 << z)
        assert np.all(np.abs(gx - x[src]) <= 1.0 / (1 << z) / 65536.0)
        assert np.all(r["topic"] == topic[src])


def test_hilbert_is_a_bijection_and_local():
    g = np.arange(16)
    ux, uy = np.meshgrid(g, g)
    d = F.hilbert_d(ux.ravel(), uy.ravel(), order=4)
    assert sorted(d.tolist()) == list(range(256))
    pos = np.empty((256, 2), dtype=int)
    pos[d] = np.c_[ux.ravel(), uy.ravel()]
    steps = np.abs(np.diff(pos, axis=0)).sum(axis=1)
    assert np.all(steps == 1)                                 # consecutive cells are adjacent


def test_page_shards_round_trip():
    x, y, keys, _ = _points(9000)
    docs = np.random.default_rng(5).integers(0, 256, size=(9000, 16), dtype=np.uint8)
    pagenos = np.arange(9000, dtype=np.uint32) % 300 + 1
    pidx = F.page_index(x, y, keys)
    shards = dict(F.encode_page_shards(keys, docs, pagenos, pidx))
    assert sorted(shards) == [0, 1, 2]
    for s, buf in shards.items():
        first, e = F.decode_page_shard(buf)
        assert first == s * 4096
        for j in range(0, len(e), 997):
            src = int(np.flatnonzero(pidx == first + j)[0])
            assert e["key"][j].tobytes() == keys[src].tobytes()
            assert e["doc"][j].tobytes() == docs[src].tobytes()
            assert e["page_number"][j] == pagenos[src]


@pytest.mark.parametrize("name,acc", [
    ("DTIC_ADA054729.pdf", "ADA054729"),
    ("DTIC_ADA1001093.pdf", "ADA1001093"),
    ("dtic_ad0406078.PDF", "AD0406078"),
    ("/tank/documents/archive-org-dtic/DTIC_ADA239356.pdf", "ADA239356"),
    ("ADA602540.pdf", "ADA602540"),
    ("report final.pdf", ""),
    ("DTIC_ADA054729_v2.pdf", ""),
    ("DTIC_ADA054729.docx", ""),
    ("", ""),
    (None, ""),
])
def test_accession_rule(name, acc):
    assert F.accession(name) == acc


def test_docs_round_trip_sorted():
    keys = keys_of("f0e1d2c3-b4a5-5968-8776-655443322110", "0123abcd-0000-5000-8000-00000000000a")
    buf = F.encode_docs(keys, ["ADA000001", ""])
    e = F.decode_docs(buf)
    assert len(buf) == 16 + 64
    assert e["doc"][0].tobytes() == keys[1].tobytes()
    assert e["accession"].tolist() == [b"", b"ADA000001"]
    assert buf[16 + 16:16 + 32] == b"\0" * 16
