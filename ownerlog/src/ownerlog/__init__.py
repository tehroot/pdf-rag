"""Owner query-log view (docs/plans/owner-query-log-v1.md).

The data that this package reads and writes is owner data: query text, client keys and
request ids. It lives only in the data folder (default ~/pdf-rag-owner), never in a git work
tree. The commands print counts only.
"""
