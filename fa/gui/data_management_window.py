# -*- coding: utf-8 -*-
"""G1 data management window.

Four read-only tabs on top of ``fa.application.data_management``:

* 資料覆蓋 — price/FX coverage rows for the selected window;
* 缺口 — the gaps ``detect_gaps`` derives from that report;
* 更新 — an ``UpdatePlan`` preview and, behind a confirmation, its execution;
* 更新紀錄 — the ``data_update_runs`` log.

The window never touches ``Repository`` or ``sqlite3`` directly: every query and
every write goes through the application service, and all long work runs on a
``WorkerBridge`` thread.  No download starts without an explicit click.
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from tkinter import messagebox, ttk
import tkinter as tk

from fa.application import data_management as service
from fa.gui.worker import WorkerBridge

log = logging.getLogger(__name__)

__all__ = [
    "COVERAGE_COLUMNS",
    "FRESHNESS_TABLE_COLUMNS",
    "GAP_COLUMNS",
    "LOG_COLUMNS",
    "PLAN_COLUMNS",
    "PROVIDER_HEALTH_COLUMNS",
    "DataManagementWindow",
    "coverage_rows",
    "freshness_rows",
    "gap_rows",
    "log_rows",
    "plan_rows",
    "provider_health_table_rows",
]

TAB_TITLES = (
    ("coverage", "資料覆蓋（價格／匯率／基準）"),
    ("gaps", "缺口（價格／匯率／基準）"),
    ("update", "更新"),
    ("history", "更新紀錄"),
    ("freshness", "新鮮度"),
)

COVERAGE_COLUMNS = (
    ("範圍", 70),
    ("代碼", 100),
    ("市場", 70),
    ("幣別", 60),
    ("筆數", 70),
    ("首日", 100),
    ("末日", 100),
    ("交易日", 80),
    ("覆蓋率", 80),
    ("狀態", 70),
)
GAP_COLUMNS = (
    ("範圍", 70),
    ("代碼", 100),
    ("種類", 140),
    ("起", 100),
    ("迄", 100),
    ("缺少", 70),
    ("嚴重度", 80),
    ("說明", 360),
)
PLAN_COLUMNS = (
    ("範圍", 70),
    ("下載", 260),
    ("起", 100),
    ("迄", 100),
)
LOG_COLUMNS = (
    ("更新 ID", 150),
    ("種類", 70),
    ("模式", 90),
    ("狀態", 80),
    ("請求時間", 140),
    ("新增", 60),
    ("更新", 60),
    ("revision", 70),
    ("錯誤", 200),
)

STATUS_TEXT = {"good": "良好", "warning": "注意", "poor": "不足", "invalid": "無效", "missing": "缺資料"}
_SCOPE_TEXT = {"price": "價格", "fx": "匯率", "benchmark": "基準"}

FRESHNESS_TABLE_COLUMNS = (
    ("代碼", 110),
    ("類型", 90),
    ("市場", 80),
    ("狀態", 130),
    ("原因", 220),
    ("應可得", 150),
    ("最新市場時間", 160),
    ("抓取時間", 160),
    ("提供者", 90),
)
PROVIDER_HEALTH_COLUMNS = (
    ("提供者", 120),
    ("種類", 80),
    ("健康狀態", 90),
    ("連續失敗", 80),
    ("最後成功", 140),
    ("錯誤代碼", 110),
)


def _number(value) -> str:
    return "—" if value is None else f"{value:,}"


def _percent(value) -> str:
    return "—" if value is None else f"{value:.2%}"


def _day(value) -> str:
    return "—" if value is None else value.isoformat()


def _split_codes(value) -> tuple[str, ...]:
    text = str(value or "").replace("，", ",")
    return tuple(item.strip() for item in text.split(",") if item.strip())


def coverage_rows(report) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    groups = (
        ("價格", report.price),
        ("匯率", report.fx),
        ("基準", getattr(report, "benchmark", ())),
    )
    for scope, entries in groups:
        for row in entries:
            rows.append(
                (
                    scope,
                    row.key,
                    row.market or "—",
                    row.currency or "—",
                    _number(row.rows),
                    _day(row.first_date),
                    _day(row.last_date),
                    _number(row.expected_sessions),
                    _percent(row.coverage),
                    STATUS_TEXT.get(row.status, row.status),
                )
            )
    return rows


def gap_rows(gaps) -> list[tuple[str, ...]]:
    severity = {"info": "資訊", "warning": "警告", "error": "錯誤"}
    return [
        (
            _SCOPE_TEXT.get(gap.scope, gap.scope),
            gap.key,
            gap.kind,
            _day(gap.start),
            _day(gap.end),
            _number(gap.missing_sessions),
            severity.get(gap.severity, gap.severity),
            gap.message,
        )
        for gap in gaps
    ]


def plan_rows(plan) -> list[tuple[str, ...]]:
    return [
        (
            _SCOPE_TEXT.get(segment.scope, segment.scope),
            "、".join(segment.keys),
            _day(segment.start),
            _day(segment.end),
        )
        for segment in plan.segments
    ]


def log_rows(records) -> list[tuple[str, ...]]:
    status = {"completed": "完成", "partial": "部分失敗", "failed": "失敗", "dry_run": "僅預覽"}
    rows = []
    for record in records:
        errors = record.get("errors") or []
        requested = record.get("requested_at")
        rows.append(
            (
                record.get("update_id", ""),
                record.get("kind", ""),
                record.get("mode", ""),
                status.get(record.get("status", ""), record.get("status", "")),
                requested.astimezone().strftime("%Y-%m-%d %H:%M") if requested else "—",
                _number(record.get("inserted")),
                _number(record.get("updated")),
                _number(record.get("revisions")),
                errors[0] if errors else "",
            )
        )
    return rows


def freshness_rows(report) -> list[tuple[str, ...]]:
    """Turn the H6 read model into table rows (pure, no widget access)."""

    from fa.application.freshness_report import STATE_TEXT

    rows: list[tuple[str, ...]] = []
    for row in report.get("assets") or ():
        state = str(row.get("state") or "")
        rows.append(
            (
                str(row.get("asset_id") or ""),
                str(row.get("data_type") or ""),
                str(row.get("market") or "—"),
                STATE_TEXT.get(state, state),
                str(row.get("reason_code") or ""),
                str(row.get("expected_available_at") or "—"),
                str(row.get("latest_market_timestamp") or "—"),
                str(row.get("latest_fetched_at") or "—"),
                str(row.get("provider") or "—"),
            )
        )
    return rows


def provider_health_table_rows(report) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    for row in report.get("providers") or ():
        rows.append(
            (
                str(row.get("provider") or ""),
                str(row.get("kind") or ""),
                str(row.get("health_state") or ""),
                str(row.get("consecutive_failures") or 0),
                str(row.get("last_success_at") or "—"),
                str(row.get("last_error_code") or "—"),
            )
        )
    return rows


# ---- worker jobs (module level: they must not capture widgets) -------------


def _freshness_job(reporter, repository_path, fund_code):
    from fa.application import freshness_report

    reporter.report("讀取資料新鮮度…")
    conn = freshness_report.open_read_only(repository_path)
    try:
        return freshness_report.build_freshness_report(conn, fund_code=fund_code)
    finally:
        conn.close()


def _coverage_job(reporter, request):
    reporter.report("讀取資料覆蓋…")
    return service.coverage_report(**request)


def _gaps_job(reporter, request):
    reporter.report("計算缺口…")
    report = service.coverage_report(**request)
    return report, service.detect_gaps(report, threshold=request.get("threshold", 0.95))


def _plan_job(reporter, request, repository_path):
    reporter.report("建立更新計畫…")
    return service.plan_update(request, repository_path=repository_path)


def _history_job(reporter, repository_path, limit):
    reporter.report("讀取更新紀錄…")
    return service.list_update_runs(repository_path=repository_path, limit=limit)


def _run_job(reporter, plan, repository_path):
    reporter.report("準備")
    for segment in plan.segments:
        label = _SCOPE_TEXT.get(segment.scope, segment.scope)
        reporter.report(f"下載{label}：{'、'.join(segment.keys)}")
    result = service.run_update(plan, repository_path=repository_path)
    reporter.report("寫入紀錄")
    return result


class DataManagementWindow(tk.Toplevel):
    """The four-tab data management window."""

    def __init__(
        self,
        parent,
        *,
        repository_path,
        on_close=None,
        service_module=service,
        bridge_factory=WorkerBridge,
    ):
        super().__init__(parent)
        self.title("資料管理 — Fund Analyzer")
        self.geometry("1080x720")
        self.repository_path = repository_path
        self.on_close = on_close
        self.service = service_module
        self.closed = False
        self.bridge = bridge_factory(self)
        self.last_report = None
        self._pending = False
        self.last_plan = None
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh_coverage()

    # ---- layout --------------------------------------------------------
    def _build_ui(self) -> None:
        controls = ttk.Frame(self, padding=(8, 6))
        controls.pack(fill="x")

        ttk.Label(controls, text="開始").grid(row=0, column=0, sticky="w")
        self.start_var = tk.StringVar(value=(date.today() - timedelta(days=365 * 3)).isoformat())
        ttk.Entry(controls, textvariable=self.start_var, width=12).grid(row=0, column=1, padx=(2, 8))

        ttk.Label(controls, text="結束").grid(row=0, column=2, sticky="w")
        self.end_var = tk.StringVar(value=date.today().isoformat())
        ttk.Entry(controls, textvariable=self.end_var, width=12).grid(row=0, column=3, padx=(2, 8))

        ttk.Label(controls, text="價格代碼").grid(row=0, column=4, sticky="w")
        self.tickers_var = tk.StringVar(value="")
        ttk.Entry(controls, textvariable=self.tickers_var, width=22).grid(row=0, column=5, padx=(2, 8))

        ttk.Label(controls, text="匯率").grid(row=0, column=6, sticky="w")
        self.currencies_var = tk.StringVar(value="")
        ttk.Entry(controls, textvariable=self.currencies_var, width=12).grid(row=0, column=7, padx=(2, 8))

        ttk.Label(controls, text="基準指數").grid(row=0, column=8, sticky="w")
        self.benchmark_var = tk.StringVar(value="")
        ttk.Entry(controls, textvariable=self.benchmark_var, width=14).grid(
            row=0, column=9, padx=(2, 8)
        )

        ttk.Label(controls, text="模式").grid(row=0, column=10, sticky="w")
        self.mode_var = tk.StringVar(value="missing")
        ttk.Combobox(
            controls, textvariable=self.mode_var, width=10, state="readonly",
            values=("missing", "incremental", "backfill"),
        ).grid(row=0, column=11, padx=(2, 8))

        ttk.Button(controls, text="重新整理", command=self.refresh_coverage).grid(row=0, column=12, padx=2)
        ttk.Button(controls, text="預覽更新", command=self.preview_update).grid(row=0, column=13, padx=2)
        self.run_button = ttk.Button(controls, text="執行更新", command=self.execute_update, state="disabled")
        self.run_button.grid(row=0, column=14, padx=2)
        self.run_button.state(["disabled"])

        self.status_var = tk.StringVar(value="就緒")
        ttk.Label(self, textvariable=self.status_var, anchor="w", padding=(8, 2)).pack(fill="x")

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        self.coverage_frame = ttk.Frame(self.notebook)
        self.coverage_tree = self._tree_tab(self.coverage_frame, COVERAGE_COLUMNS, height=18)
        self.gaps_frame = ttk.Frame(self.notebook)
        self.gap_tree = self._tree_tab(self.gaps_frame, GAP_COLUMNS, height=18)
        self.update_frame = ttk.Frame(self.notebook)
        self.plan_tree = self._tree_tab(self.update_frame, PLAN_COLUMNS, height=10, expand=False)
        self.plan_text = tk.Text(self.update_frame, height=8, wrap="word", state="disabled")
        self.plan_text.pack(fill="both", expand=True, padx=4, pady=(4, 4))
        self.history_frame = ttk.Frame(self.notebook)
        self.history_tree = self._tree_tab(self.history_frame, LOG_COLUMNS, height=18)
        self.freshness_frame = ttk.Frame(self.notebook)
        self.freshness_tree = self._tree_tab(
            self.freshness_frame, FRESHNESS_TABLE_COLUMNS, height=11
        )
        self.health_box = ttk.LabelFrame(
            self.freshness_frame, text="Provider 健康", padding=4
        )
        self.health_box.pack(fill="x", padx=4, pady=(0, 4))
        self.health_tree = self._tree_tab(
            self.health_box, PROVIDER_HEALTH_COLUMNS, height=3, expand=False
        )
        freshness_actions = ttk.Frame(self.freshness_frame)
        freshness_actions.pack(fill="x", padx=4, pady=(0, 4))
        ttk.Button(
            freshness_actions, text="重新整理新鮮度", command=self.refresh_freshness
        ).pack(side="left")
        ttk.Button(
            freshness_actions, text="刷新資料", command=self.execute_update
        ).pack(side="left", padx=4)

        for key, title in TAB_TITLES:
            self.notebook.add(getattr(self, f"{key}_frame"), text=title)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _tree_tab(self, parent, columns, *, height=12, expand=True):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, padx=4, pady=4)
        tree = ttk.Treeview(
            frame, columns=[name for name, _ in columns], show="headings", height=height
        )
        for name, width in columns:
            tree.heading(name, text=name)
            tree.column(name, width=width, anchor="w", stretch=name in ("說明", "下載", "錯誤"))
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side="left", fill="both", expand=expand)
        scrollbar.pack(side="right", fill="y")
        return tree

    # ---- helpers -------------------------------------------------------
    def _window_dates(self):
        try:
            start = date.fromisoformat(self.start_var.get().strip())
            end = date.fromisoformat(self.end_var.get().strip())
        except ValueError:
            self.status_var.set("日期格式必須是 YYYY-MM-DD")
            return None
        if start > end:
            self.status_var.set("開始日期不可晚於結束日期")
            return None
        return start, end

    def _request(self):
        dates = self._window_dates()
        if dates is None:
            return None
        start, end = dates
        tickers = list(_split_codes(self.tickers_var.get()))
        currencies = list(_split_codes(self.currencies_var.get()))
        request = self.service.UpdateRequest(
            tickers=tickers,
            currencies=currencies,
            benchmarks=_split_codes(self.benchmark_var.get()),
            start=start,
            end=end,
            mode=self.mode_var.get(),
        )
        return request

    def _query(self):
        dates = self._window_dates()
        if dates is None:
            return None
        start, end = dates
        query = {
            "repository_path": self.repository_path,
            "start": start,
            "end": end,
            "as_of": date.today(),
        }
        tickers = _split_codes(self.tickers_var.get())
        currencies = _split_codes(self.currencies_var.get())
        benchmarks = _split_codes(self.benchmark_var.get())
        if tickers:
            query["tickers"] = list(tickers)
        if currencies:
            query["currencies"] = list(currencies)
        if benchmarks:
            query["benchmarks"] = benchmarks
        return query

    @staticmethod
    def _fill(tree, rows) -> None:
        tree.delete(*tree.get_children())
        for index, row in enumerate(rows):
            tree.insert("", "end", iid=str(index), values=row)

    def _busy(self) -> bool:
        return self._pending or getattr(self.bridge, "is_running", False)

    def _submit(self, work, *args, on_result=None, on_progress=None) -> bool:
        """Submit one job unless another is pending or running.

        ``WorkerBridge`` keeps a single result slot; a job whose thread has
        finished but whose message has not been polled yet still owns that
        slot, so the window tracks a pending flag as well as ``is_running``.
        """
        if self.closed or self._busy():
            return False
        self._pending = True

        def done(ok, payload):
            self._pending = False
            if on_result is not None and not self.closed:
                on_result(ok, payload)

        self.bridge.submit(work, *args, on_result=done, on_progress=on_progress)
        return True

    # ---- actions -------------------------------------------------------
    def refresh_coverage(self) -> None:
        query = self._query()
        if query is None:
            return
        if self._busy():
            self.status_var.set("目前有工作進行中，請稍候再整理")
            return
        self.status_var.set("讀取資料覆蓋…")
        self._submit(_coverage_job, query, on_result=self._on_coverage)

    def _on_coverage(self, ok, payload) -> None:
        if self.closed:
            return
        if not ok:
            self.status_var.set(f"讀取資料覆蓋失敗：{payload}")
            return
        self.last_report = payload
        self._fill(self.coverage_tree, coverage_rows(payload))
        self.status_var.set(
            f"覆蓋：{len(payload.price)} 個價格序列、{len(payload.fx)} 個匯率序列、"
            f"{len(getattr(payload, 'benchmark', ()))} 個基準序列；"
            f"{payload.window.start} … {payload.window.end}"
        )
        self._load_gaps()

    def _load_gaps(self) -> None:
        if self._busy():
            return
        query = self._query()
        if query is None:
            return
        self._submit(_gaps_job, query, on_result=self._on_gaps)

    def _on_gaps(self, ok, payload) -> None:
        if self.closed:
            return
        if not ok:
            self.status_var.set(f"計算缺口失敗：{payload}")
            return
        _report, gaps = payload
        self._fill(self.gap_tree, gap_rows(gaps))
        if gaps:
            self.status_var.set(f"缺口 {len(gaps)} 項（依嚴重度排序）")
        self.refresh_history()

    def preview_update(self) -> None:
        request = self._request()
        if request is None or self._busy():
            return
        self.status_var.set("建立更新計畫…")
        self._submit(_plan_job, request, self.repository_path, on_result=self._on_plan)

    def _on_plan(self, ok, payload) -> None:
        if self.closed:
            return
        if not ok:
            self.status_var.set(f"建立更新計畫失敗：{payload}")
            return
        plan = payload
        self.last_plan = plan
        self._fill(self.plan_tree, plan_rows(plan))
        text = "\n".join(plan.describe())
        if plan.skipped:
            text += "\n" + "\n".join(plan.skipped)
        self._set_text(self.plan_text, text)
        self.notebook.select(self.update_frame)
        if plan.is_empty:
            self.run_button.state(["disabled"])
            self.status_var.set(plan.describe()[0])
        else:
            self.run_button.state(["!disabled"])
            self.status_var.set(f"更新計畫：{len(plan.segments)} 個區段，按「執行更新」下載")

    def execute_update(self) -> None:
        plan = self.last_plan
        if plan is None or plan.is_empty or self._busy():
            return
        if not messagebox.askyesno(
            "執行更新",
            "這會下載資料並寫入目前指定的資料庫。\n\n"
            + "\n".join(plan.describe())
            + "\n\n要繼續嗎？",
        ):
            self.status_var.set("已取消更新")
            return
        self.run_button.state(["disabled"])
        self._submit(
            _run_job, plan, self.repository_path,
            on_progress=self._on_progress, on_result=self._on_update,
        )

    def _on_progress(self, message) -> None:
        if not self.closed:
            self.status_var.set(f"進行中：{message}")

    def _on_update(self, ok, payload) -> None:
        if self.closed:
            return
        self.run_button.state(["!disabled"])
        if not ok:
            self.status_var.set(f"更新失敗：{payload}")
            self.refresh_history()
            return
        self.status_var.set(payload.summary_text())
        self.refresh_coverage()
        self.last_plan = None

    def refresh_history(self) -> None:
        if self._busy():
            return
        self._submit(_history_job, self.repository_path, 50, on_result=self._on_history)

    def _on_history(self, ok, payload) -> None:
        if self.closed:
            return
        if not ok:
            self.status_var.set(f"讀取更新紀錄失敗：{payload}")
            return
        self._fill(self.history_tree, log_rows(payload))

    def refresh_freshness(self) -> bool:
        """Load the H6 read model once (guarded by the shared ``_pending`` flag).

        Returns ``True`` when a job was submitted and ``False`` when the window
        is closed or another job is still running, so a caller (and a test) can
        tell "already refreshing" apart from "refreshed".
        """
        if self.closed or self._pending:
            return False
        self.status_var.set("讀取資料新鮮度…")
        self._submit(
            _freshness_job, self.repository_path, "", on_result=self._on_freshness
        )
        return True

    def _on_freshness(self, ok, payload) -> None:
        if self.closed:
            return
        if not ok:
            self.status_var.set(f"讀取資料新鮮度失敗：{payload}")
            return
        self._fill(self.freshness_tree, freshness_rows(payload))
        self._fill(self.health_tree, provider_health_table_rows(payload))
        assets = len(payload.get("assets") or ())
        history = len(payload.get("history") or ())
        self.status_var.set(f"新鮮度：{assets} 個序列、{history} 筆刷新紀錄")

    def _on_tab_changed(self, _event=None) -> None:
        if self.closed:
            return
        try:
            selected = self.notebook.nametowidget(self.notebook.select())
        except (tk.TclError, KeyError):
            return
        if selected is self.freshness_frame and not self.freshness_tree.get_children():
            self.refresh_freshness()

    def _set_text(self, widget, text: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    # ---- lifecycle -----------------------------------------------------
    def close(self, *, timeout: float = 2.0) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.bridge.close(timeout=timeout)
        finally:
            callback, self.on_close = self.on_close, None
            try:
                self.destroy()
            except tk.TclError:
                pass
            if callback is not None:
                callback()
