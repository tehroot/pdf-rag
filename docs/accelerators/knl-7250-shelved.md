# Xeon Phi 7250 (Knights Landing) nodes: shelved

Status: **shelved 2026-12-08 (user)**. The hardware is not set up. The
user thinks the nodes are more interesting for FEM (EM analysis) than
for the vector search. This page keeps the analysis so that it is not
done again.

**Legend for numbers.** **[data sheet]** = Intel published values, not
checked on our nodes. **[estimate]** = a calculation or a judgement.
**[measured]** = measured on our hosts.

## 1. Hardware

- Two Intel S7200AP nodes (2U4N chassis) and two Xeon Phi 7250 are on
  the way. The user thinks about four nodes.
- The 7250 is a self-boot host CPU, not a PCIe card as the 7120P
  (Knights Corner, see [xeon-phi-architecture.md](xeon-phi-architecture.md)).
  It runs a normal Linux.

| | Xeon Phi 7250 [data sheet] |
|---|---|
| Cores | 68, 4 threads per core, 2 VPUs per core |
| Clock | 1.4 GHz base, 1.6 GHz turbo; lower under heavy AVX-512 (about 1.2 GHz, check on arrival) |
| AVX-512 | F, CD, ER, PF. **No BW, DQ, VL, VNNI, VPOPCNTDQ.** |
| Memory | 16 GB MCDRAM (about 400+ GB/s), DDR4-2400 6 channels (about 90 GB/s) |
| TDP | 215 W |

## 2. Peak f32 FMA

FMA per cycle per chip = 68 cores × 2 VPUs × 16 lanes = 2,176.

| Nodes | At 1.4 GHz | At about 1.2 GHz |
|---|---|---|
| 1 | 3.05 T FMA/s | 2.6 T FMA/s |
| 2 | 6.1 T FMA/s | 5.2 T FMA/s |
| 4 | 12.2 T FMA/s | 10.4 T FMA/s |

f64 is half. Reference: the C240 measured 3.0 T FMA/s f32 with
AVX-512, both sockets [measured, c240 bench 2026-10-11]. KNL reaches
about 70 % of peak in DGEMM [published results, not measured by us];
only with the data in MCDRAM.

The 7290 (72 cores, 1.5 GHz, 245 W) gives 1.13 × the 7250 peak and the
same MCDRAM speed. Not recommended: a further 7250 node gives more.

## 3. Fit for the query path: poor

- The `optg` rerank kernel (bits2, decided 2026-12-08) uses
  `VPDPBUSD` (AVX-512 VNNI) on byte data (AVX-512 BW). KNL has neither,
  so Qdrant uses its AVX2 path and the `optg` gain is lost. Knights Mill
  does not help: its `4VNNIW` is an int16 instruction.
- The HNSW walk follows pointers and needs fast single cores. A KNL
  core is much slower than a Cascade Lake core [estimate: 3–4 ×].
- 16 GB MCDRAM per node holds neither the bits2 `original` (47 GB) nor
  the int8 pooled copy (19 GB) of one collection.

Expected result [estimate]: slower per query; at most an extra
throughput node.

## 4. Fit for batch rescoring: good

Batch rescoring = jobs that score many query–page pairs with the exact
f32 vectors, where nobody waits for one answer:

1. **Exact ground truth (T2a idea):** full f32 MaxSim of each query
   against every page. One query against the full corpus is about
   1.17 B tokens × 32 query tokens × 320 dims ≈ 12 T FMA. A batch of 50
   queries reads the f32 `original` (1.5–2 TB) once; the read speed of
   the source, not the CPU, sets the time.
2. **Quality checks of production:** a sample of real queries, the
   exact answer offline, agreement of the bits2 rerank over time.
3. **Evaluation of new settings:** the reference for each new
   quantization, segment layout or model.

The C240 can do all of these too. The nodes only take the load off it.

## 5. Four nodes: 64 GB MCDRAM, in four blocks

The 64 GB is 4 × 16 GB, one block per node. The data is split in 4
shards; each node scores its pages and a merge combines the top-k
lists. Only the results go over the network.

| Data | Total | Per node (÷ 4) | Fits in 16 GB MCDRAM |
|---|---|---|---|
| int8 pooled | 19 GB | 4.8 GB | yes |
| bits2 `original` | 47 GB | 11.8 GB | yes, but the kernel runs slowly (no VNNI/BW) |
| f32 pooled | 78 GB | 19.5 GB | no |
| f32 `original` | about 2 TB | about 500 GB | no: streams from DDR4 or disk |

Power: 4 × 215 W for the CPUs; about 1.2–1.4 kW for a full chassis
[estimate].

## 6. If the work starts again

A short test on arrival, before any decision:

1. `cpuid` flags; which kernel path Qdrant selects.
2. STREAM: MCDRAM (flat mode) against DDR4.
3. The T1 kernel benchmark (dim 320, bits2), hot and cold.
4. Warm K3 with bits2 on a `tq50k` copy at 1, 8 and 32 clients against
   the C240 values (TD).
