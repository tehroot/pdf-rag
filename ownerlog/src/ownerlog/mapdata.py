"""T4: hit (doc_id, page) → (x, y, topic) through the public CMDP doc paths (plan §4.3).

No lookup.bin and no UUIDv5: the doc paths of a generation hold, per document, its pages in
page-number order with their map position and topic (corpus-map §4.5.1).
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import numpy as np
from mapbuild.formats import decode_docpath_shard


class MapData:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.meta = json.loads((self.root / "meta.json").read_text())
        self.generation = self.meta["generation"]
        self.topics = sorted(self.meta["topics"], key=lambda t: t["id"])
        if [t["id"] for t in self.topics] != list(range(len(self.topics))):
            raise ValueError("meta.json topics are not 0..n-1")
        self.regions = sorted(self.meta.get("regions", []), key=lambda r: r["id"])
        self.sizes = np.array([t["size"] for t in self.topics], np.float64)
        self.topic_region = np.array([t.get("region", -1) for t in self.topics], np.int64)
        self._shards: dict[int, tuple[dict, np.ndarray]] = {}

    def _shard(self, b: int):
        sh = self._shards.get(b)
        if sh is None:
            d = decode_docpath_shard((self.root / "docpaths" / f"{b:02x}.bin").read_bytes())
            index = {bytes(r["doc"]): (int(r["first"]), int(r["count"])) for r in d["docs"]}
            sh = self._shards[b] = (index, d["records"])
        return sh

    def locate(self, doc_id, page) -> tuple[float, float, int] | None:
        """(x, y, topic) of a page, or None: "not on map" (unknown doc, page or a bad id)."""
        try:
            u = uuid.UUID(str(doc_id)).bytes
            page = int(page)
        except (ValueError, TypeError):
            return None
        index, recs = self._shard(u[0])
        ent = index.get(u)
        if ent is None:
            return None
        first, count = ent
        pn = recs["page_number"][first:first + count]
        i = int(np.searchsorted(pn, page))
        if i >= count or int(pn[i]) != page:
            return None
        r = recs[first + i]
        return int(r["x"]) / 65535, int(r["y"]) / 65535, int(r["topic"])
