# Fund Analyzer
# Copyright (C) 2026 zhengwaihongben
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
# -*- coding: utf-8 -*-
"""Batch NAV download (``batch-nav`` CLI subcommand).

One loop over fund codes that

* downloads the full NAV history through :func:`fa.data.nav.fetch_nav`,
* keeps the analysis copy at ``<out>/<code>/<code>_daily_nav.csv`` (fetch_nav
  already writes it there), and
* mirrors that CSV into the trend-labeling workspace
  (``<workspace_out>/<code>_daily_nav.csv``).

A single failing code never aborts the batch: the error is recorded on its
:class:`BatchNavResult` and the loop moves on. Nothing here draws charts or
writes reports.

The import of ``fetch_nav`` is deliberately deferred to call time so tests can
monkeypatch ``fa.data.nav.fetch_nav`` without importing the network stack
eagerly.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence
import shutil

from fa.utils.logging_setup import get_logger


log = get_logger(__name__)

EMPTY_NAV_MESSAGE = (
    "净值数据为空（可能基金代码错误、数据源异常，或起始日期晚于最新净值）"
)

STATUS_OK = "ok"
STATUS_SKIPPED = "skipped"
STATUS_FAILED = "failed"


@dataclass
class BatchNavResult:
    """Outcome of one fund code inside a batch run."""

    code: str
    status: str
    rows: int = 0
    message: str = ""


def normalize_codes(codes: str | Iterable[str]) -> list[str]:
    """Return sorted, de-duplicated, stripped fund codes.

    Accepts the raw ``--codes`` string (``"000369, 004877"``) as well as an
    already-split iterable. Empty fragments are dropped, so a trailing comma
    or an all-whitespace argument yields an empty list rather than a bogus
    code.
    """
    if isinstance(codes, str):
        parts: Iterable[str] = codes.split(",")
    else:
        parts = codes
    cleaned = {str(part).strip() for part in parts if str(part).strip()}
    return sorted(cleaned)


def _nav_path(directory: Path, code: str) -> Path:
    return Path(directory) / f"{code}_daily_nav.csv"


def _count_csv_rows(path: Path) -> int:
    """Number of data rows (header excluded); 0 for a missing/unreadable file."""
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            lines = [line for line in handle.read().splitlines() if line.strip()]
    except OSError:
        return 0
    return max(len(lines) - 1, 0)


def _write_frame(frame, path: Path) -> None:
    """Fallback writer used when ``fetch_nav`` did not leave its CSV behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False, encoding="utf-8-sig")


def batch_fetch_nav(
    codes: str | Sequence[str],
    out_dir: Path,
    workspace_out: Path,
    *,
    force: bool = False,
    progress: Callable[[str], None] | None = None,
) -> list[BatchNavResult]:
    """Fetch every code, mirror its CSV, and return one result per code.

    ``progress`` is an optional sink for human-readable lines (the CLI passes
    ``print``; tests pass a recorder or ``None``).
    """
    from fa.data.nav import fetch_nav  # deferred: easy to monkeypatch

    def _emit(message: str) -> None:
        if progress is not None:
            progress(message)

    out_dir = Path(out_dir)
    workspace_out = Path(workspace_out)
    results: list[BatchNavResult] = []

    for code in normalize_codes(codes):
        _emit(f"[{code}] 抓取淨值 ...")
        try:
            frame = fetch_nav(code, out_dir / code)
        except Exception as exc:  # noqa: BLE001 - one bad code must not abort
            log.debug("批次抓取 %s 失敗", code, exc_info=True)
            message = str(exc) or exc.__class__.__name__
            results.append(BatchNavResult(code, STATUS_FAILED, 0, message))
            _emit(f"[{code}] 失敗：{message}")
            continue

        if frame is None or getattr(frame, "empty", True):
            results.append(BatchNavResult(code, STATUS_FAILED, 0, EMPTY_NAV_MESSAGE))
            _emit(f"[{code}] 失敗：{EMPTY_NAV_MESSAGE}")
            continue

        rows = len(frame)
        source = _nav_path(out_dir / code, code)
        if not source.exists():
            # fetch_nav normally writes this file; keep the contract even when
            # a stubbed/impaired fetch returns the frame only.
            _write_frame(frame, source)

        target = _nav_path(workspace_out, code)
        if not force and target.exists():
            existing_rows = _count_csv_rows(target)
            if existing_rows >= rows:
                results.append(BatchNavResult(
                    code, STATUS_SKIPPED, existing_rows,
                    f"已存在 {existing_rows} 行",
                ))
                _emit(f"[{code}] 跳過（已存在 {existing_rows} 行）")
                continue

        workspace_out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        results.append(BatchNavResult(code, STATUS_OK, rows))
        _emit(f"[{code}] 完成（{rows} 行）")

    return results
