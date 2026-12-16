"""Backend interface (plan §4, decision B): the same inputs and outputs on CPU and GPU.

The tile, label, lookup and report steps never know which backend ran.
"""
import numpy as np


class Backend:
    name = "base"

    def kmeans(self, x, k, seed, iters, weights=None):
        """Spherical k-means on unit vectors x (N, D) float32.
        Returns (labels int64 (N,), centroids float32 (k', D) L2-normalized, info dict).
        k' can be smaller than k if the backend dissolves clusters under a size floor."""
        raise NotImplementedError

    def layout(self, x, seed, n_neighbors, min_dist, init=None):
        """2-D UMAP (cosine) of unit vectors x. `init` (N, 2) float32 = warm start (M3)
        or None. Returns (xy float32 (N, 2), info dict)."""
        raise NotImplementedError

    def versions(self):
        return {"numpy": np.__version__}


def l2n(x):
    n = np.linalg.norm(x, axis=1, keepdims=True)
    return (x / np.maximum(n, 1e-12)).astype(np.float32)


def dissolve_small(x, labels, centroids, floor):
    """Reassign the points of clusters smaller than `floor` to the nearest remaining
    centroid, then renumber the clusters 0..k'-1 and recompute the centroids.
    Returns (labels, centroids, n_dissolved). Used when a backend makes tiny clusters
    (P0: cuML k-means kept clusters of 2-8 pages)."""
    k = len(centroids)
    sizes = np.bincount(labels, minlength=k)
    small = sizes < floor
    if not small.any():
        return labels, centroids, 0
    keep = np.flatnonzero(~small)
    move = np.flatnonzero(small[labels])
    sims = x[move] @ centroids[keep].T
    labels = labels.copy()
    labels[move] = keep[np.argmax(sims, axis=1)]
    remap = np.full(k, -1, dtype=np.int64)
    remap[keep] = np.arange(len(keep))
    labels = remap[labels]
    cent = np.zeros((len(keep), x.shape[1]), dtype=np.float64)
    np.add.at(cent, labels, x)
    return labels, l2n(cent), int(small.sum())


def get(name, **opts):
    if name == "cpu":
        from .cpu import CpuBackend
        return CpuBackend(**opts)
    if name == "gpu":
        from .gpu import GpuBackend
        return GpuBackend(**opts)
    raise ValueError(f"unknown backend {name!r}")
