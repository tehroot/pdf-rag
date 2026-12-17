"""PT2b: subject labels for g1 (labels() with the page-type term filter), then the names."""
import json, sys
import numpy as np
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "mapbuild" / "src"))  # repo root
from mapbuild import steps, pagetype as PT
exp = steps.Export("exportg1")
steps.labels(exp, "rung1", "chunksg1", n_terms=10, drop=PT.is_page_type_term, out_name="labels_subject.json")
