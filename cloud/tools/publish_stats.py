#!/usr/bin/env python3
"""Publish sanitized cluster & query statistics snapshot to S3 for the public /status page.

Reads ONLY local Prometheus (127.0.0.1:9090), local server-search (/healthz), local Qdrant
collections (read-only), local map metadata, and aggregated counts from query-audit.jsonl.
NEVER publishes raw query text, IP addresses, internal hostnames, or host paths.

Writes to s3://$PDF_RAG_SITE_BUCKET/pages/_status/stats.json with
Cache-Control: public, max-age=30, must-revalidate.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PROM_URL = os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:9090").rstrip("/")
HEALTHZ_URL = os.environ.get("SEARCH_HEALTHZ_URL", "http://127.0.0.1:8085/healthz")
AUDIT_LOG = pathlib.Path(os.environ.get("QUERY_AUDIT_LOG", "/var/log/pdf-rag-search/query-audit.jsonl"))
MAP_CURRENT = pathlib.Path(os.environ.get("MAP_CURRENT_PATH", "/tank/map/current"))
QDRANT_MAIN_URL = os.environ.get("QDRANT_MAIN_URL", "http://127.0.0.1:6333").rstrip("/")
QDRANT_POOLED_URL = os.environ.get("QDRANT_POOLED_URL", "http://127.0.0.1:6335").rstrip("/")
QDRANT_ENV_FILE = pathlib.Path(os.environ.get("QDRANT_ENV_FILE", "/srv/pdf-rag/.env"))
BUCKET = os.environ.get("PDF_RAG_SITE_BUCKET", "pdf-rag-site-373569318586-us-east-1")
JOBS_TABLE = os.environ.get("PDF_RAG_JOBS_TABLE", "pdf-rag-jobs")
STATS_KEY = os.environ.get("STATS_S3_KEY", "pages/_status/stats.json")
OWNER_QUERY_STATS_ID = "s#query-stats"

# Map internal Prometheus instance labels to public-safe generic roles (never expose hostnames)
ROLE_LABELS = {
    "c240": "Search & Vector Node",
    "big-dumb": "GPU Compute Node",
}


def _http_json(url: str, headers: dict[str, str] | None = None, timeout: float = 4.0) -> tuple[int, Any]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, None
    except Exception:
        return 0, None


def prom_query(expr: str) -> list[dict[str, Any]]:
    url = f"{PROM_URL}/api/v1/query?query={urllib.parse.quote(expr)}"
    code, data = _http_json(url, timeout=5.0)
    if code != 200 or not isinstance(data, dict) or data.get("status") != "success":
        return []
    return data.get("data", {}).get("result", [])


def prom_by_instance(expr: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in prom_query(expr):
        inst = row.get("metric", {}).get("instance")
        val = row.get("value", [None, None])[1]
        if inst and val is not None:
            try:
                f = float(val)
                if f == f:  # not NaN
                    out[inst] = f
            except (ValueError, TypeError):
                pass
    return out


def read_qdrant_ro_key() -> str:
    if os.environ.get("QDRANT_READ_ONLY_API_KEY"):
        return os.environ["QDRANT_READ_ONLY_API_KEY"].strip()
    if QDRANT_ENV_FILE.is_file():
        try:
            for line in QDRANT_ENV_FILE.read_text().splitlines():
                line = line.strip()
                if line.startswith("QDRANT_READ_ONLY_API_KEY=") or line.startswith("QDRANT_API_KEY="):
                    val = line.split("=", 1)[1].strip().strip("'\"")
                    if val and line.startswith("QDRANT_READ_ONLY_API_KEY="):
                        return val
        except OSError:
            pass
    return ""


def collect_nodes() -> list[dict[str, Any]]:
    up_map = prom_by_instance('up{job="node"}')
    cpu_busy = prom_by_instance('100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[2m])))')
    cores = prom_by_instance('count by (instance) (node_cpu_seconds_total{mode="idle"})')
    load1 = prom_by_instance("node_load1")
    mem_total = prom_by_instance("node_memory_MemTotal_bytes")
    mem_avail = prom_by_instance("node_memory_MemAvailable_bytes")
    swap_total = prom_by_instance("node_memory_SwapTotal_bytes")
    swap_free = prom_by_instance("node_memory_SwapFree_bytes")
    disk_r = prom_by_instance('sum by (instance) (rate(node_disk_read_bytes_total{device=~"sd.*|nvme.*"}[2m])) / 1048576')
    disk_w = prom_by_instance('sum by (instance) (rate(node_disk_written_bytes_total{device=~"sd.*|nvme.*"}[2m])) / 1048576')
    uptime = prom_by_instance("time() - node_boot_time_seconds")

    # GPUs grouped by instance
    gpu_by_inst: dict[str, dict[str, dict[str, Any]]] = collections.defaultdict(dict)
    for metric_name, field, scale in [
        ("gpu_utilization_ratio", "util_pct", 100.0),
        ("gpu_memory_used_bytes", "mem_used_gb", 1.0 / (1024**3)),
        ("gpu_memory_total_bytes", "mem_total_gb", 1.0 / (1024**3)),
        ("gpu_temperature_celsius", "temp_c", 1.0),
        ("gpu_power_watts", "power_w", 1.0),
    ]:
        for row in prom_query(metric_name):
            m = row.get("metric", {})
            inst = m.get("instance")
            gpu_raw = m.get("gpu", "GPU")
            val = row.get("value", [None, None])[1]
            if not inst or val is None:
                continue
            try:
                f = float(val) * scale
            except (ValueError, TypeError):
                continue
            entry = gpu_by_inst[inst].setdefault(gpu_raw, {"_raw": gpu_raw})
            entry[field] = round(f, 2)

    nodes: list[dict[str, Any]] = []
    # Stable ordering: Search & Vector Node first, then GPU Compute Node
    ordered = [i for i in ("c240", "big-dumb") if i in up_map] + [
        i for i in sorted(up_map) if i not in ("c240", "big-dumb")
    ]
    for idx, inst in enumerate(ordered, 1):
        role = ROLE_LABELS.get(inst, f"Compute Node {idx}")
        mt = mem_total.get(inst)
        ma = mem_avail.get(inst)
        st = swap_total.get(inst)
        sf = swap_free.get(inst)
        mt_gb = round(mt / (1024**3), 1) if mt is not None else None
        ma_gb = round(ma / (1024**3), 1) if ma is not None else None
        mu_gb = round((mt - ma) / (1024**3), 1) if (mt is not None and ma is not None) else None
        st_gb = round(st / (1024**3), 1) if st is not None else None
        su_gb = round(max(0.0, st - sf) / (1024**3), 1) if (st is not None and sf is not None) else None

        gpus_raw = list(gpu_by_inst.get(inst, {}).values())
        gpus_out: list[dict[str, Any]] = []
        # Strip trailing 8-char GPU UUID suffix and number duplicates cleanly
        name_counts: dict[str, int] = collections.Counter(
            re.sub(r"\s+[0-9a-fA-F]{6,}$", "", g["_raw"]).strip() for g in gpus_raw
        )
        seen_names: dict[str, int] = collections.defaultdict(int)
        for g in sorted(gpus_raw, key=lambda x: x["_raw"]):
            clean = re.sub(r"\s+[0-9a-fA-F]{6,}$", "", g["_raw"]).strip() or "GPU"
            if name_counts[clean] > 1:
                seen_names[clean] += 1
                label = f"{clean} #{seen_names[clean]}"
            else:
                label = clean
            gpus_out.append({
                "name": label,
                "util_pct": round(g["util_pct"], 1) if "util_pct" in g else None,
                "mem_used_gb": round(g["mem_used_gb"], 1) if "mem_used_gb" in g else None,
                "mem_total_gb": round(g["mem_total_gb"], 1) if "mem_total_gb" in g else None,
                "temp_c": round(g["temp_c"], 1) if "temp_c" in g else None,
                "power_w": round(g["power_w"], 1) if "power_w" in g else None,
            })

        node_obj: dict[str, Any] = {
            "role": role,
            "up": up_map.get(inst, 0.0) >= 1.0,
            "uptime_seconds": int(uptime[inst]) if inst in uptime else None,
            "cpu_busy_pct": round(cpu_busy[inst], 1) if inst in cpu_busy else None,
            "load_1m": round(load1[inst], 2) if inst in load1 else None,
            "cpu_cores": int(round(cores[inst])) if inst in cores else None,
            "mem_used_gb": mu_gb,
            "mem_total_gb": mt_gb,
            "mem_avail_gb": ma_gb,
            "swap_used_gb": su_gb,
            "swap_total_gb": st_gb,
            "disk_read_mbs": round(disk_r[inst], 1) if inst in disk_r else None,
            "disk_write_mbs": round(disk_w[inst], 1) if inst in disk_w else None,
        }
        if gpus_out:
            node_obj["gpus"] = gpus_out
        nodes.append(node_obj)
    return nodes


def collect_queries() -> dict[str, Any]:
    now = dt.datetime.now(dt.timezone.utc)
    cut_24h = now - dt.timedelta(hours=24)
    cut_7d = now - dt.timedelta(days=7)

    total_logged = 0
    last_24h = 0
    last_7d = 0
    flagged_24h = 0
    blocked_24h = 0
    by_tier: dict[str, int] = collections.Counter()
    by_region: dict[str, int] = collections.Counter()
    hourly_counts: dict[str, int] = collections.Counter()

    if AUDIT_LOG.is_file():
        try:
            with AUDIT_LOG.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    total_logged += 1
                    ts_raw = rec.get("ts")
                    if not isinstance(ts_raw, str):
                        continue
                    try:
                        # Trim sub-microsecond nanoseconds for Python fromisoformat
                        ts_norm = re.sub(r"\.(\d{6})\d+", r".\1", ts_raw).replace("Z", "+00:00")
                        ts = dt.datetime.fromisoformat(ts_norm)
                    except ValueError:
                        continue
                    if ts >= cut_7d:
                        last_7d += 1
                    if ts >= cut_24h:
                        last_24h += 1
                        if rec.get("flagged"):
                            flagged_24h += 1
                        if rec.get("blocked"):
                            blocked_24h += 1
                        tier = str(rec.get("access_tier") or "public")
                        by_tier[tier] += 1
                        reg = str(rec.get("geo_region") or "Unknown")
                        by_region[reg] += 1
                        bucket = ts.strftime("%H:00")
                        hourly_counts[bucket] += 1
        except OSError:
            pass

    # Build contiguous 24-hour buckets ending at current UTC hour
    hourly_24h: list[dict[str, Any]] = []
    start_hour = (now - dt.timedelta(hours=23)).replace(minute=0, second=0, microsecond=0)
    for i in range(24):
        h = (start_hour + dt.timedelta(hours=i)).strftime("%H:00")
        hourly_24h.append({"hour": h, "count": hourly_counts.get(h, 0)})

    # Query latency from Prometheus Qdrant REST query histograms (24h rolling window, in ms)
    p50_ms = None
    p95_ms = None
    avg_ms = None
    for expr, name in [
        ('1000 * histogram_quantile(0.50, sum by (le) (rate(rest_responses_duration_seconds_bucket{endpoint=~".*/points/query.*"}[24h])))', "p50"),
        ('1000 * histogram_quantile(0.95, sum by (le) (rate(rest_responses_duration_seconds_bucket{endpoint=~".*/points/query.*"}[24h])))', "p95"),
        ('1000 * (sum(rate(rest_responses_duration_seconds_sum{endpoint=~".*/points/query.*"}[24h])) / clamp_min(sum(rate(rest_responses_duration_seconds_count{endpoint=~".*/points/query.*"}[24h])), 1e-9))', "avg"),
    ]:
        rows = prom_query(expr)
        if rows:
            try:
                v = float(rows[0]["value"][1])
                if v == v and v > 0:
                    if name == "p50":
                        p50_ms = round(v, 1)
                    elif name == "p95":
                        p95_ms = round(v, 1)
                    elif name == "avg":
                        avg_ms = round(v, 1)
            except (ValueError, TypeError, KeyError, IndexError):
                pass

    return {
        "total_logged": total_logged,
        "last_24h": last_24h,
        "last_7d": last_7d,
        "flagged_24h": flagged_24h,
        "blocked_24h": blocked_24h,
        "avg_ms_24h": avg_ms,
        "p50_ms_24h": p50_ms,
        "p95_ms_24h": p95_ms,
        "by_tier_24h": dict(by_tier),
        "by_region_24h": [{"region": k, "count": v} for k, v in by_region.most_common(8)],
        "hourly_24h": hourly_24h,
    }


def collect_services_and_corpus() -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    ro_key = read_qdrant_ro_key()
    q_hdrs = {"api-key": ro_key} if ro_key else {}

    hz_code, hz_body = _http_json(HEALTHZ_URL, timeout=3.0)
    hz_ready = hz_code == 200 and isinstance(hz_body, dict) and hz_body.get("ready") is True
    split_query = hz_body.get("split_query") if isinstance(hz_body, dict) else None
    map_gen = hz_body.get("map_generation") if isinstance(hz_body, dict) else None

    # Qdrant main (:6333)
    m_code, m_cols = _http_json(f"{QDRANT_MAIN_URL}/collections", headers=q_hdrs, timeout=3.0)
    main_up = m_code == 200 and isinstance(m_cols, dict)

    text_chunks = None
    visual_pages = None
    cols_green = None
    cols_total = None
    running_opts = 0

    if main_up:
        names = [c["name"] for c in m_cols.get("result", {}).get("collections", [])]
        cols_total = len(names)
        green = 0
        for col in names:
            c_code, c_info = _http_json(f"{QDRANT_MAIN_URL}/collections/{col}", headers=q_hdrs, timeout=3.0)
            if c_code == 200 and isinstance(c_info, dict):
                r = c_info.get("result", {})
                if r.get("status") == "green":
                    green += 1
                if col == "dtic_archive":
                    text_chunks = r.get("points_count")
                elif col == "dtic_archive_pages":
                    visual_pages = r.get("points_count")
        cols_green = green
    else:
        # Fallback to last known Prometheus metrics while primary Qdrant is restarting/recovering
        for expr, target in [
            ('last_over_time(pdfrag_kb_points{kb="dtic_archive",what="chunks"}[7d])', "text_chunks"),
            ('last_over_time(pdfrag_kb_points{kb="dtic_archive",what="pages"}[7d])', "visual_pages"),
            ('last_over_time(collections_total{qdrant="main"}[7d])', "cols_total"),
        ]:
            rows = prom_query(expr)
            if rows:
                try:
                    val = int(round(float(rows[0]["value"][1])))
                    if target == "text_chunks":
                        text_chunks = val
                    elif target == "visual_pages":
                        visual_pages = val
                    elif target == "cols_total":
                        cols_total = val
                except (ValueError, TypeError, KeyError, IndexError):
                    pass

    # Qdrant pooled (:6335)
    p_code, p_info = _http_json(f"{QDRANT_POOLED_URL}/collections/dtic_archive_pages_pooled", headers=q_hdrs, timeout=3.0)
    pooled_up = p_code == 200 and isinstance(p_info, dict)
    pooled_pages = None
    pooled_status = "offline"
    pooled_detail = "Unavailable"
    if pooled_up:
        pr = p_info.get("result", {})
        pooled_pages = pr.get("points_count")
        st = pr.get("status", "unknown")
        o_code, o_info = _http_json(f"{QDRANT_POOLED_URL}/collections/dtic_archive_pages_pooled/optimizations", headers=q_hdrs, timeout=3.0)
        p_run = len(o_info.get("result", {}).get("running", [])) if (o_code == 200 and isinstance(o_info, dict)) else 0
        running_opts += p_run
        if st == "green" and p_run == 0:
            pooled_status = "online"
            pooled_detail = f"{pooled_pages:,} pages · {pr.get('segments_count', '?')} segments" if pooled_pages else "Healthy"
        else:
            pooled_status = "degraded" if p_run > 0 else "online"
            pooled_detail = f"{pooled_pages:,} pages · {p_run} optimizing" if pooled_pages else f"status={st}"

    # Also check Prometheus running_optimizations across both Qdrants
    for row in prom_query("sum(collection_running_optimizations)"):
        try:
            running_opts = max(running_opts, int(float(row["value"][1])))
        except (ValueError, TypeError, KeyError, IndexError):
            pass

    # Map generation & public doc/page counts from /tank/map/<gen>/meta.json
    pub_docs = None
    pub_pages = None
    map_dir = None
    if MAP_CURRENT.is_file():
        try:
            gen_txt = MAP_CURRENT.read_text().strip()
            if gen_txt:
                map_gen = map_gen or gen_txt
                map_dir = MAP_CURRENT.parent / gen_txt
        except OSError:
            pass
    elif MAP_CURRENT.is_dir():
        map_dir = MAP_CURRENT
    if map_dir and (map_dir / "meta.json").is_file():
        try:
            meta = json.loads((map_dir / "meta.json").read_text())
            docs_meta = meta.get("docs")
            pub_docs = docs_meta.get("entries") if isinstance(docs_meta, dict) else meta.get("doc_count")
            pub_pages = meta.get("n_points") if isinstance(meta.get("n_points"), int) else meta.get("page_count")
            map_gen = map_gen or meta.get("generation")
        except Exception:
            pass

    # Fallback known counts if main Qdrant is currently mid-recovery
    services = [
        {
            "id": "qdrant_main",
            "label": "Primary Vector Index",
            "status": "online" if main_up else "recovering",
            "detail": (
                f"{text_chunks:,} text chunks · {cols_green}/{cols_total} collections green"
                if (main_up and text_chunks is not None)
                else "Index startup / WAL recovery in progress"
            ),
        },
        {
            "id": "qdrant_pooled",
            "label": "Visual Pooled Index (NVMe)",
            "status": pooled_status,
            "detail": pooled_detail,
        },
        {
            "id": "search_engine",
            "label": "Hybrid Search Engine",
            "status": "online" if hz_ready else ("degraded" if hz_code == 503 else "offline"),
            "detail": (
                f"Split visual query: {split_query}"
                if hz_ready
                else ("Waiting for primary vector index" if hz_code == 503 else "Unreachable")
            ),
        },
        {
            "id": "corpus_map",
            "label": "Corpus Map (CDN)",
            "status": "online",
            "detail": f"Generation {map_gen}" if map_gen else "Online",
        },
    ]

    if hz_ready and main_up and pooled_status == "online":
        overall = "online"
    elif not main_up and not hz_ready:
        overall = "offline"
    else:
        overall = "degraded"

    corpus = {
        "public_documents": pub_docs,
        "public_pages": pub_pages,
        "text_chunks": text_chunks,
        "visual_pages": visual_pages,
        "pooled_pages": pooled_pages,
        "map_generation": map_gen,
        "collections_green": cols_green,
        "collections_total": cols_total,
        "running_optimizations": running_opts,
    }
    return overall, services, corpus


def build_snapshots() -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (public_cluster_snapshot, owner_only_query_stats)."""
    overall, services, corpus = collect_services_and_corpus()
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    public_snap = {
        "generated_at": now_iso,
        "overall_status": overall,
        "services": services,
        "corpus": corpus,
        "nodes": collect_nodes(),
    }
    query_stats = collect_queries()
    query_stats["generated_at"] = now_iso
    return public_snap, query_stats


def upload_snapshot(snapshot: dict[str, Any], bucket: str, key: str) -> None:
    import boto3
    from botocore.config import Config

    s3 = boto3.client(
        "s3",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        config=Config(connect_timeout=5, read_timeout=15, retries={"mode": "standard", "max_attempts": 3}),
    )
    body = json.dumps(snapshot, separators=(",", ":")).encode("utf-8")
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType="application/json",
        CacheControl="public, max-age=30, must-revalidate",
    )


def publish_owner_query_stats(query_stats: dict[str, Any], table_name: str) -> None:
    """Write owner-only query statistics to DynamoDB (never public S3)."""
    import boto3
    from botocore.config import Config

    ddb = boto3.client(
        "dynamodb",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        config=Config(
            connect_timeout=5,
            read_timeout=15,
            retries={"mode": "standard", "max_attempts": 3},
            account_id_endpoint_mode="disabled",
        ),
    )
    ddb.update_item(
        TableName=table_name,
        Key={"id": {"S": OWNER_QUERY_STATS_ID}},
        UpdateExpression="SET #d = :d, updated_at = :u",
        ExpressionAttributeNames={"#d": "data"},
        ExpressionAttributeValues={
            ":d": {"S": json.dumps(query_stats, separators=(",", ":"))},
            ":u": {"S": str(query_stats.get("generated_at", ""))},
        },
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Publish cluster & owner-only query stats snapshots.")
    ap.add_argument("--dry-run", action="store_true", help="Print JSON to stdout instead of uploading")
    ap.add_argument("--bucket", default=BUCKET)
    ap.add_argument("--key", default=STATS_KEY)
    ap.add_argument("--table", default=JOBS_TABLE)
    args = ap.parse_args()

    public_snap, query_stats = build_snapshots()
    if args.dry_run:
        print(json.dumps({"public": public_snap, "owner_only_queries": query_stats}, indent=2))
        return 0
    upload_snapshot(public_snap, args.bucket, args.key)
    publish_owner_query_stats(query_stats, args.table)
    print(
        f"uploaded s3://{args.bucket}/{args.key} + ddb://{args.table}/{OWNER_QUERY_STATS_ID} "
        f"overall={public_snap['overall_status']} nodes={len(public_snap['nodes'])}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
