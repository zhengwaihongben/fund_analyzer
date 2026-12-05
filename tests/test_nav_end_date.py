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
"""``fetch_nav`` / ``analyze_fund`` 的結束日期（end_date）行為。"""

from pathlib import Path

import pandas as pd
import pytest

from fa.data import nav as nav_mod
from fa import pipeline


CODE = "000001"


def _raw_frame() -> pd.DataFrame:
    """貼近 akshare 輸出的原始淨值表：三欄、全部字串型。"""
    rows = [
        ("2024-01-01", 1.00, "0.00"),
        ("2024-01-02", 1.06, "6.00"),
        ("2024-01-03", 1.12, "5.66"),
        ("2024-01-04", 1.18, "5.36"),
        ("2024-01-05", 1.24, "5.08"),
        ("2024-01-06", 1.30, "4.84"),
        ("2024-01-07", 1.36, "4.62"),
        ("2024-01-08", 1.42, "4.41"),
        ("2024-01-09", 1.48, "4.23"),
        ("2024-01-10", 1.55, "4.05"),
    ]
    return pd.DataFrame(
        {
            "净值日期": [r[0] for r in rows],
            "单位净值": [f"{r[1]:.2f}" for r in rows],
            "日增长率": [r[2] for r in rows],
        }
    )


@pytest.fixture
def raw_patch(monkeypatch):
    monkeypatch.setattr(nav_mod, "_load_raw_nav", lambda code: _raw_frame())


def _csv_path(save_dir: Path) -> Path:
    return save_dir / f"{CODE}_daily_nav.csv"


def test_end_date_none_keeps_all_rows(tmp_path, raw_patch):
    frame = nav_mod.fetch_nav(CODE, tmp_path)

    assert len(frame) == 10
    assert list(frame.columns) == ["Date", "NAV", "DailyReturn"]
    assert _csv_path(tmp_path).exists()
    assert len(pd.read_csv(_csv_path(tmp_path))) == 10


def test_end_date_truncates_rows_and_csv(tmp_path, raw_patch):
    frame = nav_mod.fetch_nav(CODE, tmp_path, end_date="2024-01-05")

    assert len(frame) == 5
    assert frame["Date"].max() == pd.Timestamp("2024-01-05")
    csv = pd.read_csv(_csv_path(tmp_path))
    assert len(csv) == 5
    assert csv["Date"].max() == "2024-01-05"


def test_start_and_end_date_closed_interval(tmp_path, raw_patch):
    frame = nav_mod.fetch_nav(
        CODE, tmp_path, start_date="2024-01-03", end_date="2024-01-06"
    )

    assert len(frame) == 4
    assert frame["Date"].min() == pd.Timestamp("2024-01-03")
    assert frame["Date"].max() == pd.Timestamp("2024-01-06")


def test_end_date_after_last_day_is_clamped(tmp_path, raw_patch):
    frame = nav_mod.fetch_nav(CODE, tmp_path, end_date="2024-02-01")

    assert len(frame) == 10
    assert frame["Date"].max() == pd.Timestamp("2024-01-10")


def test_end_date_before_first_day_returns_empty_without_csv(tmp_path, raw_patch):
    frame = nav_mod.fetch_nav(CODE, tmp_path, end_date="2023-12-01")

    assert frame.empty
    assert not _csv_path(tmp_path).exists()


def test_invalid_end_date_is_treated_as_missing(tmp_path, raw_patch):
    frame = nav_mod.fetch_nav(CODE, tmp_path, end_date="not-a-date")

    assert len(frame) == 10


def test_pipeline_passes_end_date_and_records_it(tmp_path, monkeypatch):
    seen = {}

    def fake_fetch_nav(fund_code, save_dir, start_date=None, end_date=None):
        seen.update(
            fund_code=fund_code,
            start_date=start_date,
            end_date=end_date,
        )
        return pd.DataFrame()

    monkeypatch.setattr(pipeline, "fetch_nav", fake_fetch_nav)
    monkeypatch.setattr(pipeline, "fetch_aum", lambda code: (None, None))

    summary = pipeline.analyze_fund(
        CODE, base_output=tmp_path, cfg={"end_date": "2024-01-05"}
    )

    assert seen["end_date"] == "2024-01-05"
    assert summary["end_date"] == "2024-01-05"
    assert summary["success"] is False
    assert "2024-01-05" in summary["error"]
