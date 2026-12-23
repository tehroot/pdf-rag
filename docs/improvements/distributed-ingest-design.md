# Distributed ingest and bulk-load mode: design

| | |
|---|---|
| Date | 2026-12-22 |
| Status | **Draft for review.** Nothing in this document is built. |
| Based on | [Trial of a second ingest service on big-dumb](second-ingest-service-on-big-dumb.md) |

## Goal

Today, each large ingest needs manual work: scripts on the server, settings that
one person remembers, and a second service that was copied by hand. This design
makes three things a normal part of the deployment:

1. **Worker role.** Any host can take ingest work, with one compose file and one
   settings file.
2. **Bulk-load mode.** One command starts it, one command ends it, and a check
   shows if the end step is complete.
3. **Recovery.** Failed jobs go back to the queue without duplicate data.

Not in scope: a move of main Qdrant to faster drives, Qdrant on more than one
host, more GPUs.

## What we measured

All values are from the DTIC ingest on 2026-12-22, 20-minute means.

| Setup | Pages/min | Store, s/page | A100 busy |
|---|---|---|---|
| C240 only, old Qdrant settings (25 min) | 547 | 0.92 | 53% / 59% |
| C240 + big-dumb, old settings, 18:05 | 681 | 1.42 / 1.68 | 76% / 84% |
| C240 + big-dumb, old settings, 18:25 | 707 | 1.07 / 1.03 | 86% / 79% |
| C240 + big-dumb, bulk-load settings, 18:54 | 708 | 0.13 / 0.13 | 99% / 98% |

- **The bulk-load settings removed the store limit.** The store time fell to
  about one eighth.
- **The A100s are now the limit, at about 710 pages per minute.**
- The text load was different between the runs (about 9,600 chunks per minute
  before, 1,300 after). It explains a part of the change in store time.

### The question to answer before we build the worker role

We did not measure the C240 alone with the bulk-load settings. A calculation says
that it can possibly fill the GPUs without help:

```
render 0.64 + embed about 0.5 + store 0.13 = about 1.3 s per page and worker
20 workers / 1.3 s = about 920 pages per minute, more than the GPU limit of 710
```

If a test confirms this, the worker role gives no higher page rate with the
present GPUs. It still has value for memory, for the replacement of a host, and
for more GPUs later. **Test: pause service 2 for 20 minutes and measure.**

## Part 1: worker role

### Architecture

```mermaid
flowchart TB
  RUN[Bulk runner] -->|submit| API

  subgraph C[Control host: C240]
    API[Ingest API<br/>one queue, leases, pause]
    PDF[(PDF files)]
    IMG[(Page images)]
    QM[(Main Qdrant)]
    QP[(Pooled Qdrant)]
    W1[Workers on the C240]
    API --- PDF
    API --- IMG
  end

  subgraph B[Any worker host, for example big-dumb]
    W2[Workers<br/>render, embed, store]
  end

  GPU[Embedders<br/>pages: A100, text: A4500]

  W2 -->|1. take a job, heartbeat| API
  API -->|2. PDF bytes| W2
  W2 -->|3. page images, text| GPU
  W2 -->|4. page images| API
  W2 -->|5. vectors| QM & QP
  W2 -->|6. complete or failed| API
  W1 -->|same protocol, local| API
  W1 --> GPU
  W1 --> QM & QP
```

### Decision 1: one shared queue, or one queue for each host

| | A. One queue for each host (the trial) | B. One shared queue, workers take jobs |
|---|---|---|
| Who divides the work | The runner, before the work starts | The workers, when they are free |
| A host stops | Its jobs wait until it returns | The leases expire, other hosts continue |
| Uneven load | Possible: 12,000 jobs on one host, 200 on the other | Not possible |
| Failed jobs, status, burn-down | One place for each host | One place |
| Protection against duplicate work | Claim list in a file | The lease |
| Code change | None | A lease API, and a remote version of `IngestQueue` |

**Recommendation: B.** The trial showed the problems of A on its first day: the
claim list, two status pages, a burn-down that missed one host, and 35 retries
that had to move to the other host because its queue was shorter.

The code is ready for this change. The worker uses only `take`, `markCompleted`,
`markFailed` and `requeueTransient` of `IngestQueue`. A second implementation of
those four calls can use HTTP.

| New endpoint | Purpose |
|---|---|
| `POST /internal/jobs/lease` | Take the next job. Returns the job and a lease of 5 minutes |
| `POST /internal/jobs/{id}/heartbeat` | Extend the lease |
| `POST /internal/jobs/{id}/complete`, `/fail`, `/requeue` | End the lease |
| `GET /internal/jobs/{id}/source` | The PDF bytes |
| `PUT /internal/pages/{kb}/{doc}/{page}` | Store one page image |

A lease that expires puts the job back with `retryCount + 1`, the same rule as the
crash recovery today. An answer from a worker with an expired lease is refused, so
two workers cannot complete the same job.

**Open problem: the document lock.** Today, a lock for each document ID prevents two
writers on the same document (`QdrantBackend.acquireDocLock`). It works only inside
one Java process. With several hosts, a slow worker can lose its lease and continue
to write, while the next worker deletes and writes the same document. Two rules
limit this:

- A worker checks its lease before the delete and before each upload. It stops if the
  lease is not valid.
- The page count check at the end (part 3) finds a document that is not complete.

A small time window between the check and the upload remains. The review must decide
if the page count check is sufficient for that.

### Decision 2: files through a network share, or through the API

| | A. Network share (NFS) | B. HTTP through the ingest API |
|---|---|---|
| New software | NFS server and client | None |
| Firewall | New NFS rule for each worker host | The API port only |
| Mount problems (stale mount, boot order) | Possible | None |
| Write access to `/tank` from the worker host | Yes, for page images | No |
| Extra load on the C240 | Low | Low: I estimate less than 10 MB/s at 710 pages/min |
| Code change | None | Two endpoints and a remote `PageImageStore` |

**Recommendation: B.** `PageImageStore` is already an interface, so a remote
version fits. A worker host then needs only URLs and keys, and no mounts.

This is different from the network share that we discussed before. If we want the
worker role quickly and with no code change, A is the faster way.

### Deployment

One new file, `docker-compose.worker.yml`, with the same image as the API:

```yaml
services:
  ingest-worker:
    image: pdf-rag-pdf-rag-http:${PDF_RAG_TAG:?set the same tag as the control host}
    env_file: [worker.env]          # keys, mode 0600, never in git
    environment:
      INGEST_ROLE: worker           # new: no public API, no local queue
      INGEST_CONTROL_URL: ${INGEST_CONTROL_URL:?}
      INGEST_QUEUE_WORKERS: ${INGEST_QUEUE_WORKERS:-10}
      JAVA_TOOL_OPTIONS: ${PDF_RAG_JAVA_TOOL_OPTIONS:--Xmx32g}
    mem_limit: ${WORKER_MEM_LIMIT:-44g}
    restart: unless-stopped
```

One settings file for each host, in git, without keys: `deploy/hosts/c240.env`,
`deploy/hosts/big-dumb.env`.

To add a host:

1. Install Docker, and copy the image with the same tag.
2. Create `worker.env` with the keys.
3. Start the compose file with the settings file of that host.
4. Check that the host is in `GET /ingest/workers`.

To remove a host: `POST /ingest/workers/{name}/drain`. The worker completes its
documents and takes no new ones. Then stop the container.

**Version rule:** the API refuses a worker with a different image tag. Two versions
that write different payloads into one collection are difficult to repair.

### Network access

| From | To | Port | Now |
|---|---|---|---|
| Worker host | Ingest API | 8080 | Open on the LAB network |
| Worker host | Main and pooled Qdrant, REST and gRPC | 16333 to 16336 | Trial proxy on the direct link only |
| Worker host | Embedders | 8100 to 8121 | Open on the direct link |

- The `/internal` endpoints need a token (`INGEST_WORKER_TOKEN`), because they can
  read source files and write page images.
- The Qdrant proxy becomes a service in the compose file of the control host. This
  avoids a restart of Qdrant to change its published ports.
- Port 18099 and the temporary file server disappear. Remove that firewall rule.

### Memory

A worker holds all pages of its PDF in memory today. This is the reason for the
heap failures and for the limit of 20 workers on the C240. The pipeline must
process a window of about 24 pages: render, embed, store, then the next window.

**Status 2026-12-22: written and tested on the branch, not deployed.** The setting is
`COLPALI_PAGE_WINDOW` (default 24, 0 = whole document). At the end, the worker compares the
page count in each Qdrant instance with the PDF. If a window fails, the worker removes the
stored part of the document. In a local test with a 600-page PDF and simulated services, the
window completed with a 256 MB heap. Without the window, the same heap failed.

**Shared GPU batches from several PDFs are not necessary.** Measured on one A100 replica
under load, 9 runs for each size: 0.44, 0.55, 0.49, 0.42 and 0.45 s per page for batches of
1, 2, 4, 8 and 12 pages. A small batch at the end of a PDF has no important cost.

This change is independent of the worker role, and it helps both hosts. It also
makes the memory for each worker nearly constant.

A failure in the middle of a document then leaves some pages stored. The retry
rule in part 3 handles this case.

## Part 2: bulk-load mode

### Why it is a mode

During a large load, Qdrant copies the same pages many times. The bulk-load
settings stop this. But if nobody restores the settings, new pages in main Qdrant
stay without an index and without compression. A mode has a start, an end, and a
visible state.

```mermaid
stateDiagram-v2
  [*] --> Normal
  Normal --> Starting: bulk start
  Starting --> Loading: old copies stopped, test write OK, resume
  Loading --> Ending: bulk end
  Ending --> Indexing: settings restored, resume
  Indexing --> Normal: all collections green
  Starting --> Normal: a step failed, settings restored
```

### Settings

| Store | Setting | Normal | Bulk load |
|---|---|---|---|
| Main, `<kb>_pages` | `indexing_threshold` (KB) | 20,000 | 200,000,000 |
| Main, `<kb>_pages` | `default_segment_number` | 18 | 100 |
| Main, `<kb>_pages` | `max_segment_size` (KB) | 100,000,000 | no change |
| Main, `<kb>` (text) | `indexing_threshold` (KB) | 20,000 | 200,000 |
| Pooled, `<kb>_pages_pooled` | all | | no change: visual search needs its index |

**Do not create a collection with `default_segment_number` 100.** Qdrant then makes
100 small segments immediately (tested on 1.19.2). Change the value only on a
collection that exists.

### Commands

`scripts/bulk_load.py start|status|end --kb dtic_archive`

| Step | `start` | `end` |
|---|---|---|
| 1 | Save the present settings to a state file | Read the state file |
| 2 | Make a ZFS snapshot of the Qdrant data | Make a ZFS snapshot |
| 3 | **Pause the queue, wait until no document is in work** | **Same** |
| 4 | Change the settings | Restore the settings from the state file |
| 5 | **Wait until the old copies have stopped** | Not necessary |
| 6 | Write and read one test point, then delete it | Same |
| 7 | Resume | Resume, then report progress until all collections are green |

**Steps 3 and 5 are lessons from today.** I changed the settings during the ingest.
Qdrant accepted the change in less than 1 second, but the last old copy needed 5
minutes to stop. In that time, some writes waited longer than 120 seconds, and 49
jobs failed. No confirmed data was lost.

The state is visible in three places: `bulk status`, a Grafana panel, and an alert.
The alert is active when the bulk-load mode is on and the queue is empty for more
than one hour.

**Estimate for the end step of the DTIC ingest:** about 4 TB to copy one time, 11 to
22 hours. This is a calculation from the present disk rates, not a measurement.

### Pause

The queue gets a persistent pause flag: `POST /ingest/pause` and `/ingest/resume`.
When it is set, a lease request returns no job. Documents in work continue to the
end. The runner reads the flag and submits nothing.

This replaces the present method, which makes the balancer report "not ready".

## Part 3: recovery

Today, a failed job stays failed. `max_retries` applies only after a crash of the
service. The C240 has more than 1,250 failed jobs, collected over several months.

| Failure | Seen on 2026-12-22 | Correction |
|---|---|---|
| Qdrant timeout or I/O error | Yes | Requeue with a delay, 3 times maximum |
| Upload larger than 32 MB: gRPC fails, then REST sends the same batch as JSON (41 MB) | Yes | Divide the batch in two for the REST path |
| Java heap space | Yes | Page window of 24 (part 1) |
| Damaged PDF | Yes | No retry. Report it |

`POST /ingest/jobs/{id}/retry`, and `POST /ingest/jobs/retry?kb=...&reason=...`.

**A retry keeps the same document ID.** The pipeline deletes the old pages of that
ID before it stores the new ones (`QdrantBackend.doVisualIngest`), so there are no
duplicates. The method that I
used today made a new ID, and needed a script to remove the old copy.

**A completed document must be complete.** Before a job becomes "completed", the
worker compares the number of stored pages in both Qdrant stores with the number
of pages in the PDF.

## Runner and monitoring

- The runner on the server is different from `scripts/bulk_ingest_runner.py` in this
  repository. The server version moves into the repository, with its test, and runs
  as an installed systemd unit.
- It has a list of file names in memory and does one full scan at the start and one
  before "DONE". This is active on the server since 18:29.
- With one shared queue, the claim list disappears.
- The dashboards and exporters are in the private repository
  `tehroot/pdf-ingest-grafana-dashboards`. Changes to panels, alerts and the burn-down
  are made there. This repository supplies only the API and the metrics that they read.
- The page burn-down reads the one queue, so it counts all hosts. Today it does not
  count service 2.
- New metrics for each worker host: documents in work, pages per minute, and seconds
  per page for render, embed and store.

## Order of work

Each step is useful without the next one.

| Step | Content | Needs a restart of | Why in this order |
|---|---|---|---|
| 0 | Test: C240 alone with the bulk-load settings | Nothing, pause of service 2 | Decides the priority of step 4 |
| 1 | Pause flag, retry endpoint, smaller REST batches | Ingest service | Removes the causes of today's failures |
| 2 | `bulk_load.py`, state file, alert (the alert and its panel are in the monitoring repository) | Nothing | **Needed before the end of the DTIC ingest, in about 2 days** |
| 3 | Page window of 24 (written, not deployed) | Ingest service | Memory limit and heap failures |
| 4 | Shared queue and worker role | Ingest service | Largest change |
| 5 | Remove the trial parts | Service 2 | After step 4 works |

If step 2 is not ready when the DTIC ingest ends, a person must restore the settings
by hand. The old values are in
`/srv/pdf-corpus/bd-trial/qdrant-optimizer-before-2026-12-22.json` on the C240.

Until step 4, service 2 can continue as it is now, with its own queue.

## Tests

| Test | Pass condition |
|---|---|
| Two workers take jobs at the same time | No job runs twice |
| Stop a worker with `kill -9` during a document | Another worker completes the document, correct page count, no duplicates |
| Late answer from an expired lease | Refused |
| Pause a worker until its lease expires, then continue it during the second attempt | Correct page count, no duplicates |
| `bulk start` during an active ingest | 0 failed jobs |
| Hard kill of Qdrant in bulk-load mode | All confirmed points are present (passed on a small copy, 2026-12-22) |
| `bulk end` | All segments indexed, settings equal to the state file (passed on a small copy) |
| Retry of a document with some pages stored | Correct page count, no duplicates |

## Risks

| Risk | Effect | Protection |
|---|---|---|
| The control host stops | All workers wait | Same as today: Qdrant is on that host too |
| The end step is forgotten | Slow search on new pages in main Qdrant | Visible state and alert |
| The pooled store has only one drive now | If it fails, visual search uses the slow path in main Qdrant, which has no index for new pages in bulk-load mode | The second drive is ordered. Add it before the end step |
| A worker with an old image | Mixed payloads | Version rule |
| The Qdrant write key is on each worker host | More places to protect | File mode 0600, direct link only |

## Questions for the review

1. **Queue:** one shared queue (recommended), or one queue for each host?
2. **Files:** through the API (recommended), or a network share?
3. **If step 0 shows that the C240 alone fills the GPUs, do we still build the worker
   role now, or later when more GPUs are available?**
   First reading, 2026-12-22 20:13 to 20:23, service 2 idle for almost all of the time: 749
   pages/min, A100s 93 % and 94 % busy, one of six replicas out of the pool for 150 s.
4. **When can the end step run?** Search is slower for about 11 to 22 hours.
5. **Old failed jobs:** retry all DTIC failures after step 1, and close the failures
   of the other knowledge bases?
