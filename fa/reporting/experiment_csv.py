# -*- coding: utf-8 -*-
"""Variant-level CSV export for research experiments (P4/A7).

The CSV is a plain table for further analysis (pandas/Excel): one row per
variant, fixed head and tail columns, then every parameter axis and every
metric as its own column (sorted union across the results).  Nothing here
imports the application layer: the functions read attributes of the passed
result objects only.
"""
from __future__ import annotations

import csv
import io
import json
import math
from pathlib import Path
from typing import Any, Iterable, Sequence

CSV_FIXED_HEAD = ("variant_no", "status", "run_id")
CSV_FIXED_TAIL = ("quality_grade", "anomaly_count", "error")
CSV_SUFFIX = "_results.csv"


def _format_value(value: Any) -> str:
    """One CSV cell: ``None`` is empty, never NaN or an em dash."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format(value, ".12g") if math.isfinite(value) else ""
    if isinstance(value, int):
        return str(int(value))
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    return str(value)


def _keys(items: Iterable[Any], attribute: str) -> list[str]:
    names: set[str] = set()
    for item in items:
        mapping = getattr(item, attribute, None) or {}
        if isinstance(mapping, dict):
            names.update(str(key) for key in mapping)
    return sorted(names)


def result_fieldnames(results: Sequence[Any]) -> tuple[str, ...]:
    """The header: fixed head, sorted parameter/metric unions, fixed tail."""
    items = list(results)
    return (tuple(CSV_FIXED_HEAD) + tuple(_keys(items, "params"))
            + tuple(_keys(items, "metrics")) + tuple(CSV_FIXED_TAIL))


def results_to_csv(results: Sequence[Any]) -> str:
    """One CSV document (without BOM) for the given ``ExperimentResult`` rows."""
    items = list(results)
    fieldnames = result_fieldnames(items)
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(fieldnames),
                            extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    for item in items:
        row: dict[str, Any] = {
            "variant_no": getattr(item, "variant_no", None),
            "status": getattr(item, "status", None),
            "run_id": getattr(item, "run_id", None),
            "quality_grade": getattr(item, "quality_grade", None),
            "anomaly_count": getattr(item, "anomaly_count", None),
            "error": getattr(item, "error", None),
        }
        for mapping_name in ("params", "metrics"):
            mapping = getattr(item, mapping_name, None) or {}
            if isinstance(mapping, dict):
                for key, value in mapping.items():
                    row[str(key)] = value
        writer.writerow({name: _format_value(row.get(name))
                         for name in fieldnames})
    return buffer.getvalue()


def write_csv(path: str | Path, text: str) -> Path:
    """Write ``text`` as UTF-8 with BOM and CRLF, creating parent folders."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8-sig", newline="")
    return target


__all__ = [
    "CSV_FIXED_HEAD",
    "CSV_FIXED_TAIL",
    "CSV_SUFFIX",
    "result_fieldnames",
    "results_to_csv",
    "write_csv",
]
