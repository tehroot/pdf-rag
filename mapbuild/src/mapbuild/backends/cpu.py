"""CPU backend (C240): FAISS CPU k-means + umap-learn.

Run it only under a memory limit (systemd-run -p MemoryMax=32G -p MemorySwapMax=0):
an unlimited umap-learn run on 2026-12-15 was followed by a host reset.
"""
import os
import time

import numpy as np

from .base import Backend


class CpuBackend(Backend):
    name = "cpu"

    def __init__(self, threads=48, umap_seeded=False, **_):
        self.threads = threads
        # umap-learn with a fixed random_state runs on 1 thread: far too slow at 935 k.
        # Default: unseeded and parallel, so the CPU layout is not bit-repeatable.
        # The saved layout keeps the generation immutable.
        self.umap_seeded = umap_seeded
        os.environ.setdefault("NUMBA_NUM_THREADS", str(threads))
        os.environ.setdefault("OMP_NUM_THREADS", str(threads))

    def kmeans(self, x, k, seed, iters, weights=None):
        import faiss
        faiss.omp_set_num_threads(self.threads)
        t0 = time.perf_counter()
        km = faiss.Kmeans(x.shape[1], k, niter=iters, seed=seed, spherical=True,
                          verbose=False, max_points_per_centroid=10**9, min_points_per_centroid=1)
        km.train(np.ascontiguousarray(x, dtype=np.float32),
                 weights=None if weights is None else np.ascontiguousarray(weights, dtype=np.float32))
        _, lab = km.index.search(np.ascontiguousarray(x, dtype=np.float32), 1)
        info = {"impl": "faiss.Kmeans spherical", "seconds": time.perf_counter() - t0,
                "obj_last": float(km.obj[-1]) if len(km.obj) else None}
        return lab.ravel().astype(np.int64), np.asarray(km.centroids, dtype=np.float32), info

    def layout(self, x, seed, n_neighbors, min_dist, init=None):
        import umap
        t0 = time.perf_counter()
        kw = dict(n_neighbors=n_neighbors, min_dist=min_dist, metric="cosine", n_components=2,
                  low_memory=True, init="pca" if init is None else init, verbose=True)
        import inspect
        if "compatibility_layout" in inspect.signature(umap.UMAP).parameters:
            # umap-learn 0.6: keep the 0.5.x pipeline of the P0 baseline (kNN-15 0.132).
            kw["compatibility_layout"] = True
        if self.umap_seeded:
            kw["random_state"] = seed
        else:
            kw["n_jobs"] = self.threads
        y = umap.UMAP(**kw).fit_transform(x)
        info = {"impl": "umap-learn", "init": "pca" if init is None else "warm-start",
                "seeded": self.umap_seeded, "seconds": time.perf_counter() - t0}
        return np.asarray(y, dtype=np.float32), info

    def versions(self):
        v = super().versions()
        for mod in ("faiss", "umap", "sklearn", "numba"):
            try:
                v[mod] = __import__(mod).__version__
            except Exception as e:  # noqa: BLE001 - report, do not fail
                v[mod] = f"unavailable: {e.__class__.__name__}"
        v["threads"] = self.threads
        return v
