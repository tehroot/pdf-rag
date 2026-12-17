"""ownerlog: the owner query-log view, V0 (docs/plans/owner-query-log-v1.md).

    ownerlog run     [--data DIR]   sync + build + report
    ownerlog sync    [--data DIR] [--profile pdf-rag] [--bucket NAME]
    ownerlog build   [--data DIR] [--asof ISO] [--include-owner] [--top N] [--map-dir DIR]
    ownerlog report  [--data DIR]
    ownerlog serve   [--data DIR] [--port 8766]   the exports for the web/ dev server (127.0.0.1 only)

S3: read only (LIST, GET). Output: counts only; query text goes to the data folder only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import aggregate, datadir, records, report


def _s3(profile: str):
    import boto3

    return boto3.Session(profile_name=profile).client("s3")


def cmd_sync(a, data: Path) -> None:
    from . import sync

    s3 = _s3(a.profile)
    bucket = a.bucket or sync.find_site_bucket(s3)
    r = sync.sync_log(s3, bucket, data)
    print(f"sync: listed {r['listed']}, new {r['new']}, refused {r['refused']}")
    for g in r["map_generations"]:
        m = sync.sync_map(s3, bucket, data, g)
        print(f"map {g}: {m['fetched']} files fetched")


def _asof(a) -> float:
    if not a.asof:
        return time.time()
    t = dt.datetime.fromisoformat(a.asof)
    return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).timestamp()


def cmd_build(a, data: Path) -> None:
    from .mapdata import MapData

    rows, bad = records.load_raw(data)
    gens = sorted({q["map_generation"] for q in rows if q["map_generation"]})
    no_gen = sum(1 for q in rows if not q["map_generation"])
    asof = _asof(a)
    print(f"build: {len(rows)} records, {bad} unreadable, {no_gen} without a map generation")
    for g in gens:
        root = Path(a.map_dir) if a.map_dir else data / "map" / g
        if not (root / "meta.json").exists():
            print(f"map {g}: no map files; run 'ownerlog sync' (or pass --map-dir)")
            continue
        m = MapData(root)
        if m.generation != g:
            raise SystemExit(f"map folder holds generation {m.generation}, records need {g}")
        out = data / "exports" / g
        tmp = data / "exports" / f".{g}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        for name in aggregate.WINDOWS:
            w = aggregate.build_window(rows, m, name, asof, a.include_owner, a.top)
            for part in ("summary", "topics", "regions", "queries", "countries"):
                datadir.write_json(tmp / name / f"{part}.json", w[part])
            # the country filter: the same files for each country of the window (<window>/country/<CC>/)
            for c in w["countries"]:
                wc = aggregate.build_window(rows, m, name, asof, a.include_owner, a.top, country=c["country"])
                for part in ("summary", "topics", "regions", "queries"):
                    datadir.write_json(tmp / name / "country" / c["country"] / f"{part}.json", wc[part])
            if name == "all":
                for f in w["footprints"]:
                    datadir.write_json(tmp / "footprints" / f"{f['request_id']}.json", f)
            s = w["summary"]
            print(f"  {g} {name}: {s['records']} searches, {s['counted']} counted, {s['owner_left_out']} owner left out, "
                  f"{len(w['countries'])} countries")
        shutil.rmtree(out, ignore_errors=True)
        os.replace(tmp, out)


def cmd_report(a, data: Path) -> None:
    for gdir in sorted(p for p in (data / "exports").glob("*") if p.is_dir() and not p.name.startswith(".")):
        windows = {}
        for name in aggregate.WINDOWS:
            wd = gdir / name
            if wd.exists():
                windows[name] = {part: json.loads((wd / f"{part}.json").read_text())
                                 for part in ("summary", "topics", "regions", "queries", "countries")
                                 if (wd / f"{part}.json").exists()}
        if not windows:
            continue
        path = data / "reports" / f"{gdir.name}.html"
        datadir.write_atomic(path, report.render(windows, time.time()).encode())
        print(f"report: {path}")


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    ap = argparse.ArgumentParser(prog="ownerlog", description="Owner query-log view (V0)")
    ap.add_argument("--data", default=os.environ.get("OWNERLOG_DATA", datadir.DEFAULT),
                    help="owner data folder, outside every git work tree (default ~/pdf-rag-owner)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "sync", "build", "report", "serve"):
        p = sub.add_parser(name)
        if name == "serve":
            p.add_argument("--port", type=int, default=8766)
        if name in ("run", "sync"):
            p.add_argument("--profile", default="pdf-rag")
            p.add_argument("--bucket", help="the site bucket (default: the one pdf-rag-site-* bucket)")
        if name in ("run", "build"):
            p.add_argument("--asof", help="end of the windows, ISO time (default now; UTC if no zone)")
            p.add_argument("--include-owner", action="store_true", help="count the owner's own searches in the heat")
            p.add_argument("--top", type=int, default=200, help="queries kept per window")
            p.add_argument("--map-dir", help="a local folder of the map generation (default: the synced copy)")
    a = ap.parse_args(argv)
    data = datadir.open_data_dir(a.data)
    if a.cmd in ("run", "sync"):
        from botocore.exceptions import NoCredentialsError, SSOError, TokenRetrievalError

        try:
            cmd_sync(a, data)
        except (TokenRetrievalError, SSOError, NoCredentialsError):
            print(f"no AWS session: run 'aws sso login --profile {a.profile}', then again", file=sys.stderr)
            return 3
    if a.cmd in ("run", "build"):
        cmd_build(a, data)
    if a.cmd in ("run", "report"):
        cmd_report(a, data)
    if a.cmd == "serve":
        from .serve import serve

        serve(data, a.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
