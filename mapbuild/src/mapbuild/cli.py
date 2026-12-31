"""mapbuild: corpus map build CLI (plan §4.1).

  mapbuild export-pages  --out EXPORT ...        Qdrant READ ONLY (scroll + count)
  mapbuild export-chunks --out CHUNKS ...        Qdrant READ ONLY (scroll + count)
  mapbuild cluster  --export EXPORT --run RUN --backend cpu|gpu
  mapbuild layout   --export EXPORT --run RUN --backend cpu|gpu [--init-from PREV/lookup.bin]
  mapbuild labels   --export EXPORT --run RUN --chunks CHUNKS
  mapbuild report   --export EXPORT --run RUN
  mapbuild assemble --export EXPORT --run RUN --gen g1 --out /tank/map/g1
  mapbuild build    = cluster + layout + labels + report (+ assemble with --out)
  mapbuild compare  RUN_A RUN_B --out PREFIX
  mapbuild edges       --export EXPORT --gen-dir G --out OUT   M7 kind 1 (FAISS, exact)
  mapbuild topic-graph --gen-dir G --out OUT                   M7 kind 3
  mapbuild doc-graph   --gen-dir G --out OUT                   M7 kind D
  mapbuild docpaths    --gen-dir G --out OUT                   M7 kind 2
  mapbuild positions   --gen-dir G --out OUT                   positions by page index (CMPO)
  mapbuild m7-report   --gen-dir G --out OUT
  mapbuild relations   --gen-dir G --out OUT                   public manifest relations.json

The build never writes /tank/map/current (the live pointer): the operator does that,
with an atomic rename, after the generation passes its gate.
"""
import argparse
import json
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "export-pages":
        from .export_pages import main as m
        return m(argv[1:])
    if argv and argv[0] == "export-chunks":
        from .export_chunks import main as m
        return m(argv[1:])
    if argv and argv[0] in ("scroll-eg2", "build-g4-export"):
        from .export_semantic import main as m
        return m(argv)
    if argv and argv[0] in ("edges", "topic-graph", "doc-graph", "docpaths", "positions", "m7-report", "relations"):
        return _m7(argv)
    if argv and argv[0] in ("pagetype-addon", "pagetype-relations"):
        return _pagetype(argv)

    ap = argparse.ArgumentParser(prog="mapbuild")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, backend=False):
        p.add_argument("--export", required=True)
        p.add_argument("--run", required=True)
        p.add_argument("--seed", type=int, default=1234)
        p.add_argument("--force", action="store_true", help="redo the step even if its output exists")
        if backend:
            p.add_argument("--backend", choices=["cpu", "gpu"], required=True)
            p.add_argument("--threads", type=int, default=48, help="cpu backend")
            p.add_argument("--umap-seeded", action="store_true",
                           help="cpu: fixed UMAP seed (forces 1 thread; slow)")
            p.add_argument("--size-floor", type=int, default=50,
                           help="gpu cuML fallback: dissolve topics under this size")
            p.add_argument("--force-cuml", action="store_true", help="gpu: skip FAISS GPU")

    p = sub.add_parser("cluster"); common(p, True)
    p.add_argument("--k1", type=int, default=0, help="topics; 0 = round(sqrt(N))")
    p.add_argument("--k2", type=int, default=40, help="regions")
    p.add_argument("--iters", type=int, default=20)

    p = sub.add_parser("layout"); common(p, True)
    p.add_argument("--n-neighbors", type=int, default=15)
    p.add_argument("--min-dist", type=float, default=0.1)
    p.add_argument("--init-from", default=None, help="previous generation's lookup.bin (M3)")

    p = sub.add_parser("labels"); common(p)
    p.add_argument("--chunks", required=True)
    p.add_argument("--terms", type=int, default=10)

    p = sub.add_parser("report"); common(p)
    p.add_argument("--eval", type=int, default=5000)

    p = sub.add_parser("assemble"); common(p)
    p.add_argument("--gen", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--cap", type=int, default=8192)

    p = sub.add_parser("build"); common(p, True)
    p.add_argument("--chunks", required=True)
    p.add_argument("--k1", type=int, default=0)
    p.add_argument("--k2", type=int, default=40)
    p.add_argument("--iters", type=int, default=20)
    p.add_argument("--n-neighbors", type=int, default=15)
    p.add_argument("--min-dist", type=float, default=0.1)
    p.add_argument("--eval", type=int, default=5000)
    p.add_argument("--gen", default=None)
    p.add_argument("--out", default=None, help="assemble the generation here (optional)")
    p.add_argument("--cap", type=int, default=8192)

    p = sub.add_parser("compare")
    p.add_argument("run_a")
    p.add_argument("run_b")
    p.add_argument("--out", required=True, help="output prefix (.json and .md)")

    a = ap.parse_args(argv)
    from . import steps as S
    if a.cmd == "compare":
        return S.compare(a.run_a, a.run_b, a.out)

    exp = S.Export(a.export)
    be = None
    if getattr(a, "backend", None):
        from .backends.base import get
        be = get(a.backend, threads=a.threads, umap_seeded=a.umap_seeded,
                 size_floor=a.size_floor, force_cuml=a.force_cuml)
    if a.cmd in ("cluster", "build"):
        S.cluster(exp, a.run, be, a.k1, a.k2, a.seed, a.iters, force=a.force)
    if a.cmd in ("layout", "build"):
        S.layout(exp, a.run, be, a.seed, a.n_neighbors, a.min_dist,
                 init_from=getattr(a, "init_from", None), force=a.force)
    if a.cmd in ("labels", "build"):
        S.labels(exp, a.run, a.chunks, n_terms=getattr(a, "terms", 10), force=a.force)
    if a.cmd in ("report", "build"):
        S.report(exp, a.run, a.eval, a.seed, force=a.force)
    if a.cmd == "assemble" or (a.cmd == "build" and a.out):
        if not a.gen:
            ap.error("--gen is needed with --out")
        S.assemble(exp, a.run, a.out, a.gen, a.cap)
    return 0


def _m7(argv):
    """M7 relationships (plan §4.5): a g1 extension. --gen-dir = the published generation
    folder (read only); --out = a work folder (the publish is an operator step)."""
    from . import m7
    ap = argparse.ArgumentParser(prog=f"mapbuild {argv[0]}")
    ap.add_argument("--gen-dir", required=True)
    ap.add_argument("--out", required=True)
    if argv[0] == "edges":
        ap.add_argument("--export", required=True)
        ap.add_argument("--k", type=int, default=10)
        ap.add_argument("--device", choices=["gpu", "cpu"], default="gpu")
        ap.add_argument("--eval", type=int, default=2000)
    if argv[0] == "topic-graph":
        ap.add_argument("--top-per-topic", type=int, default=5)
        ap.add_argument("--min-w", type=float, default=0.02)
    if argv[0] == "doc-graph":
        ap.add_argument("--slots", type=int, default=20)
        ap.add_argument("--min-edges", type=int, default=2)
        ap.add_argument("--common-docs", type=int, default=m7.COMMON_GROUP_DOCS)
    a = ap.parse_args(argv[1:])
    if argv[0] == "edges":
        m7.edges(a.export, a.gen_dir, a.out, a.k, a.device, a.eval)
    elif argv[0] == "topic-graph":
        m7.topic_graph(a.gen_dir, a.out, a.top_per_topic, a.min_w)
    elif argv[0] == "doc-graph":
        m7.doc_graph(a.gen_dir, a.out, a.slots, a.min_edges, a.common_docs)
    elif argv[0] == "docpaths":
        m7.docpaths(a.gen_dir, a.out)
    elif argv[0] == "positions":
        m7.positions(a.gen_dir, a.out)
    elif argv[0] == "relations":
        m7.relations(a.gen_dir, a.out)
    else:
        m7.report(a.gen_dir, a.out)
    return 0



def _pagetype(argv):
    """Page-type add-on (plan page-type-v1 §5.1): pagetype-addon writes pagetypes/,
    pagescores/ and names.json into --out; pagetype-relations adds their entries to a copy
    of the published relations.json. The publish is an operator step."""
    import numpy as np
    from . import pagemap, steps
    from .m7 import Gen
    ap = argparse.ArgumentParser(prog=f"mapbuild {argv[0]}")
    ap.add_argument("--out", required=True)
    if argv[0] == "pagetype-addon":
        ap.add_argument("--gen-dir", required=True)
        ap.add_argument("--export", required=True, help="export dir (keys.u128 gives the row order)")
        ap.add_argument("--field", required=True, help=".npy (n,) u16 per export row")
        ap.add_argument("--scores", required=True, help=".npy (n, 12) u8 per export row")
        ap.add_argument("--subject", required=True, help="labels_subject.json (labels --drop)")
        ap.add_argument("--docsubject", required=True, help="labels_docsubject.json")
    else:
        ap.add_argument("--relations-in", required=True, help="the published relations.json")
    a = ap.parse_args(argv[1:])
    if argv[0] == "pagetype-addon":
        exp = steps.Export(a.export)
        field, scores = np.load(a.field), np.load(a.scores)
        gen = Gen(a.gen_dir)
        pidx = gen.page_index_of_keys(exp.keys)
        f_p = np.zeros(gen.n, np.uint16); f_p[pidx] = field
        s_p = np.zeros((gen.n, scores.shape[1]), np.uint8); s_p[pidx] = scores
        names = pagemap.make_names(gen, f_p, s_p, json.load(open(a.subject)), json.load(open(a.docsubject)))
        _, _, stats = pagemap.addon(a.gen_dir, exp.keys, a.out, field, scores, names)
        print(json.dumps(stats))
    else:
        man = pagemap.relations_add(a.relations_in, a.out)
        print(json.dumps({k: v["sha256"][:16] for k, v in man["files"].items()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
