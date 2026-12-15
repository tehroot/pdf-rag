#!/usr/bin/env python3
"""P0 map build benchmark: k-means (2 levels) + UMAP on one target.

The same job on each target; only --backend changes:
  cpu : FAISS CPU k-means + umap-learn        (C240, 2 x Gold 6252)
  gpu : cuML KMeans + cuML UMAP               (big-dumb: CMP 170HX or A4500, by --device)

Input: --data random (N random unit vectors, 320 dims, no cluster structure: timing only)
       or --data <file.npy> (page summaries exported by p0_export_sample.py: timing + quality).
Output: one JSON line per run on stdout and appended to --out.
Reads no Qdrant, writes nothing except --out (and the 2-D layout if --save-layout).
"""
import argparse, json, math, os, platform, resource, socket, sys, time

import numpy as np


def l2n(x):
    n = np.linalg.norm(x, axis=1, keepdims=True)
    return (x / np.maximum(n, 1e-12)).astype(np.float32)


def load(args):
    if args.data == "random":
        rng = np.random.default_rng(args.seed)
        return l2n(rng.standard_normal((args.n, args.dim), dtype=np.float32))
    x = np.load(args.data, mmap_mode="r")
    if args.n and args.n < len(x):
        x = x[: args.n]
    return l2n(np.asarray(x, dtype=np.float32))


def knn_preservation(x_hi, y_lo, n_eval, k, seed):
    """Share of each point's k nearest neighbours (cosine, high-dim, exact) that are
    also among its k nearest in the 2-D layout. Sample of n_eval points vs all points."""
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(x_hi), size=min(n_eval, len(x_hi)), replace=False)
    hits = 0
    for start in range(0, len(idx), 1000):
        q = idx[start:start + 1000]
        s_hi = x_hi[q] @ x_hi.T                       # cosine (unit vectors)
        s_hi[np.arange(len(q)), q] = -np.inf
        nn_hi = np.argpartition(-s_hi, k, axis=1)[:, :k]
        d_lo = ((y_lo[q, None, :] - y_lo[None, :, :]) ** 2).sum(-1)
        d_lo[np.arange(len(q)), q] = np.inf
        nn_lo = np.argpartition(d_lo, k, axis=1)[:, :k]
        hits += sum(len(set(a) & set(b)) for a, b in zip(nn_hi, nn_lo))
    return hits / (len(idx) * k)


def run_cpu(x, k1, k2, args, t):
    import faiss
    faiss.omp_set_num_threads(args.threads)
    t0 = time.perf_counter()
    km = faiss.Kmeans(x.shape[1], k1, niter=args.iters, seed=args.seed, spherical=True,
                      verbose=False, max_points_per_centroid=10**9)
    km.train(x)
    _, lab = km.index.search(x, 1)
    t["kmeans_topics_s"] = time.perf_counter() - t0
    cent = km.centroids
    t0 = time.perf_counter()
    km2 = faiss.Kmeans(x.shape[1], k2, niter=args.iters, seed=args.seed, spherical=True)
    km2.train(cent)
    t["kmeans_regions_s"] = time.perf_counter() - t0
    y = None
    if not args.no_umap:
        import umap
        os.environ.setdefault("NUMBA_NUM_THREADS", str(args.threads))
        t0 = time.perf_counter()
        # random_state=None keeps umap-learn multi-threaded (a fixed seed forces 1 thread).
        y = umap.UMAP(n_neighbors=15, min_dist=0.1, metric="cosine", n_components=2,
                      low_memory=True, n_jobs=args.threads).fit_transform(x)
        t["umap_s"] = time.perf_counter() - t0
    return lab.ravel(), cent, y


def run_gpu(x, k1, k2, args, t):
    import threading
    import cupy as cp
    from cuml.cluster import KMeans
    cp.cuda.Device(0).use()            # --device is applied via CUDA_VISIBLE_DEVICES
    # cuML allocates through RMM, not the CuPy pool: sample the device's used memory
    # instead (whole card; other processes on it are included).
    free0, total = cp.cuda.runtime.memGetInfo()
    peak = {"used": total - free0}
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            f, _ = cp.cuda.runtime.memGetInfo()
            peak["used"] = max(peak["used"], total - f)
            time.sleep(0.1)

    th = threading.Thread(target=sample, daemon=True)
    th.start()
    t["gpu_used_before_bytes"] = total - free0
    xg = cp.asarray(x)
    t0 = time.perf_counter()
    km = KMeans(n_clusters=k1, max_iter=args.iters, random_state=args.seed, init="k-means||")
    lab = km.fit_predict(xg)
    cp.cuda.Stream.null.synchronize()
    t["kmeans_topics_s"] = time.perf_counter() - t0
    cent = cp.asnumpy(km.cluster_centers_)
    t0 = time.perf_counter()
    KMeans(n_clusters=k2, max_iter=args.iters, random_state=args.seed).fit(cp.asarray(l2n(cent)))
    cp.cuda.Stream.null.synchronize()
    t["kmeans_regions_s"] = time.perf_counter() - t0
    y = None
    if not args.no_umap:
        from cuml.manifold import UMAP
        t0 = time.perf_counter()
        # Unit vectors: euclidean ranks neighbours exactly as cosine does, and it is
        # the metric that cuML's nn_descent graph build supports in every version.
        y = UMAP(n_neighbors=15, min_dist=0.1, metric="euclidean", n_components=2,
                 build_algo="nn_descent").fit_transform(xg)
        cp.cuda.Stream.null.synchronize()
        t["umap_s"] = time.perf_counter() - t0
        y = cp.asnumpy(y)
    stop.set()
    th.join()
    t["gpu_peak_used_bytes"] = peak["used"]
    return cp.asnumpy(lab).ravel(), cent, y


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["cpu", "gpu"], required=True)
    ap.add_argument("--target", required=True, help="label, e.g. c240-cpu, cmp170hx, a4500")
    ap.add_argument("--data", default="random")
    ap.add_argument("--n", type=int, default=1_000_000)
    ap.add_argument("--dim", type=int, default=320)
    ap.add_argument("--k1", type=int, default=0, help="topics; 0 = round(sqrt(N))")
    ap.add_argument("--k2", type=int, default=40, help="regions")
    ap.add_argument("--iters", type=int, default=20)
    ap.add_argument("--threads", type=int, default=48)
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--no-umap", action="store_true")
    ap.add_argument("--eval", type=int, default=5000, help="points for kNN preservation")
    ap.add_argument("--save-layout", default="")
    ap.add_argument("--out", default="p0_results.jsonl")
    args = ap.parse_args()

    t = {}
    t0 = time.perf_counter()
    x = load(args)
    t["load_s"] = time.perf_counter() - t0
    k1 = args.k1 or int(round(math.sqrt(len(x))))
    lab, cent, y = (run_cpu if args.backend == "cpu" else run_gpu)(x, k1, args.k2, args, t)

    sizes = np.bincount(lab, minlength=k1)
    cent_n = l2n(cent)
    inertia = float(np.mean(1.0 - np.einsum("ij,ij->i", x, cent_n[lab])))  # mean cosine distance
    q = {"k1": k1, "k2": args.k2, "mean_cos_dist_to_centroid": inertia,
         "size_min": int(sizes.min()), "size_median": int(np.median(sizes)),
         "size_max": int(sizes.max()), "empty_clusters": int((sizes == 0).sum())}
    if y is not None and args.data != "random":
        t1 = time.perf_counter()
        q["knn15_preservation"] = knn_preservation(x, y, args.eval, 15, args.seed)
        t["eval_s"] = time.perf_counter() - t1
    if y is not None and args.save_layout:
        np.save(args.save_layout, y.astype(np.float32))

    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "host": socket.gethostname(),
           "target": args.target, "backend": args.backend, "data": args.data, "n": len(x),
           "dim": x.shape[1], "threads": args.threads if args.backend == "cpu" else None,
           "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
           "python": platform.python_version(), "times": t, "quality": q,
           "peak_rss_gb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6}
    line = json.dumps(rec)
    print(line)
    with open(args.out, "a") as f:
        f.write(line + "\n")


if __name__ == "__main__":
    sys.exit(main())
