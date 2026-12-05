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
"""X 軸日期刻度的回歸測試（綜合技術指標 5 列子圖）。"""

import re
import unittest

import numpy as np
import pandas as pd

from fa.viz.charts import _technical_figure, plot_risk_metrics


def _technical_frame(rows: int = 260) -> pd.DataFrame:
    """固定內容的技術指標 DataFrame（欄位同 compute_technical 的輸出）。"""
    rng = np.random.default_rng(20260101)
    dates = pd.bdate_range("2024-01-02", periods=rows)
    nav = pd.Series(1.0 + np.cumsum(rng.normal(0, 0.004, rows)), index=range(rows))
    return pd.DataFrame({
        "Date": dates,
        "NAV": nav,
        "DailyReturn": nav.pct_change().fillna(0.0),
        "SMA5": nav.rolling(5).mean().bfill(),
        "SMA10": nav.rolling(10).mean().bfill(),
        "SMA60": nav.rolling(60).mean().bfill(),
        "SMA120": nav.rolling(120).mean().bfill(),
        "SMA250": nav.rolling(250).mean().bfill(),
        "BOLL_Mid": nav.rolling(20).mean().bfill(),
        "BOLL_Std": nav.rolling(20).std().fillna(0.0),
        "BOLL_Upper": nav.rolling(20).mean().bfill() + 2.0,
        "BOLL_Lower": nav.rolling(20).mean().bfill() - 2.0,
        "RSI": pd.Series(50.0, index=range(rows)),
        "MACD_DIF": pd.Series(0.0, index=range(rows)),
        "MACD_DEA": pd.Series(0.0, index=range(rows)),
        "MACD_Hist": pd.Series(0.0, index=range(rows)),
        "KDJ_K": pd.Series(50.0, index=range(rows)),
        "KDJ_D": pd.Series(50.0, index=range(rows)),
        "KDJ_J": pd.Series(50.0, index=range(rows)),
        "NAV_VOL": pd.Series(1.0, index=range(rows)),
        "NAV_DI_Plus": pd.Series(30.0, index=range(rows)),
        "NAV_DI_Minus": pd.Series(20.0, index=range(rows)),
        "NAV_DX": pd.Series(40.0, index=range(rows)),
    })


CFG = {"sma_windows": [5, 10, 60, 120, 250]}


def _x_axes(layout: dict) -> dict:
    """回傳 {xaxis, xaxis2, ...} 這些展開後的 X 軸。"""
    return {k: v for k, v in layout.items() if re.fullmatch(r"xaxis\d*", k)}


def _y_axes(layout: dict) -> dict:
    return {k: v for k, v in layout.items() if re.fullmatch(r"yaxis\d*", k)}


class TechnicalSubplotAxisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fig = _technical_figure(_technical_frame(), CFG, "999999")
        cls.layout = cls.fig.to_plotly_json()["layout"]

    def test_five_subplots(self) -> None:
        self.assertEqual(len(_x_axes(self.layout)), 5)
        self.assertEqual(len(_y_axes(self.layout)), 5)

    def test_every_row_shows_its_own_date_labels(self) -> None:
        # 根因回歸：shared_xaxes=True 預設把 rows 1-4 的 showticklabels 關掉。
        for name, axis in _x_axes(self.layout).items():
            self.assertIs(
                axis.get("showticklabels"), True,
                f"{name} 應顯示日期刻度標籤（shared_xaxes 的預設會把它設成 False）",
            )

    def test_upper_rows_use_compact_label_format(self) -> None:
        axes = _x_axes(self.layout)
        for i in range(1, 5):
            name = "xaxis" if i == 1 else f"xaxis{i}"
            stops = axes[name].get("tickformatstops") or []
            self.assertTrue(stops, f"{name} 應設定 tickformatstops")
            values = [stop.get("value") for stop in stops]
            self.assertIn("%Y-%m", values)
            # 標籤不能擠在一起：限制刻度數。
            self.assertLessEqual(axes[name].get("nticks"), 8)

    def test_layout_has_room_for_the_extra_label_rows(self) -> None:
        self.assertGreaterEqual(self.layout["height"], 700)
        # make_subplots 會把 vertical_spacing 烘進各列 domain，這裡量實際間距：
        # 5 列之間必須留出空隙，否則多出來的日期刻度會壓到下一列。
        domains = sorted(
            (_y_axes(self.layout)[k]["domain"] for k in _y_axes(self.layout)),
            key=lambda d: d[1],
        )
        for lower, upper in zip(domains, domains[1:]):
            self.assertGreaterEqual(
                round(upper[0] - lower[1], 4), 0.03,
                "子圖之間的空隙不足，日期刻度會與下一列重疊",
            )

    def test_html_renders_with_tick_labels(self) -> None:
        html = self.fig.to_html(include_plotlyjs=False, full_html=False)
        self.assertGreaterEqual(
            len(re.findall(r'"showticklabels"\s*:\s*true', html)), 5,
        )

    def test_shared_xaxes_is_kept(self) -> None:
        # 縮放要連動：同一個 match 群組的軸會互相 match。
        axes = _x_axes(self.layout)
        self.assertTrue(any("matches" in axis for axis in axes.values()))


class RiskMetricsAxisTests(unittest.TestCase):
    """2 列那張（NAV & Drawdown）沒有 shared_xaxes，日期兩列本來就都有。

    這張圖用不到逐列開標籤，所以只做「不要有被隱藏的 X 軸」的回歸檢查。
    """

    def test_both_rows_keep_date_labels(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            out = plot_risk_metrics(
                _technical_frame()[["Date", "NAV"]], {}, "999999", Path(tmp),
            )
            html = Path(out).read_text(encoding="utf-8")
        self.assertNotIn('"showticklabels":false', html)


if __name__ == "__main__":
    unittest.main()
