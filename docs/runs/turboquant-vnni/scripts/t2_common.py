"""Shared settings for the T2 scripts. Imported, not run."""
import json
import os
import time
import urllib.error
import urllib.request

SRC_REST = "http://127.0.0.1:6333"      # production, read only
DST_REST = "http://127.0.0.1:6343"      # qdrant-tq
SRC_C = "dtic_archive_pages"
DST_C = "tq50k"
HOME = "/home/<user>/tq-t2"
DOCS = os.path.join(HOME, "t2_docs.json")
DONE = os.path.join(HOME, "t2_copy.done")

# gRPC message cap on the client side. 8 pages of `original` are about
# 13 MB (8 x 1,280 x 320 x 4 B); the default cap of 4 MB is too small.
GRPC_OPTS = {"grpc.max_send_message_length": 64 << 20,
             "grpc.max_receive_message_length": 64 << 20}


def rest(base, path, body=None, method=None, timeout=600):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:      # keep Qdrant's error text in the log
        raise SystemExit(f"{req.method} {path}: HTTP {e.code}: {e.read().decode(errors='replace')[:2000]}")


def grpc_client(rest_port, grpc_port):
    from qdrant_client import QdrantClient
    return QdrantClient(host="127.0.0.1", port=rest_port, grpc_port=grpc_port,
                        prefer_grpc=True, timeout=600, grpc_options=GRPC_OPTS)


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)
