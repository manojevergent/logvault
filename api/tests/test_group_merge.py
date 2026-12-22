"""Streaming merge of group outputs."""

from __future__ import annotations

import csv
import io
import zipfile

from app import group_merge


def _csv_zip(tmp_path, name: str, content: str) -> str:
    path = tmp_path / f"{name}.csv.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("inner.csv", content)
    return str(path)


def test_merged_csv_unions_headers_and_concatenates_rows(tmp_path):
    a = tmp_path / "a.csv"
    a.write_text("timestamp_utc,message\n1,hello\n", encoding="utf-8")
    b = _csv_zip(tmp_path, "b", "timestamp_utc,extra,message\n3,x,bye\n")

    out = b"".join(group_merge.iter_merged_group([str(a), b], "csv")).decode("utf-8")
    rows = list(csv.reader(io.StringIO(out)))
    assert rows[0] == ["timestamp_utc", "message", "extra"]
    assert rows[1] == ["1", "hello", ""]
    assert rows[2] == ["3", "bye", "x"]


def test_merged_csv_with_same_header_streams_each_file_once(tmp_path):
    a = tmp_path / "a.csv"
    a.write_text("timestamp_utc,message\n1,hello\n", encoding="utf-8")
    b = tmp_path / "b.csv"
    b.write_text("timestamp_utc,message\n2,bye\n", encoding="utf-8")
    out = b"".join(group_merge.iter_merged_group([str(a), str(b)], "csv")).decode("utf-8")
    rows = list(csv.reader(io.StringIO(out)))
    assert rows == [
        ["timestamp_utc", "message"],
        ["1", "hello"],
        ["2", "bye"],
    ]


def test_merged_jsonl_joins_files(tmp_path):
    a = tmp_path / "a.jsonl"
    a.write_text('{"a":1}\n', encoding="utf-8")
    b = tmp_path / "b.jsonl"
    b.write_text('{"b":2}', encoding="utf-8")
    out = b"".join(group_merge.iter_merged_group([str(a), str(b)], "jsonl")).decode("utf-8")
    assert out == '{"a":1}\n{"b":2}\n'


def test_merged_filename_is_safe():
    class G:
        id = 8
        name = "MONGOL/TV group"

    assert group_merge.merged_filename(G(), "csv") == "MONGOL_TV_group_8_merged.csv"
    assert group_merge.merged_filename(G(), "jsonl") == "MONGOL_TV_group_8_merged.jsonl"
