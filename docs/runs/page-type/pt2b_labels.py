"""PT2b: subject labels for g1 (labels() with the page-type term filter), then the names."""
import json, sys
import numpy as np
sys.path.insert(0, "/Users/rewt/data_intelligence_projects/pdf-rag-ingest-split/mapbuild/src")
from mapbuild import steps, pagetype as PT
exp = steps.Export("exportg1")
steps.labels(exp, "rung1", "chunksg1", n_terms=10, drop=PT.is_page_type_term, out_name="labels_subject.json")
