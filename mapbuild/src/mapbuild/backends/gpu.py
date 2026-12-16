"""GPU backend (big-dumb): FAISS GPU k-means if it works, else cuML k-means with a size
floor; cuML UMAP.

P0: FAISS gives even topics; cuML k-means keeps topics of 2-8 pages. So FAISS GPU is
preferred, and the cuML fallback dissolves clusters under `size_floor` (reported).
Select the card with CUDA_VISIBLE_DEVICES (P0: the A4500 is 4-5 x faster at k-means).
"""
import threading
import time

import numpy as np

from .base import Backend, dissolve_small, l2n


def _nvsmi_used(dev):
    """Used bytes of one card by nvidia-smi (PCI bus order index). For a venv without CuPy."""
    import subprocess
    out = subprocess.run(["nvidia-smi", "-i", str(dev), "--query-gpu=memory.used",
                          "--format=csv,noheader,nounits"], capture_output=True, text=True,
                         timeout=10).stdout.strip()
    return int(out) * 1024 * 1024


class _PeakMem:
    """Samples the device's used memory (whole card; other processes included).
    CuPy if present, else nvidia-smi on the first CUDA_VISIBLE_DEVICES entry (set
    CUDA_DEVICE_ORDER=PCI_BUS_ID so the index matches nvidia-smi)."""

    def __enter__(self):
        import os
        try:
            import cupy as cp
            self.read = lambda: (lambda f, t: t - f)(*cp.cuda.runtime.memGetInfo())
            self.interval = 0.1
        except ImportError:
            dev = (os.environ.get("CUDA_VISIBLE_DEVICES") or "0").split(",")[0]
            self.read = lambda: _nvsmi_used(dev)
            self.interval = 0.5
        self.before = self.peak = self.read()
        self.stop = threading.Event()
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()
        return self

    def _run(self):
        while not self.stop.is_set():
            self.peak = max(self.peak, self.read())
            time.sleep(self.interval)

    def __exit__(self, *a):
        self.stop.set()
        self.th.join()


def _faiss_gpu():
    try:
        import faiss
        return faiss if faiss.get_num_gpus() > 0 else None
    except Exception:  # noqa: BLE001 - no faiss or no GPU build: use cuML
        return None


class GpuBackend(Backend):
    name = "gpu"

    def __init__(self, size_floor=50, force_cuml=False, **_):
        self.size_floor = size_floor
        self.force_cuml = force_cuml

    def kmeans(self, x, k, seed, iters, weights=None):
        x = np.ascontiguousarray(x, dtype=np.float32)
        faiss = None if self.force_cuml else _faiss_gpu()
        with _PeakMem() as pm:
            t0 = time.perf_counter()
            if faiss is not None:
                km = faiss.Kmeans(x.shape[1], k, niter=iters, seed=seed, spherical=True, gpu=True,
                                  verbose=False, max_points_per_centroid=10**9,
                                  min_points_per_centroid=1)
                km.train(x, weights=None if weights is None else
                         np.ascontiguousarray(weights, dtype=np.float32))
                _, lab = km.index.search(x, 1)
                lab, cent = lab.ravel().astype(np.int64), np.asarray(km.centroids, np.float32)
                info = {"impl": "faiss.Kmeans spherical gpu", "dissolved": 0}
            else:
                import cupy as cp
                from cuml.cluster import KMeans
                km = KMeans(n_clusters=k, max_iter=iters, random_state=seed, init="k-means||")
                xg = cp.asarray(x)
                lab = cp.asnumpy(km.fit_predict(
                    xg, sample_weight=None if weights is None else cp.asarray(weights))).astype(np.int64)
                cent = l2n(cp.asnumpy(km.cluster_centers_))
                floor = self.size_floor if weights is None else 0  # no floor for the region level
                lab, cent, nd = dissolve_small(x, lab, cent, floor)
                info = {"impl": "cuml.KMeans + size floor", "size_floor": floor, "dissolved": nd}
            info["seconds"] = time.perf_counter() - t0
        info["gpu_peak_used_bytes"] = pm.peak
        info["gpu_used_before_bytes"] = pm.before
        return lab, cent, info

    def layout(self, x, seed, n_neighbors, min_dist, init=None):
        if init is not None:
            raise NotImplementedError("warm start (M3) is not wired for cuML UMAP yet")
        import cupy as cp
        from cuml.manifold import UMAP
        with _PeakMem() as pm:
            t0 = time.perf_counter()
            # Unit vectors: euclidean ranks neighbours exactly as cosine does, and
            # nn_descent supports it in every cuML version (P0).
            y = UMAP(n_neighbors=n_neighbors, min_dist=min_dist, metric="euclidean",
                     n_components=2, build_algo="nn_descent", random_state=seed
                     ).fit_transform(cp.asarray(np.ascontiguousarray(x, dtype=np.float32)))
            cp.cuda.Stream.null.synchronize()
            y = cp.asnumpy(y)
            secs = time.perf_counter() - t0
        return np.asarray(y, np.float32), {"impl": "cuml.UMAP nn_descent (euclidean on unit vectors)",
                                           "seeded": True, "seconds": secs,
                                           "gpu_peak_used_bytes": pm.peak}

    def versions(self):
        v = super().versions()
        for mod in ("cuml", "cupy", "faiss", "sklearn"):
            try:
                v[mod] = __import__(mod).__version__
            except Exception as e:  # noqa: BLE001
                v[mod] = f"unavailable: {e.__class__.__name__}"
        v["faiss_gpu"] = _faiss_gpu() is not None and not self.force_cuml
        import os
        v["cuda_visible_devices"] = os.environ.get("CUDA_VISIBLE_DEVICES")
        v["cuda_device_order"] = os.environ.get("CUDA_DEVICE_ORDER")
        try:
            import cupy as cp
            p = cp.cuda.runtime.getDeviceProperties(0)
            v["device"] = p["name"].decode() if isinstance(p["name"], bytes) else p["name"]
            v["sm_count"] = p["multiProcessorCount"]
        except Exception:  # noqa: BLE001 - no CuPy (FAISS venv): ask nvidia-smi
            import subprocess
            dev = (os.environ.get("CUDA_VISIBLE_DEVICES") or "0").split(",")[0]
            v["device"] = subprocess.run(["nvidia-smi", "-i", dev, "--query-gpu=name,pci.bus_id",
                                          "--format=csv,noheader"], capture_output=True,
                                         text=True, timeout=10).stdout.strip()
        return v
