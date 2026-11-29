# -*- coding: utf-8 -*-
"""QDII 估算準確度評估視窗（QDII-D4）。

唯讀檢視器：只吃 :class:`fa.analysis.nav_evaluation.EvaluationReport`，
不連資料庫、不寫檔。表格內容由模組層的純函式產生，方便測試。
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from fa.analysis.nav_evaluation import (
    GROUP_KEYS,
    STATE_EXCLUDED,
    STATE_INCLUDED,
    STATE_PENDING,
)

STATE_LABELS = {
    STATE_INCLUDED: "計入",
    STATE_PENDING: "待官方 NAV",
    STATE_EXCLUDED: "排除",
}

EVALUATION_COLUMNS = (
    ("target_nav_date", "目標日", 100),
    ("fund_code", "基金代碼", 90),
    ("state", "狀態", 100),
    ("base_nav", "基準 NAV", 90),
    ("estimated_nav", "估算 NAV", 90),
    ("official_nav", "官方 NAV", 90),
    ("absolute_error", "絕對誤差", 90),
    ("relative_error", "相對誤差", 90),
    ("coverage_ratio", "覆蓋率", 80),
    ("data_quality", "資料品質", 80),
)

GROUP_TITLES = {
    "coverage": "覆蓋率分層",
    "data_quality": "資料品質",
    "fund_type": "基金類型",
    "holdings_scope": "持倉口徑",
    "holdings_quarter": "持倉季度",
    "model_version": "模型版本",
    "fund_code": "基金代碼",
    "market": "市場",
    "asset_type": "資產類型",
    "price_provider": "價格來源",
    "fx_provider": "匯率來源",
}


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value)


def _state_text(sample) -> str:
    return STATE_LABELS.get(sample.state, "—")


def evaluation_rows(report) -> list[tuple[str, ...]]:
    """把樣本攤成 Treeview 用的列（全部字串，欄數與標題一致）。"""
    rows: list[tuple[str, ...]] = []
    for sample in report.samples:
        record = {
            "target_nav_date": sample.target_nav_date,
            "fund_code": sample.fund_code,
            "state": _state_text(sample),
            "base_nav": sample.base_nav,
            "estimated_nav": sample.estimated_nav,
            "official_nav": sample.official_nav,
            "absolute_error": sample.absolute_error,
            "relative_error": sample.relative_error,
            "coverage_ratio": sample.coverage_ratio,
            "data_quality": sample.data_quality,
        }
        rows.append(tuple(_text(record[key]) for key, _title, _width
                          in EVALUATION_COLUMNS))
    return rows


def group_rows(report, by: str) -> list[tuple[str, ...]]:
    """回傳 ``[[表頭…], [列…], …]`` 形式的分組統計。"""
    if by not in GROUP_KEYS:
        raise ValueError(f"不支援的分組維度：{by}")
    header = (GROUP_TITLES.get(by, by), "樣本數 (n)", "待官方 NAV", "排除",
              "MAE", "RMSE", "MAPE (%)")
    buckets = (report.groups or {}).get(by) or {}
    rows: list[tuple[str, ...]] = [header]
    for bucket, metrics in buckets.items():
        rows.append((
            bucket,
            _text(metrics.get("n")),
            _text(metrics.get("pending")),
            _text(metrics.get("excluded")),
            _text(metrics.get("mae")),
            _text(metrics.get("rmse")),
            _text(metrics.get("mape")),
        ))
    return rows


class EvaluationWindow(tk.Toplevel):
    """唯讀評估結果視窗（表格只顯示，不提供寫入）。"""

    def __init__(self, master, report, *, title: str = "QDII 估算準確度評估"):
        super().__init__(master)
        self.title(title)
        self.geometry("1000x600")
        self.report = report

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=8, pady=8)

        summary = (
            f"版本 {report.evaluation_version}｜樣本 {len(report.samples)}"
            f"｜計入 {report.metrics.get('n') or 0}"
            f"｜待官方 NAV {report.metrics.get('pending') or 0}"
            f"｜排除 {report.metrics.get('excluded') or 0}"
        )
        ttk.Label(frame, text=summary).pack(anchor="w", pady=(0, 6))

        keys = [key for key, _title, _width in EVALUATION_COLUMNS]
        self.tree = ttk.Treeview(frame, columns=keys, show="headings", height=18)
        for key, heading, width in EVALUATION_COLUMNS:
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=width, anchor="w")
        for row in evaluation_rows(report):
            self.tree.insert("", "end", values=row)
        self.tree.pack(fill="both", expand=True)

        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")


__all__ = [
    "EVALUATION_COLUMNS",
    "EvaluationWindow",
    "GROUP_TITLES",
    "STATE_LABELS",
    "evaluation_rows",
    "group_rows",
]
