"""T0 step 6: time one float32 matrix product of the T2a scan shape.

Shape: 200,000 page tokens x 320 dims, times the 820 query tokens
(transposed). This is one block of the full-MaxSim scan in T2a, so the
time tells us if the compute or the disk read sets the scan time.

Set OPENBLAS_NUM_THREADS to choose the thread count.
"""
import os
import time

import numpy as np

N_TOK, DIM, N_Q = 200_000, 320, 820

rng = np.random.default_rng(0)
T = rng.standard_normal((N_TOK, DIM), dtype=np.float32)  # page tokens
Q = rng.standard_normal((N_Q, DIM), dtype=np.float32)    # query tokens

G = T @ Q.T  # warm-up: starts the thread pool and touches the pages of G

best = float("inf")
for _ in range(5):
    t0 = time.perf_counter()
    G = T @ Q.T
    best = min(best, time.perf_counter() - t0)

fma = N_TOK * DIM * N_Q  # one multiply-add per (token, dim, query token)
threads = os.environ.get("OPENBLAS_NUM_THREADS", "default")
print(f"threads={threads:>7}  best {best * 1e3:7.1f} ms  "
      f"{fma / best / 1e12:5.2f} T FMA/s  ({2 * fma / best / 1e12:5.2f} TFLOP/s)")
