# -*- coding: utf-8 -*-
"""Deterministic descriptions of the data slices a research bundle cites (A4).

A bundle never embeds price or FX rows: the manifest only records how many rows
the window holds, the first/last dates and a SHA-256 of a canonical byte
representation.  Recomputing that digest against the same database reproduces
the same value, so a reviewer can prove the slice without receiving the data.

Canonical form: one JSON list per row, ``ensure_ascii=False`` and the compact
separators ``(",", ":")``, each row terminated by ``"\\n"``, UTF-8.  Callers
must pass rows in the query order used by
:meth:`fa.data.database.repository.Repository.snapshot_price_rows` and
:meth:`...snapshot_fx_rows` — the digest is order-sensitive on purpose.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Iterable, Sequence

__all__ = [
    "EMPTY_SHA256",
    "KIND_FX",
    "KIND_PRICE",
    "canonical_bytes",
    "describe",
    "digest",
]

KIND_PRICE = "price"
KIND_FX = "fx"

#: SHA-256 of zero bytes; the digest of an empty slice.
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

_KINDS = (KIND_PRICE, KIND_FX)


def _check_kind(kind: str) -> str:
    text = str(kind)
    if text not in _KINDS:
        raise ValueError(f"未知的資料種類: {kind!r}")
    return text


def canonical_bytes(kind: str, rows: Iterable[Sequence[Any]]) -> bytes:
    """One compact JSON list per row, newline-terminated, UTF-8."""
    _check_kind(kind)
    lines = [
        json.dumps(list(row), ensure_ascii=False, separators=(",", ":")) + "\n"
        for row in rows
    ]
    return "".join(lines).encode("utf-8")


def digest(kind: str, rows: Iterable[Sequence[Any]]) -> str:
    """``sha256(canonical_bytes(kind, rows)).hexdigest()``."""
    return hashlib.sha256(canonical_bytes(kind, rows)).hexdigest()


def describe(
    kind: str,
    rows: list[Sequence[Any]],
    *,
    start: date,
    end: date,
) -> dict[str, Any]:
    """Row count, first/last date (column 1) and digest for one slice.

    ``start``/``end`` document the requested window; the dates come from the
    rows themselves so an empty slice says ``None`` instead of inventing the
    window bounds.  ``rows`` must already be sorted by date.
    """
    _check_kind(kind)
    materialised = list(rows)
    return {
        "rows": len(materialised),
        "first_date": materialised[0][1] if materialised else None,
        "last_date": materialised[-1][1] if materialised else None,
        "sha256": digest(kind, materialised),
    }
