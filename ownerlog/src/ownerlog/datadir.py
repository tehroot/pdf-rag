"""The owner data folder: outside every git work tree, mode 700 (plan §6)."""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT = "~/pdf-rag-owner"


class Refused(SystemExit):
    pass


def inside_git_tree(path: Path) -> Path | None:
    """The work tree root that holds `path` (a `.git` folder or file in it or a parent), or None."""
    for p in [path, *path.parents]:
        if (p / ".git").exists():
            return p
    return None


def open_data_dir(path: str | os.PathLike) -> Path:
    p = Path(path).expanduser().resolve()
    root = inside_git_tree(p)
    if root is not None:
        raise Refused("refused: the data folder is inside a git work tree; owner data must stay out of every repo")
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def write_json(path: Path, obj) -> None:
    write_atomic(path, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())
