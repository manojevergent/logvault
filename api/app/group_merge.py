"""Streaming merge of a group's per-search raw outputs into one file.

Rows are emitted in job order (the order searches were selected). CSV headers
are unioned across the source files in first-seen order; rows missing a column
get an empty cell. Files can be plain or zipped (ZIP_EXPORTS). Everything is
streamed in chunks so a large group never loads into memory.
"""

from __future__ import annotations

import csv
import io
import os
import re
import zipfile
from collections.abc import Iterator

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_CHUNK = 64 * 1024


def merged_filename(group, output_format: str) -> str:
    name = _UNSAFE.sub("_", (getattr(group, "name", "") or "").strip()).strip("._-")
    stem = f"{name}_{group.id}" if name else f"group_{group.id}"
    ext = "jsonl" if output_format == "jsonl" else "csv"
    return f"{stem}_merged.{ext}"


def _iter_text_lines(path: str) -> Iterator[str]:
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.endswith("/"):
                    continue
                with zf.open(name) as raw, io.TextIOWrapper(
                    raw, encoding="utf-8-sig", errors="replace", newline=""
                ) as text:
                    yield from text
        return
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        yield from fh


def _csv_rows(path: str) -> Iterator[list[str]]:
    yield from csv.reader(_iter_text_lines(path))


def _flush(buf: io.StringIO) -> bytes:
    data = buf.getvalue().encode("utf-8")
    buf.seek(0)
    buf.truncate(0)
    return data


def iter_merged_group(paths: list[str], output_format: str) -> Iterator[bytes]:
    """Yield merged bytes for the given job output paths."""
    existing = [p for p in paths if p and os.path.exists(p)]
    if not existing:
        return

    if output_format == "jsonl":
        for path in existing:
            for line in _iter_text_lines(path):
                yield line.encode("utf-8")
                if not line.endswith("\n"):
                    yield b"\n"
        return

    sources: list[tuple[str, list[str]]] = []
    columns: list[str] = []
    for path in existing:
        rows = _csv_rows(path)
        try:
            header = next(rows)
        except StopIteration:
            continue
        if not header:
            continue
        sources.append((path, header))
        for col in header:
            if col not in columns:
                columns.append(col)
    if not columns:
        return

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    yield _flush(buf)

    for path, header in sources:
        rows = _csv_rows(path)
        next(rows, None)  # skip this file's header
        if header == columns:
            for row in rows:
                if not row:
                    continue
                writer.writerow(row)
                if buf.tell() >= _CHUNK:
                    yield _flush(buf)
        else:
            positions = {col: idx for idx, col in enumerate(header)}
            for row in rows:
                if not row:
                    continue
                writer.writerow(
                    [
                        row[positions[col]] if col in positions and positions[col] < len(row) else ""
                        for col in columns
                    ]
                )
                if buf.tell() >= _CHUNK:
                    yield _flush(buf)
    if buf.tell():
        yield _flush(buf)
