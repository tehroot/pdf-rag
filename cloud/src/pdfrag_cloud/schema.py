"""A small, strict JSON Schema validator for the request schemas of the contract.

The Lambda runtime has no jsonschema package. This module supports exactly the keywords that
the request schemas use; an unknown keyword is an error at load time (so a contract change
that needs a new keyword fails the tests, never passes silently). The schemas come from
openapi/search-v1.yaml through tools/build_schemas.py (request_schemas.json, drift-tested).
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

ANNOTATIONS = {"description", "title", "default", "format", "examples", "deprecated", "contentEncoding"}
KEYWORDS = {"type", "enum", "const", "minLength", "maxLength", "minimum", "maximum", "pattern", "required",
            "properties", "additionalProperties", "items", "maxItems", "minItems", "$ref", "oneOf"} | ANNOTATIONS
TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict,
         "array": list, "null": type(None)}


class SchemaError(ValueError):
    """The schema file uses something this validator does not support."""


class Invalid(ValueError):
    """The instance does not match. `path` is the property path, `keyword` the failed keyword."""

    def __init__(self, path: tuple, keyword: str):
        super().__init__(f"{'/'.join(map(str, path)) or '(root)'}: {keyword}")
        self.path, self.keyword = path, keyword


class Schemas:
    def __init__(self, doc: dict):
        self.doc = doc
        self._check(doc["components"]["schemas"], ())

    def _check(self, node, where: tuple) -> None:
        if isinstance(node, dict):
            if where and where[-1] not in ("properties", "schemas"):
                bad = set(node) - KEYWORDS
                bad = {k for k in bad if not k.startswith("x-")}
                if bad:
                    raise SchemaError(f"{'/'.join(where)}: unsupported keyword(s) {sorted(bad)}")
            for k, v in node.items():
                self._check(v, where + (k,))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                self._check(v, where + (str(i),))

    def resolve(self, ref: str) -> dict:
        if not ref.startswith("#/"):
            raise SchemaError(f"only local $ref: {ref}")
        node = self.doc
        for part in ref[2:].split("/"):
            node = node[part]
        return node

    def validate(self, name: str, instance) -> None:
        self._validate(self.doc["components"]["schemas"][name], instance, ())

    def _validate(self, s: dict, x, path: tuple) -> None:
        if "$ref" in s:
            self._validate(self.resolve(s["$ref"]), x, path)
        if "oneOf" in s:
            ok = 0
            for sub in s["oneOf"]:
                try:
                    self._validate(sub, x, path)
                    ok += 1
                except Invalid:
                    pass
            if ok != 1:
                raise Invalid(path, "oneOf")
        if "type" in s:
            types = s["type"] if isinstance(s["type"], list) else [s["type"]]
            if not any(_is_type(x, t) for t in types):
                raise Invalid(path, "type")
        if "const" in s and x != s["const"]:
            raise Invalid(path, "const")
        if "enum" in s and x not in s["enum"]:
            raise Invalid(path, "enum")
        if isinstance(x, str):
            if "minLength" in s and len(x) < s["minLength"]:
                raise Invalid(path, "minLength")
            if "maxLength" in s and len(x) > s["maxLength"]:
                raise Invalid(path, "maxLength")
            if "pattern" in s and not _regex(s["pattern"]).search(x):
                raise Invalid(path, "pattern")
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            if "minimum" in s and x < s["minimum"]:
                raise Invalid(path, "minimum")
            if "maximum" in s and x > s["maximum"]:
                raise Invalid(path, "maximum")
        if isinstance(x, list):
            if "maxItems" in s and len(x) > s["maxItems"]:
                raise Invalid(path, "maxItems")
            if "minItems" in s and len(x) < s["minItems"]:
                raise Invalid(path, "minItems")
            if "items" in s:
                for i, v in enumerate(x):
                    self._validate(s["items"], v, path + (i,))
        if isinstance(x, dict):
            for k in s.get("required", []):
                if k not in x:
                    raise Invalid(path + (k,), "required")
            props = s.get("properties", {})
            for k, v in x.items():
                if k in props:
                    self._validate(props[k], v, path + (k,))
                elif s.get("additionalProperties") is False:
                    raise Invalid(path + (k,), "additionalProperties")


def _is_type(x, t: str) -> bool:
    if t in ("integer", "number") and isinstance(x, bool):
        return False
    if t == "integer" and isinstance(x, float):
        return x.is_integer()
    return isinstance(x, TYPES[t])


@lru_cache(maxsize=64)
def _regex(p: str) -> re.Pattern:
    return re.compile(p)


@lru_cache(maxsize=1)
def bundled() -> Schemas:
    return Schemas(json.loads((Path(__file__).parent / "request_schemas.json").read_text()))


# Contract error code for a failed check of PublicSearchRequest (server-search uses the same codes).
SEARCH_CODES = {("query", "minLength"): "query_empty", ("query", "maxLength"): "query_too_long",
                ("query", "required"): "query_empty", ("top_k", "minimum"): "top_k_out_of_range",
                ("top_k", "maximum"): "top_k_out_of_range", ("top_k", "type"): "top_k_out_of_range",
                ("kb", "pattern"): "kb_not_allowed", ("kb", "type"): "kb_not_allowed",
                ("mode", "enum"): "mode_not_allowed", ("mode", "type"): "mode_not_allowed"}


def search_error_code(e: Invalid) -> str:
    key = (str(e.path[0]) if e.path else "", e.keyword)
    return SEARCH_CODES.get(key, "bad_request")
