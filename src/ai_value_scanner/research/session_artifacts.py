"""Atomic, byte-identical JSON and compressed research transport."""

import gzip
import json
import os
from io import TextIOWrapper
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_new(path: Path, data: bytes) -> None:
    if "decisions" in path.resolve().parts:
        raise ValueError("research evaluation cannot write inside the official snapshot tree")
    with NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(data)
        staged.flush()
        os.link(staged.name, path)


def write_execution(path: Path, payload: dict) -> None:
    if "decisions" in path.resolve().parts:
        raise ValueError("research evaluation cannot write inside the official snapshot tree")
    if path.suffix != ".gz":
        write_new(path, (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
        return
    with NamedTemporaryFile(dir=path.parent, mode="w+b") as staged:
        with gzip.GzipFile(filename="", fileobj=staged, mode="wb", compresslevel=1, mtime=0) as output:
            with TextIOWrapper(output, encoding="utf-8") as text:
                json.dump(payload, text, ensure_ascii=False, indent=2, allow_nan=False)
                text.write("\n")
        staged.flush()
        os.link(staged.name, path)


def read_execution(path: Path) -> bytes:
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as stream:
            return stream.read()
    return path.read_bytes()
