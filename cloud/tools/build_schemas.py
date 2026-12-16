"""Copy the request schemas that the API Lambda checks from the contract into the package.

    python cloud/tools/build_schemas.py            # writes src/pdfrag_cloud/request_schemas.json
    python cloud/tools/build_schemas.py --check    # exit 1 if the file differs (CI: tests do this too)

The Lambda bundle has no YAML parser, so the subset is stored as JSON. It holds every schema
that PublicSearchRequest references (transitively), plus DocId, RequestId and the page widths.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "openapi" / "search-v1.yaml"
OUT = ROOT / "cloud" / "src" / "pdfrag_cloud" / "request_schemas.json"
ROOTS = ("PublicSearchRequest", "DocId", "RequestId")


def _refs(node, out: set) -> None:
    if isinstance(node, dict):
        if "$ref" in node:
            out.add(node["$ref"].split("/")[3])
        for v in node.values():
            _refs(v, out)
    elif isinstance(node, list):
        for v in node:
            _refs(v, out)


def build() -> str:
    doc = yaml.safe_load(CONTRACT.read_text())
    schemas = doc["components"]["schemas"]
    keep, todo = set(), list(ROOTS)
    while todo:
        name = todo.pop()
        if name in keep:
            continue
        keep.add(name)
        found: set = set()
        _refs(schemas[name], found)
        todo.extend(found - keep)
    page = doc["paths"]["/v1/page/{doc_id}/{page}"]["get"]
    widths = next(p["schema"]["enum"] for p in page["parameters"] if p.get("name") == "w")
    out = {"source": "openapi/search-v1.yaml", "version": doc["info"]["version"],
           "page_widths": widths, "components": {"schemas": {k: schemas[k] for k in sorted(keep)}}}
    return json.dumps(out, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    text = build()
    if a.check:
        same = OUT.exists() and OUT.read_text() == text
        print("request_schemas.json is current" if same else "request_schemas.json is OUT OF DATE: run build_schemas.py")
        return 0 if same else 1
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
