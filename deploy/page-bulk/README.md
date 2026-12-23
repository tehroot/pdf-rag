# Bulk page cache: how to run it

Plan: [docs/plans/page-cache-bulk-v1.md](../../docs/plans/page-cache-bulk-v1.md). This folder
holds the run procedure for steps B3–B5. **Nothing here runs without the user's go for that
step**, and nothing runs on the C240 while it must stay unloaded (for example a freeze).

```mermaid
flowchart LR
  MAC["Mac: pages.tsv (map) + existing.tsv (S3 listing)"] --> PB
  subgraph C240
    PS[("/tank/page-images (read only)")] --> PB["PageBulk<br/>(server-search image, --network none)"]
    PB -->|"&lt;doc&gt;.&lt;page&gt;.256.png"| SP[("/srv/page-bulk/spool")]
    SP --> UP["pdf-rag-page-bulk-upload<br/>(systemd-run, own IAM user)"]
    UP -->|"PAUSE / STOP / DONE files"| SP
    PR["Prometheus 127.0.0.1:9090"] --> UP
    UP --> CK[("checkpoint.tsv<br/>key, VersionId, sha256, bytes")]
  end
  UP -->|"PUT If-None-Match: *"| S3[("site bucket pages/")]
```

| Part | Code |
|---|---|
| Copies (the same `PageScale` code and JDK as the live page route) | `server-search/.../bulk/PageBulk.java` |
| Upload, throttle, window, pause rules, checkpoint | `cloud/src/pdfrag_cloud/pagebulk.py` (`pdf-rag-page-bulk-upload`) |
| Page list from the map | `deploy/page-bulk/pages_from_map.py` |

## Files on the C240

`/srv/page-bulk/` (root-owned, on the boot SSD; about 400 MB of spool at most):

| File | What |
|---|---|
| `pages.tsv` | the manifest: `doc_id<TAB>page` |
| `existing.tsv` | the S3 listing of `pages/` before the run (`key<TAB>size`) |
| `spool/` | complete copies; `PAUSE`, `STOP`, `DONE`; `missing.tsv`, `failed.tsv` |
| `checkpoint.tsv` | one line per upload: key, VersionId, SHA-256, bytes. Also `--skip` input and the rollback list |
| `checkpoint.tsv.exists` / `.failed` | keys that S3 already had (412) / that failed |
| `/etc/pdf-rag/page-bulk.env` | root:root 0600: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `PDF_RAG_SITE_BUCKET` of the bulk IAM user (B2). Never in the repo |

## Before a run (on the Mac)

```bash
# page list from the published map generation (here the local copy of map/g1)
python3 -I deploy/page-bulk/pages_from_map.py <map>/g1/pages > pages.tsv
# keys that exist now (admin SSO; LIST only)
aws s3api list-objects-v2 --bucket "$SITE_BUCKET" --prefix pages/ \
    --query 'Contents[].[Key,Size]' --output text > existing.tsv
```

Copy both to `/srv/page-bulk/` on the C240.

## B3: dry run and byte identity (no upload)

```bash
docker run --rm --network none --cpus 1 -m 1g \
  -v /tank/page-images:/pages:ro -v /srv/page-bulk:/work \
  --entrypoint java pdf-rag-server-search:latest -Xmx768m \
  -cp '/app/app/*:/app/lib/main/*' org.hayden.search.bulk.PageBulk \
  --root /pages --kb dtic_archive --width 256 --manifest /work/pages.tsv \
  --dry-run --limit 1000
# byte identity: reference copies from S3 as /srv/page-bulk/ref/<doc>-<page>.png, then
#   ... --manifest /work/ref-pages.tsv --verify-dir /work/ref      (exit 1 on any difference)
```

The image must contain `PageBulk` (an image built from a commit with this folder).
Checked on 2026-12-17 on the Mac (amd64 JRE container, M0b sample): 1,020 copies, 20 of 20
byte-identical to the S3 copies.

## B4/B5: pilot and full run (each with the user's go)

1. ZFS (decision K4; its own go): `zfs set primarycache=metadata secondarycache=metadata tank/page-images`.
2. PageBulk, in a systemd unit, so it does not depend on the ssh session:

   ```bash
   systemd-run --unit=page-bulk-render --collect \
     docker run --rm --name page-bulk-render --network none --cpus 1 -m 1g \
       -v /tank/page-images:/pages:ro -v /srv/page-bulk:/work \
       --entrypoint java pdf-rag-server-search:latest -Xmx768m \
       -cp '/app/app/*:/app/lib/main/*' org.hayden.search.bulk.PageBulk \
       --root /pages --kb dtic_archive --width 256 --manifest /work/pages.tsv \
       --spool /work/spool --skip /work/existing.tsv --skip /work/checkpoint.tsv \
       [--limit 1000]          # the pilot
   ```

3. The uploader, from its own venv (not the search worker's venv, so the live worker does not
   change): `/opt/pdf-rag-page-bulk/.venv`, made like the worker's
   (`deploy/search-worker/requirements.txt`, then the `cloud` package of this commit).

   ```bash
   systemd-run --unit=page-bulk-upload --collect -p EnvironmentFile=/etc/pdf-rag/page-bulk.env \
     -p MemoryMax=256M -p Nice=19 \
     /opt/pdf-rag-page-bulk/.venv/bin/pdf-rag-page-bulk-upload \
       --spool /srv/page-bulk/spool --checkpoint /srv/page-bulk/checkpoint.tsv \
       --rate-mbit 7 --window 01:00-07:00
   ```

4. Watch the c240mon dashboard "C240 overview" (source: `c240-extras.json` in the private
   repository `tehroot/pdf-ingest-grafana-dashboards`). Stop both at any time:
   `touch /srv/page-bulk/spool/STOP` (remove it before the next start).
5. Resume: start both again. PageBulk skips the keys in `checkpoint.tsv` and the copies
   already in the spool; the uploader takes the spool as it is.
6. After the run: `zfs set primarycache=all secondarycache=all tank/page-images`.

Pause rules (uploader, every 30 s; a pause holds 5 min after the last trip; Prometheus down =
pause): Qdrant requests > 2/s, tank HDD read await > 20 ms, tank HDD utilisation > 40 %,
`eno2` transmit above the upload rate + 10 Mbit/s, load1 > 24, swap > 1 GiB. Tune the
Qdrant threshold to the night baseline in the dry run.

## Checks (plan §3.6)

- `wc -l checkpoint.tsv` = the new objects in a fresh S3 listing.
- 20 random keys through CloudFront: 200, `image/png`, `immutable`, the SHA-256 of the
  checkpoint.
- The web shows pilot pages with no `/api/page` call.

## Rollback

From the Mac (admin SSO), with the checkpoint copied back:

```bash
# batches of 1,000: {"Objects":[{"Key":..., "VersionId":...}], "Quiet": true}
cut -f1,2 checkpoint.tsv | split -l 1000 - batch.
for b in batch.*; do
  python3 -c 'import json,sys; print(json.dumps({"Objects":[{"Key":k,"VersionId":v} for k,v in (l.rstrip("\n").split("\t") for l in open(sys.argv[1]))],"Quiet":True}))' "$b" > "$b.json"
  aws s3api delete-objects --bucket "$SITE_BUCKET" --delete "file://$b.json"
done
```

A delete with the VersionId removes that version, with no delete marker. Keys that the
worker made are not in the checkpoint and stay.
