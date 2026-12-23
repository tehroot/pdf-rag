# Second ingest service on big-dumb

| | |
|---|---|
| Date | 2026-12-22 |
| Status | **Comparison complete: +24% pages per minute.** After the change of the Qdrant settings on the same evening, the GPUs became the limit. See the [permanent design](distributed-ingest-design.md). |
| Question | Does the total page rate increase if big-dumb does a part of the render work? |

## Why

The A100 cards wait for work. Each ingest worker does its three steps one after
the other for the whole PDF: render, embed, store. Only the embed step uses the
GPU.

Time per page for one worker on the C240, 2026-12-22, 14:40 to 15:16 EST:

| Step | Seconds per page | Share | Where |
|---|---|---|---|
| Render | 0.66 | 31% | C240 CPU |
| Embed | 0.40 | 19% | A100 cards on big-dumb |
| Store | 1.07 | 50% | Qdrant on the C240 |

More workers keep the GPUs busy, but each worker holds all pages of its PDF in
memory. With 24 workers, the available memory on the C240 fell to 14 GiB, so the
service returned to 20 workers. big-dumb had about 98 GB available and 84% idle
CPU.

## Architecture

Green parts are new. Grey parts are the same as before.

```mermaid
flowchart TB
  subgraph C[C240]
    RUN[Ingest runner<br/>120 PDFs per round]
    PDF[(PDF files, tank)]
    I1[Ingest service 1<br/>20 workers, own queue<br/>split text, render pages]
    LB1[Balancer 1]
    IMG1[(Page images, tank)]
    FS[Temporary file server<br/>port 18099, new firewall rule]
    PX[Qdrant proxy<br/>ports 16333 to 16336]
    subgraph Q[Qdrant: the shared step]
      QM[(Main<br/>text + full page vectors)]
      QP[(Pooled<br/>small page vectors)]
    end
  end

  subgraph B[big-dumb]
    I2[Ingest service 2<br/>10 workers, own queue<br/>split text, render pages]
    CP[(Copy of 281 PDFs)]
    LB2[Balancer 2]
    IMG2[(Page images<br/>copy to tank later)]
    GPU[6 page embedders<br/>2x A100]
    TXT[Text embedder<br/>A4500]
  end

  RUN --> I1
  PDF --> I1
  I1 -->|page images| LB1 --> GPU
  I1 -->|text chunks| TXT
  I1 --> IMG1
  I1 -->|vectors| QM & QP

  PDF -.->|once, 10 Gbit link| FS -.-> CP
  CP --> I2
  I2 -->|page images, local| LB2 --> GPU
  I2 -->|text chunks, local| TXT
  I2 --> IMG2
  I2 -->|vectors, 10 Gbit link| PX --> QM & QP

  classDef new fill:#d5f0d5,stroke:#2e7d32,color:#000
  classDef old fill:#eeeeee,stroke:#777777,color:#000
  class FS,PX,I2,CP,LB2,IMG2 new
  class RUN,PDF,I1,LB1,IMG1,QM,QP,GPU,TXT old
```

| Step | Before | With the trial |
|---|---|---|
| Split text, render pages | C240 only | Both hosts, each for its own PDFs |
| Embed pages and text | big-dumb GPUs | Same GPUs, now with two sources of work |
| Store vectors, build HNSW | C240 | **Same, no change** |
| Page images to the GPUs | Through the 10 Gbit link | Local for service 2 |
| Queue | One | Two, with no common PDFs |

The trial adds a second path for the render work, but both paths end in the same
two Qdrant stores. If the stores have free capacity, the total rate increases. If
they do not, the 30 workers only wait longer there.

## New parts

| Part | Host | Location | Notes |
|---|---|---|---|
| Ingest service 2 | big-dumb | `/srv_big/pdf-rag-ingest2/docker-compose.yml`, container `pdf-rag-ingest2` | Image `pdf-rag-pdf-rag-http:e4880ba`, the same as service 1. 10 workers, `-Xmx32g`, API on `10.250.0.2:8180` |
| Balancer 2 | big-dumb | `deploy/colpali-lb.conf` in the same folder | Copy of the C240 balancer configuration |
| Qdrant forwarders | big-dumb | `link-main.conf`, `link-pooled.conf` | Keep the host names `qdrant` and `qdrant-pooled`, so the service settings stay the same |
| Qdrant proxy | C240 | Container `pdf-rag-qdrant-link`, `/srv/pdf-corpus/bd-trial/link.conf` | Main: 16333 (REST), 16334 (gRPC). Pooled: 16335, 16336. Published on `10.250.0.1` only |
| File server | C240 | User unit `bdt-http`, port 18099 | Stops by itself after 30 minutes |
| Firewall rule | C240 | `/etc/nftables.conf` | TCP 18099, only from `10.250.0.2` on `eno1`. Backup: `.bak-2026-12-22` |
| Claim list | C240 | `/srv/pdf-corpus/ingest/claimed.txt` | The 281 PDFs of the trial. The runner does not read this file yet |

The service needs the Qdrant write key. The key is in `ingest.env` on big-dumb
(mode 0600). Do not commit that file.

The document ID comes from the absolute path of the PDF. The copies on big-dumb
therefore have the same path below `/host` as the staging links on the C240.

## Results

### First check

One 10-page PDF: 10 of 10 pages are in the main store and in the pooled store.

Seconds per page. The big-dumb column is from the first 3 minutes and only 33
pages, so it is an indication, not a result.

| Step | C240, 17:31 to 18:01 | big-dumb, first 3 minutes |
|---|---|---|
| Render | 0.74 | 0.26 |
| Embed | 0.40 | 0.33 |
| Store | 1.02 | 1.81 |

### Comparison over 20 minutes

Before: 17:35 to 18:00 EST, service 1 only. Trial: 18:05 to 18:25, both services.

| | Before | Trial | Change |
|---|---|---|---|
| Total pages per minute (Qdrant count) | 547 | 681 | +24% |
| Service 1, pages per minute | about 548 | 451 | -18% |
| Service 2, pages per minute | 0 | 222 | |
| A100 busy | 53% / 59% | 76% / 84% | |
| Text chunks per minute | 5,722 | 7,153 | +25% |
| Service 1, store, seconds per page | 0.92 | 1.42 | +54% |
| Service 2, store, seconds per page | | 1.68 | |
| Service 2, render, seconds per page | | 0.25 (C240: 0.73) | |
| Failed jobs | 0 | 0 | |

50% more workers gave 24% more pages, and the store step became slower on both
hosts. The shared store is thus a large part of the limit.

Limits of this result: it is one comparison. The rate of service 1 alone changed
between about 470 and 730 pages per minute on the same day. The first 10 minutes
of the trial included the text work of both services (508 pages per minute); the
second 10 minutes included only the text work of service 1 (839).

### Drives below the stores

25-second sample during the trial:

| | Main Qdrant (`tank`, 4 spinning disks) | Pooled Qdrant (`md127`, NVMe) |
|---|---|---|
| Busy | 69% to 80% | about 1% |
| Time for one read | 32 to 55 ms | 0.2 ms |
| Time for one write | 28 to 42 ms | 0.6 ms |

The spinning disks below main Qdrant are the probable limit. Segment merges and
synchronous writes are the two possible causes. Neither is proved.

## Decision rule

- **The total page rate increases:** keep the design and add workers on big-dumb.
  The A100 limit is about 800 pages per minute (an estimate: 703 pages per minute
  at 87% busy).
- **The total page rate does not increase:** Qdrant is the limit. Examine its
  merge and optimizer settings before any other change.

## Changes necessary for permanent use

1. A read-only share replaces the PDF copy and the temporary file server.
2. Service 2 writes its page images directly to `/tank/page-images` on the C240.
3. The runner sends PDFs to both services, and it reads the claim list.
4. The page burn-down in Grafana (`exporter/page_progress.py` in
   `tehroot/pdf-ingest-grafana-dashboards`) also reads the queue of service 2. At present it
   counts the trial PDFs as "waiting".

## Removal

1. Let service 2 complete its queue. A stop during a document starts that
   document again from page 1.
2. Copy `/srv_big/pdf-rag-ingest2/page-images` to `/tank/page-images`. Until then,
   search finds these pages but cannot show their images.
3. Stop the compose project on big-dumb, and delete `ingest.env`.
4. Remove the container `pdf-rag-qdrant-link` and the firewall rule on the C240.
