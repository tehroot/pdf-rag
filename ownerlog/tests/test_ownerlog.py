from __future__ import annotations

import datetime as dt
import json
import time

import pytest
from conftest import DAY, DOC_A, DOC_B, DOC_C, T0, FakeS3, make_map, record

from ownerlog import aggregate, cli, datadir, records, report, sync
from ownerlog.mapdata import MapData


def key_of(r: dict) -> str:
    d = dt.datetime.fromtimestamp(r["ts_received"], dt.timezone.utc)
    part = "anonymous" if r["tier"] == "anonymous" else "account"
    return f"log/{part}/{d:%Y/%m/%d}/{r['request_id']}.json"


def rows_of(*recs):
    return [records.normalize(r, "anonymous") for r in recs]


# --- H2 weights (corpus-map §3.4) -----------------------------------------------------------------
def test_h2_weights_n10_matches_the_plan_table():
    w = [x for _, x in aggregate.h2_weights([(DOC_A, i, 0.0) for i in range(1, 11)])]
    assert round(w[0], 3) == 0.341 and round(w[1], 3) == 0.171 and round(w[9], 3) == 0.034
    assert abs(sum(w) - 1) < 1e-12


def test_h2_weights_reduce_to_distinct_pages_at_best_rank():
    hits = [(DOC_A, 1, 0.9), (DOC_A, 1, 0.8), (DOC_B, 2, 0.7), (DOC_A, 1, 0.1), (None, None, 0.0)]
    w = aggregate.h2_weights(hits)
    assert [k for k, _ in w] == [(DOC_A, 1), (DOC_B, 2)]
    assert abs(w[0][1] - (1 / 1.5)) < 1e-12


# --- map join ------------------------------------------------------------------------------------
def test_locate(map_root):
    m = MapData(map_root)
    x, y, t = m.locate(DOC_B, 2)
    assert t == 2 and abs(x - 0.9) < 1e-4 and abs(y - 0.9) < 1e-4
    assert m.locate(DOC_A, 3)[2] == 0
    assert m.locate(DOC_A, 4) is None          # page after the build
    assert m.locate(DOC_C, 1) is None          # document not on the map
    assert m.locate("not-a-uuid", 1) is None


# --- windows, dedupe, owner, lift ----------------------------------------------------------------
def test_window_counts_lift_and_owner(map_root):
    m = MapData(map_root)
    asof = T0 + 10 * DAY
    rows = rows_of(
        record("Radar  Cross Section", [(DOC_B, 1, 0.9)], asof - 100, client="k1"),
        record("radar cross section", [(DOC_B, 1, 0.9)], asof - 50, client="k1"),     # same session + query: once
        record("radar cross section", [(DOC_B, 1, 0.9)], asof - 40, client="k2"),
        record("my own test", [(DOC_A, 1, 0.5)], asof - 30, client="u1", tier="owner"),
        record("old one", [(DOC_A, 2, 0.5)], asof - 3 * DAY, client="k3"),
        record("not mapped", [(DOC_C, 1, 0.4), (DOC_B, 2, 0.3)], asof - 20, client="k4"),
        record("future", [(DOC_A, 1, 0.5)], asof + 10, client="k5"),
        record("other map", [(DOC_A, 1, 0.5)], asof - 10, client="k6", gen="g8"),
    )
    w = aggregate.build_window(rows, m, "24h", asof, include_owner=False, top=10)
    s = w["summary"]
    assert s["records"] == 4 and s["counted"] == 3 and s["owner_left_out"] == 1
    heat = {t["id"]: t["heat"] for t in w["topics"]}
    # topic 1: 2 sessions × 1.0; "not mapped": DOC_C rank 1 (2/3) off the map, DOC_B p2 rank 2 (1/3) → topic 2
    assert heat == {0: 0.0, 1: 2.0, 2: pytest.approx(1 / 3, abs=1e-6)}
    assert s["not_on_map_share"] == pytest.approx((2 / 3) / 3, abs=1e-6)
    t1 = next(t for t in w["topics"] if t["id"] == 1)
    assert t1["sessions"] == 2
    assert t1["lift"] == pytest.approx((2.0 / (7 / 3)) / 0.1, rel=1e-3)
    q = w["queries"][0]
    assert q["norm"] == "radar cross section" and q["count"] == 3 and q["sessions"] == 2 and q["topics"][0][0] == 1
    r1 = next(r for r in w["regions"] if r["id"] == 1)
    assert r1["heat"] == pytest.approx(2 + 1 / 3, abs=1e-5)

    w7 = aggregate.build_window(rows, m, "7d", asof, include_owner=True, top=10)
    assert w7["summary"]["records"] == 6 and w7["summary"]["owner_left_out"] == 0


def test_footprint_has_rank_weight_and_position(map_root):
    m = MapData(map_root)
    rows = rows_of(record("q", [(DOC_A, 1, 0.9), (DOC_C, 1, 0.5)], T0))
    w = aggregate.build_window(rows, m, "all", T0 + 1, False, 10)
    hits = w["footprints"][0]["hits"]
    assert hits[0]["rank"] == 1 and hits[0]["topic"] == 0 and hits[0]["weight"] == pytest.approx(2 / 3, abs=1e-6)
    assert hits[1]["topic"] is None and hits[1]["x"] is None


# --- sync ----------------------------------------------------------------------------------------
def test_sync_incremental_late_arrival_and_refusals(tmp_path):
    data = datadir.open_data_dir(tmp_path / "owner")
    s3 = FakeS3()
    day1 = dt.date(2026, 12, 11)
    a = record("a", [(DOC_A, 1, 1.0)], T0)
    b = record("b", [(DOC_A, 1, 1.0)], T0 + 60, tier="member")
    s3.put(key_of(a), a)
    s3.put(key_of(b), b)
    s3.put("log/anonymous/2026/12/11/not-an-id.json", b"{}")
    wrong = record("w", [], T0)
    s3.put(key_of(record("x", [], T0)), wrong)                     # request_id does not match the key
    r = sync.sync_log(s3, s3.bucket, data, today=day1)
    assert (r["listed"], r["new"], r["refused"]) == (3, 2, 2)
    assert ("LIST", "log/anonymous/") in s3.calls and r["map_generations"] == ["g9"]
    assert (data / "raw" / key_of(b)[4:]).exists()

    # Next run, 2 days later: lists from day1 - 1 to today, gets only the new (late) record.
    s3.calls.clear()
    late = record("late", [(DOC_B, 1, 1.0)], T0 + 120)             # same day folder as a
    s3.put(key_of(late), late)
    r = sync.sync_log(s3, s3.bucket, data, today=day1 + dt.timedelta(days=2))
    lists = [p for op, p in s3.calls if op == "LIST"]
    assert lists == [f"log/{t}/2026/12/{d}/" for t in ("anonymous", "account") for d in ("10", "11", "12", "13")]
    assert [k for op, k in s3.calls if op == "GET"] == [key_of(late)]
    assert r["new"] == 1 and r["refused"] == 2
    assert all(op in ("LIST", "GET") for op, _ in s3.calls)          # read only


def test_sync_map_checks_hash(tmp_path):
    src = make_map(tmp_path / "src")
    s3 = FakeS3({f"map/g9/{p.relative_to(src)}": p.read_bytes() for p in src.rglob("*") if p.is_file()})
    s3.gzipped = {k for k in s3.objects if k.endswith(".bin")}
    data = datadir.open_data_dir(tmp_path / "owner")
    assert sync.sync_map(s3, s3.bucket, data, "g9")["fetched"] == 258
    assert MapData(data / "map" / "g9").locate(DOC_B, 2)[2] == 2
    assert sync.sync_map(s3, s3.bucket, data, "g9")["fetched"] == 0
    s3.objects["map/g7/meta.json"] = b"{}"
    s3.objects["map/g7/relations.json"] = json.dumps({"files": {"docpaths": {"sha256": "0" * 64}}}).encode()
    for k in list(s3.objects):
        if k.startswith("map/g9/docpaths/"):
            s3.objects[k.replace("g9", "g7")] = s3.objects[k]
    with pytest.raises(SystemExit):
        sync.sync_map(s3, s3.bucket, data, "g7")
    with pytest.raises(ValueError):
        sync.sync_map(s3, s3.bucket, data, "../x")


def test_find_site_bucket():
    assert sync.find_site_bucket(FakeS3()) == "pdf-rag-site-test"


# --- data folder ---------------------------------------------------------------------------------
def test_data_dir_refused_inside_a_git_tree(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    with pytest.raises(datadir.Refused):
        datadir.open_data_dir(tmp_path / "repo" / "sub" / "owner")
    p = datadir.open_data_dir(tmp_path / "owner")
    assert (p.stat().st_mode & 0o777) == 0o700


# --- report --------------------------------------------------------------------------------------
def test_report_escapes_text_and_loads_nothing(map_root):
    m = MapData(map_root)
    rows = rows_of(record('<script>alert(1)</script> "x"', [(DOC_B, 1, 0.9)], T0))
    w = {name: aggregate.build_window(rows, m, name, T0 + 1, False, 10) for name in aggregate.WINDOWS}
    html = report.render(w, time.time())
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "src=" not in html and "http" not in html.replace("http-equiv", "")


# --- end to end ----------------------------------------------------------------------------------
def test_cli_run_end_to_end(tmp_path, monkeypatch, capsys):
    src = make_map(tmp_path / "src")
    s3 = FakeS3({f"map/g9/{p.relative_to(src)}": p.read_bytes() for p in src.rglob("*") if p.is_file()})
    now = time.time()
    secret = "secret query text 1234"
    recs = [record(secret, [(DOC_B, 1, 0.9)], now - 3600, client="clientkey-abc"),
            record("other", [(DOC_A, 2, 0.9)], now - 7200, client="k2", tier="owner")]
    for r in recs:
        s3.put(key_of(r), r)
    monkeypatch.setattr(cli, "_s3", lambda profile: s3)
    data = tmp_path / "owner"
    assert cli.main(["--data", str(data), "run"]) == 0
    out = capsys.readouterr().out
    assert secret not in out and "clientkey" not in out and recs[0]["request_id"] not in out
    assert "listed 2, new 2" in out
    html = (data / "reports" / "g9.html").read_text()
    assert secret in html and "other" not in html.split("Queries")[1]   # owner search left out
    assert (data / "exports" / "g9" / "footprints" / f"{recs[0]['request_id']}.json").exists()
    assert json.loads((data / "exports" / "g9" / "7d" / "countries.json").read_text())[0]["country"] == "unknown"
    assert (data / "exports" / "g9" / "7d" / "country" / "unknown" / "topics.json").exists()
    assert "Searches by country" in html
    q = json.loads((data / "exports" / "g9" / "7d" / "queries.json").read_text())
    assert [x["text"] for x in q] == [secret]
    assert ((data / "reports" / "g9.html").stat().st_mode & 0o777) == 0o600


# --- serve (V1) ----------------------------------------------------------------------------------
def test_serve_resolves_exports_only(tmp_path):
    from ownerlog import serve

    ex = tmp_path / "exports"
    datadir.write_json(ex / "g9" / "7d" / "summary.json", {"asof": 1.0, "records": 3})
    datadir.write_json(ex / "g9" / "footprints" / "a-b.json", {})
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "x.json").write_text("{}")
    datadir.write_json(ex / ".g9.tmp" / "7d" / "summary.json", {})
    ok = serve.resolve(ex, "/owner-data/g9/7d/summary.json")
    assert ok is not None and ok.name == "summary.json"
    assert serve.resolve(ex, "/owner-data/g9/footprints/a-b.json") is not None
    for bad in ("/owner-data/../raw/x.json", "/owner-data/g9/../../raw/x.json", "/owner-data/.g9.tmp/7d/summary.json",
                "/owner-data/g9/7d/missing.json", "/owner-data/g9/7d", "/other/g9/7d/summary.json",
                "/owner-data/g9/7d/summary.json%00", "/owner-data//etc/passwd.json"):
        assert serve.resolve(ex, bad) is None, bad
    idx = serve.index(ex)
    assert idx["generations"] == [{"generation": "g9", "windows": [{"window": "7d", "asof": 1.0, "records": 3}]}]


def test_serve_http_loopback(tmp_path):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from ownerlog import serve

    ex = tmp_path / "exports"
    datadir.write_json(ex / "g9" / "7d" / "summary.json", {"asof": 1.0, "records": 3})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(ex))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/owner-data/index.json") as r:
            assert json.load(r)["generations"][0]["generation"] == "g9"
            assert r.headers["Access-Control-Allow-Origin"] is None and r.headers["Cache-Control"] == "no-store"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/owner-data/../raw/x.json")
        assert e.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/owner-data/index.json", data=b"x", method="POST"))
        assert e.value.code == 405
    finally:
        httpd.shutdown()


# --- country (viewer country, ISO 3166-1 alpha-2) --------------------------------------------------
def test_normalize_country():
    assert records.normalize(record("q", [], T0, country="DE"), "anonymous")["country"] == "DE"
    for bad in (None, "de", "DEU", "", 7):
        assert records.normalize(record("q", [], T0, country=bad), "anonymous")["country"] is None
    old = records.normalize(record("q", [], T0), "anonymous")           # before the field
    assert old["country"] is None and old["country_recorded"] is False
    assert records.normalize(record("q", [], T0, country=None), "anonymous")["country_recorded"] is True


def test_countries_follow_the_heat_rules_and_filter(map_root):
    m = MapData(map_root)
    asof = T0 + DAY
    rows = rows_of(
        record("a", [(DOC_B, 1, 0.9)], asof - 100, client="k1", country="DE"),
        record("a", [(DOC_B, 1, 0.9)], asof - 90, client="k1", country="DE"),     # same session + query
        record("b", [(DOC_A, 1, 0.9)], asof - 80, client="k2", country="FR"),
        record("c", [(DOC_A, 2, 0.9)], asof - 70, client="k3", country=None),
        record("d", [(DOC_A, 3, 0.9)], asof - 60, client="k4"),                   # before the field
        record("e", [(DOC_A, 1, 0.9)], asof - 50, client="u1", tier="owner", country="DE"),
    )
    w = aggregate.build_window(rows, m, "24h", asof, False, 10)
    assert [c["country"] for c in w["countries"]] == ["unknown", "DE", "FR"]   # searches desc, then code
    by = {c["country"]: c for c in w["countries"]}
    assert by["DE"] == {"country": "DE", "searches": 1, "sessions": 1, "records": 2}
    assert by["unknown"]["searches"] == 2 and "u1" not in json.dumps(w["countries"])
    assert w["summary"]["country_not_recorded"] == 1
    de = aggregate.build_window(rows, m, "24h", asof, False, 10, country="DE")
    assert de["summary"]["records"] == 2 and de["summary"]["owner_left_out"] == 1
    assert {t["id"]: t["heat"] for t in de["topics"]}[1] == 1.0
    unk = aggregate.build_window(rows, m, "24h", asof, False, 10, country="unknown")
    assert unk["summary"]["counted"] == 2 and unk["summary"]["country"] == "unknown"
