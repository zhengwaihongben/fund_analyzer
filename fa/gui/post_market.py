# -*- coding: utf-8 -*-
"""Post-market monitor window (QDII time-zone blind spot).

Monitor-M1: the status bar reports the US session state from
:mod:`fa.market.session`, the table shows each holding's quote time, age, session
and quality, and the headline is labelled as the **covered holdings average**,
never as a fund-level forecast.  The worker/queue/close lifecycle is unchanged.

Monitor-M4: the status bar also prints the provider's last success, the error
kind and a localised quality label; a summary block shows the seven M3 figures
(known contribution, covered average, coverage, stale weight, missing weight, FX
contribution, snapshot range) with a low-coverage alert; the table grows to the
15 columns of §15.3 with sortable weight/change/contribution/age headings and the
``fresh（即時）`` status vocabulary; the control row offers manual refresh, an
auto-refresh switch and the refresh interval; a failed refresh backs off
exponentially and never wipes the last good snapshot; and every ``after()``
callback goes through one registry that ``close()`` empties (M4-09).
"""
from __future__ import annotations

import datetime
import queue
import threading

import tkinter as tk
from tkinter import ttk
from zoneinfo import ZoneInfo

from fa.analysis.post_market import fetch_post_market_estimate
from fa.config import (
    MONITOR_DEFAULT_REFRESH_SECONDS,
    MONITOR_MIN_REFRESH_SECONDS,
)
from fa.gui.formatting import scope_text
from fa.gui.theme import TEXT_FAINT, TEXT_MUTED
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

_ET = ZoneInfo("America/New_York")
_IDLE_SESSIONS = ("CLOSED", "HOLIDAY", "UNKNOWN")

#: Hard ceiling for the failure backoff (M4-06).
MAX_REFRESH_BACKOFF_MS = 900_000
#: A refresh never runs faster than this, even if a payload asks for 1 second.
#: P9：下限改由 fa.config 提供（預設 5 秒），GUI 不再自己寫死。
MIN_REFRESH_INTERVAL_MS = max(1, MONITOR_MIN_REFRESH_SECONDS) * 1000
#: Below this coverage the covered average must not be read as a fund forecast.
LOW_COVERAGE_THRESHOLD = 0.6
#: Label of the "follow the session" choice in the interval combobox.
INTERVAL_AUTO_LABEL = "自動（依時段）"

#: 表格欄位定義（純資料，不碰 Tk；測試可直接斷言）。
#: P9：`settlement` 是「成交價」（只有收盤競價後才有值），`basis` 標明它憑什麼
#: 成為成交價（盤中未定稿／收盤競價／前收盤／隔夜）；`post` 只是最新報價。
TABLE_COLUMNS = ("ticker", "name", "weight", "market", "currency", "session",
                 "regular", "post", "settlement", "basis",
                 "local", "fx", "cny", "contribution",
                 "quote_time", "age", "status")
TABLE_HEADINGS = {
    "ticker": "代码",
    "name": "名称",
    "weight": "权重(%)",
    "market": "市场",
    "currency": "币别",
    "session": "工作阶段",
    "regular": "参考收市",
    "post": "最新报价",
    "settlement": "成交价",
    "basis": "成交基准",
    "local": "本地涨跌(%)",
    "fx": "汇率涨跌(%)",
    "cny": "人民币涨跌(%)",
    "contribution": "净值贡献",
    "quote_time": "报价时间(美东)",
    "age": "Age",
    "status": "状态",
}
TABLE_WIDTHS = {
    "ticker": 80, "name": 116, "weight": 62, "market": 60,
    "currency": 60, "session": 100, "regular": 84, "post": 84,
    "settlement": 84, "basis": 104,
    "local": 88, "fx": 88, "cny": 92, "contribution": 88,
    "quote_time": 128, "age": 58, "status": 150,
}
TABLE_SORTABLE = frozenset({"weight", "local", "contribution", "age"})
#: 右對齊的欄位（數字欄）。
TABLE_RIGHT_ALIGNED = frozenset({
    "weight", "regular", "post", "settlement", "local", "fx", "cny",
    "contribution", "age",
})

#: §15.3 status vocabulary: machine code + Chinese gloss (M4-04).
_QUALITY_TEXT = {
    "fresh": "fresh（即時）",
    "stale": "stale（過期）",
    "last_known": "last_known（最後已知）",
    "missing": "missing（缺資料）",
    "invalid": "invalid（無效）",
    "unsupported": "unsupported（不支援）",
}

_RATE_LIMIT_ALERT = "⏳ 已達 provider 速率限制，本輪不抓新報價（保留上一筆資料）"
_PROVIDER_FAILURE_ALERT = "⚠ provider 失敗，畫面上的數字是上一筆有效資料（非即時）"


def _bounded_timeout(timeout: float = 2.0) -> float:
    """Clamp a caller-supplied close wait to two seconds (spec T-7)."""
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        return 2.0
    if value != value:  # NaN
        return 2.0
    return min(max(value, 0.0), 2.0)


def _fetch_post_market_task(fund_code, save_dir, result_queue, *, now=None):
    """Background fetch.  Module level: it must reference no window object."""
    try:
        # Monitor-M5: every GUI fetch freezes a snapshot (best effort; a broken
        # cache only sets snapshot_saved=False, it never fails the fetch).
        data = fetch_post_market_estimate(fund_code, save_dir, now=now,
                                          persist=True)
        result_queue.put(("ok", data))
    except Exception as exc:  # noqa: BLE001 - 交給主線程顯示
        log.exception("盤後監控更新失敗")
        result_queue.put(("error", exc))


def _et_text(instant: datetime.datetime | None) -> str:
    if instant is None:
        return "--"
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=datetime.timezone.utc)
    return instant.astimezone(_ET).strftime("%Y-%m-%d %H:%M:%S %Z")


def _parse_instant(value) -> datetime.datetime | None:
    """Accept a ``datetime`` or an ISO-8601 string; never raise (M4-07)."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        instant = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            instant = datetime.datetime.fromisoformat(text)
        except ValueError:
            return None
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=datetime.timezone.utc)
    return instant


def _calendar_years(source: str | None) -> str:
    """Extract ``2023–2026`` from ``...USCalendar(2023-2026)+...``."""
    text = str(source or "")
    marker = "USCalendar("
    start = text.find(marker)
    if start < 0:
        return "未知"
    end = text.find(")", start)
    span = text[start + len(marker):end]
    return span.replace("-", "–") if span else "未知"


def _cell(value, fmt: str = "{:.2f}") -> str:
    """One table cell: a missing value is ``--``, never ``0.00`` (M4-03)."""
    if value is None or value == "":
        return "--"
    try:
        return fmt.format(value)
    except (TypeError, ValueError):
        return str(value)


class PostMarketWindow(tk.Toplevel):
    def __init__(self, master, fund_code, save_dir, on_close=None, clock=None):
        super().__init__(master)
        self.title(f"盘后/盘前监控 - {fund_code}")
        self.geometry("1220x700")
        self.fund_code = fund_code
        self.save_dir = save_dir
        self._on_close_callback = on_close
        self._clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))

        self.is_running = True
        self._fetching = False
        self._closed = False
        self.result_queue = queue.Queue()
        self._last_payload = None

        # 刷新節奏：base 由 session／使用者選擇決定，實際 delay 再套失敗退避
        self._base_interval_ms = max(1, MONITOR_DEFAULT_REFRESH_SECONDS) * 1000
        self._manual_interval_ms = None
        self._refresh_failures = 0
        self._last_error = None
        #: 向後相容的別名（M1 測試與舊呼叫點讀這個欄位）
        self._refresh_interval_ms = self._base_interval_ms

        # 生命週期：所有 after() 都經 _after() 登記，close() 之後不得再排
        self._after_ids: set = set()
        self._fetch_thread = None
        self._poll_id = None
        self._refresh_id = None

        # 排序狀態（M4-04）
        self._sort_column = None
        self._sort_desc = True

        self._build_ui()
        self.refresh_data()
        self._poll_id = self._after(200, self._poll_result_queue)

        # 窗口关闭时停止循环
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # -- layout ---------------------------------------------------------
    def _build_ui(self):
        # 顶部信息区
        top_frame = ttk.Frame(self, padding=10)
        top_frame.pack(fill="x")

        self.lbl_session = ttk.Label(top_frame, text="", font=("Arial", 9),
                                     foreground=TEXT_MUTED)
        self.lbl_session.pack(anchor="w", pady=(0, 4))

        self.lbl_estimate = ttk.Label(top_frame, text="计算中...", font=("Arial", 22, "bold"))
        self.lbl_estimate.pack(pady=4)

        self.lbl_detail = ttk.Label(top_frame, text="", font=("Arial", 11))
        self.lbl_detail.pack(pady=2)

        # M4-02：多行摘要（七個 M3 指標）與低覆蓋／provider 橫幅
        self.lbl_summary = ttk.Label(top_frame, text="", justify="left",
                                     font=("Arial", 10), wraplength=1160)
        self.lbl_summary.pack(anchor="w", pady=(4, 2))

        self.lbl_alert = ttk.Label(top_frame, text="", font=("Arial", 11, "bold"))
        self.lbl_alert.pack(anchor="w", pady=(2, 4))

        # M4-05：手動刷新／自動刷新開關／間隔
        ctrl = ttk.Frame(top_frame)
        ctrl.pack(anchor="w", pady=(0, 6))
        self.btn_refresh = ttk.Button(ctrl, text="手動刷新",
                                      command=self._on_manual_refresh)
        self.btn_refresh.pack(side="left")
        self.var_auto_refresh = tk.BooleanVar(value=True)
        self.chk_auto = ttk.Checkbutton(ctrl, text="自動刷新",
                                        variable=self.var_auto_refresh,
                                        command=self._on_auto_toggle)
        self.chk_auto.pack(side="left", padx=(8, 8))
        ttk.Label(ctrl, text="間隔").pack(side="left")
        self.cmb_interval = ttk.Combobox(
            ctrl, state="readonly", width=14,
            values=(INTERVAL_AUTO_LABEL, "30 秒", "60 秒", "120 秒",
                    "300 秒", "900 秒"))
        self.cmb_interval.set(INTERVAL_AUTO_LABEL)
        self.cmb_interval.pack(side="left", padx=(4, 0))
        self.cmb_interval.bind("<<ComboboxSelected>>",
                               lambda _event: self._on_interval_change())

        self.lbl_time = ttk.Label(top_frame, text="", foreground=TEXT_FAINT, font=("Arial", 9))
        self.lbl_time.pack(pady=2)

        # 表格区（M4：§15.3 的 15 欄，工作階段與市場各自成欄）
        # P9：欄位定義移到模組層（TABLE_*），方便無 Tk 的測試斷言。
        columns = TABLE_COLUMNS
        self.tree = ttk.Treeview(self, columns=columns, show="headings", height=12)
        for column in columns:
            if column in TABLE_SORTABLE:
                self.tree.heading(column, text=TABLE_HEADINGS[column],
                                  command=lambda c=column: self._sort_by(c))
            else:
                self.tree.heading(column, text=TABLE_HEADINGS[column])
            anchor = "w" if column == "name" else (
                "e" if column in TABLE_RIGHT_ALIGNED else "center")
            self.tree.column(column, width=TABLE_WIDTHS[column], anchor=anchor)

        self.tree.pack(fill="both", expand=True, padx=10, pady=10)

        # 颜色标签
        self.tree.tag_configure('positive', foreground='#e53935')  # 红色
        self.tree.tag_configure('negative', foreground='#43a047')  # 绿色
        self.tree.tag_configure('stale', foreground='#f39c12')     # 橙色
        self.tree.tag_configure('missing', foreground='#999999')   # 灰色
        self.tree.tag_configure('last_known', foreground='#607d8b')  # 藍灰

    # -- scheduling (single after() entry point: M4-09) -----------------
    def _after(self, delay_ms, callback):
        """The only place this window calls ``after()``; ids stay cancellable."""
        if self._closed or not self.is_running:
            return None
        after_id = self.after(int(delay_ms), callback)
        self._after_ids.add(after_id)
        return after_id

    def _schedule_refresh(self, delay_ms):
        if self._closed or not self.is_running:
            return None
        self._cancel_refresh_timer()
        self._refresh_id = self._after(delay_ms, self._on_refresh_timer)
        return self._refresh_id

    def _on_refresh_timer(self):
        self._refresh_id = None
        if self.var_auto_refresh.get():
            self.refresh_data()

    def _cancel_refresh_timer(self):
        after_id = self._refresh_id
        self._refresh_id = None
        if not after_id:
            return
        self._after_ids.discard(after_id)
        try:
            self.after_cancel(after_id)
        except Exception:  # noqa: BLE001 - 已銷毀的窗口不必噴錯
            log.debug("取消刷新定時器失敗: %s", after_id, exc_info=True)

    # -- refresh cadence (M4-05/M4-06) ----------------------------------
    def _next_delay_ms(self) -> int:
        base = max(int(self._base_interval_ms), MIN_REFRESH_INTERVAL_MS)
        factor = 2 ** min(int(self._refresh_failures), 10)
        return int(min(base * factor, MAX_REFRESH_BACKOFF_MS))

    def _apply_interval(self, data) -> None:
        if self._manual_interval_ms is not None:
            self._base_interval_ms = int(self._manual_interval_ms)
            self._refresh_interval_ms = self._base_interval_ms
            return
        interval = max(1, MONITOR_DEFAULT_REFRESH_SECONDS)
        session = (data or {}).get("session") or {}
        try:
            interval = int(session.get("refresh_interval_seconds") or max(1, MONITOR_DEFAULT_REFRESH_SECONDS))
        except (TypeError, ValueError):
            interval = max(1, MONITOR_DEFAULT_REFRESH_SECONDS)
        self._base_interval_ms = max(1, interval) * 1000
        self._refresh_interval_ms = self._base_interval_ms

    def _on_manual_refresh(self) -> None:
        self.refresh_data(manual=True)

    def _on_auto_toggle(self) -> None:
        if not self.var_auto_refresh.get():
            self._cancel_refresh_timer()
            return
        self._schedule_refresh(self._next_delay_ms())

    def _on_interval_change(self) -> None:
        label = str(self.cmb_interval.get())
        if label == INTERVAL_AUTO_LABEL:
            self._manual_interval_ms = None
        else:
            digits = "".join(ch for ch in label if ch.isdigit())
            self._manual_interval_ms = (int(digits) * 1000) if digits else None
        self._apply_interval(self._last_payload)
        self._cancel_refresh_timer()
        if self.var_auto_refresh.get():
            self._schedule_refresh(self._next_delay_ms())

    # -- data fetch ------------------------------------------------------
    def refresh_data(self, *, manual: bool = False):
        """啟動一次後台拉取；下一輪在上一輪完成後才排隊，避免任務堆疊。"""
        if self._closed or not self.is_running or self._fetching:
            return
        self._fetching = True
        if manual:
            log.debug("[%s] 手動刷新", self.fund_code)

        self._fetch_thread = threading.Thread(
            target=_fetch_post_market_task,
            args=(self.fund_code, self.save_dir, self.result_queue),
            kwargs={"now": self._clock()},
            daemon=True,
            name="post-market-worker",
        )
        self._fetch_thread.start()

    def _poll_result_queue(self):
        """主線程輪詢拉取結果，並在完成後才安排下一輪刷新。"""
        if self._closed or not self.is_running:
            return
        try:
            while True:
                status, payload = self.result_queue.get_nowait()
                self._fetching = False
                if status == "ok":
                    self._update_ui(payload)
                else:
                    log.warning("盤後監控刷新失敗: %s", payload)
                    self._show_provider_failure(payload)
                # 只有這一輪真正結束後才排下一輪，避免多個線程同時拉取
                if self.var_auto_refresh.get():
                    self._schedule_refresh(self._next_delay_ms())
        except queue.Empty:
            pass
        self._poll_id = self._after(1000, self._poll_result_queue)

    # -- provider failure (M4-07) ---------------------------------------
    def _show_provider_failure(self, error):
        """Keep the previous snapshot and surface error kind + data time (D6)."""
        if self._closed or not self.is_running:
            return
        kind = type(error).__name__
        self._last_error = f"{kind}: {error}"
        self._refresh_failures = min(int(self._refresh_failures) + 1, 10)
        provider = (self._last_payload or {}).get("provider") or {}
        snapshot = (self._last_payload or {}).get("snapshot") or {}
        parts = [f"provider error: {kind}"]
        error_kind = str(provider.get("error_kind") or "").strip()
        if error_kind:
            parts.append(f"錯誤類型：{error_kind}")
        data_time = _parse_instant(snapshot.get("fetched_at"))
        if data_time is not None:
            parts.append(f"資料時間：{_et_text(data_time)}")
        last_ok = _parse_instant(provider.get("last_success_at"))
        if last_ok is not None:
            parts.append(f"上次成功更新：{_et_text(last_ok)}")
        parts.append("保留上一筆資料（非即時）")
        self.lbl_session.configure(text="｜".join(parts), foreground="#b71c1c")
        self.lbl_alert.configure(text=_PROVIDER_FAILURE_ALERT, foreground="#b71c1c")

    # -- status line -----------------------------------------------------
    def _status_text(self, code) -> str:
        return _QUALITY_TEXT.get(str(code or ""), str(code or "--"))

    def _session_line(self, data) -> str:
        session = data.get("session") or {}
        snapshot = data.get("snapshot") or {}
        provider = data.get("provider") or {}
        state = session.get("session_state") or "UNKNOWN"
        years = _calendar_years(session.get("calendar_source"))
        current = self._clock()
        first, last = (snapshot.get("time_range") or [None, None])[:2]
        span = "--"
        if first is not None and last is not None:
            span = f"{_et_text(first)[11:16]}–{_et_text(last)[11:16]}"
        fetched_at = snapshot.get("fetched_at")
        provider_ok = "ok" if provider.get("ok") else "error"
        provider_error = provider.get("error")
        error_kind = str(provider.get("error_kind") or "").strip()
        quality = "last_known" if state in _IDLE_SESSIONS else data.get("overall_quality", "--")
        market = str(session.get("market") or "US")
        line = (
            f"Market：{market}｜Session：{state}｜美東：{_et_text(current)}"
            f"｜snapshot：{span}｜fetched_at：{_et_text(fetched_at)}"
            f"｜provider：{provider.get('provider', 'yfinance')}（{provider_ok}）"
            f"｜品質：{self._status_text(quality)}｜日曆：{years}"
        )
        if provider_error:
            line += f"｜provider error：{provider_error}"
        if error_kind:
            line += f"｜錯誤類型：{error_kind}"
        last_ok = _parse_instant(provider.get("last_success_at"))
        if last_ok is not None:
            line += f"｜上次成功更新：{_et_text(last_ok)}"
        if state == "UNKNOWN":
            line += f"｜日曆只到 {years}，未收錄此年份（最後已知資料，非即時）"
        elif state in ("CLOSED", "HOLIDAY"):
            line += "｜休市（最後已知資料，非即時）"
        elif state == "OVERNIGHT":
            trade_date = (session.get("trade_date")
                          or session.get("session_date") or "--")
            line += f"｜隔夜交易中（21:00–04:00，本筆歸屬交易日 {trade_date}）"
            if data.get("session_quotes_supported") is False:
                line += ("｜行情來源不提供隔夜資料（provider 未宣告 OVERNIGHT），"
                         "本段不提供報價；NAV 錨點仍是 16:00 收盤競價")
        elif state == "PAUSE":
            line += "｜維護空窗（20:00–21:00 無交易，下一場 21:00 開）"
        elif state == "EARLY_CLOSE":
            line += "｜早收後（13:00 收市）"
        return line

    # -- summary block (M4-02) -------------------------------------------
    def _format_summary(self, data) -> str:
        def pct(value):
            return "—" if value is None else f"{float(value) * 100:.1f}%"

        def signed(value):
            return "—" if value is None else f"{value:+.2f}%"

        snapshot = data.get("snapshot") or {}
        first, last = (snapshot.get("time_range") or [None, None])[:2]
        if first is not None and last is not None:
            span = f"{_et_text(first)[:16]}–{_et_text(last)[11:16]} ET"
        else:
            span = "—"
        fx = data.get("fx_contribution")
        fx_text = "—（無資料）" if fx is None else f"{float(fx):+.2f}%"
        missing_weight = data.get("missing_weight")
        unsupported_weight = data.get("unsupported_weight")
        if missing_weight is None and unsupported_weight is None:
            missing_text = "—"
        else:
            missing_text = (f"{(float(missing_weight or 0.0) + float(unsupported_weight or 0.0)) * 100:.1f}%")
        return "\n".join([
            f"已知淨值貢獻：{signed(data.get('known_nav_contribution'))}"
            f"｜已覆蓋平均：{signed(data.get('estimate_return'))}（非基金預估漲幅）",
            f"覆蓋率：{pct(data.get('coverage_ratio'))}"
            f"｜過期權重：{pct(data.get('stale_weight'))}"
            f"｜缺資料權重：{missing_text}（含不支援資產）",
            f"FX 貢獻：{fx_text}",
            f"snapshot 時間範圍：{span}",
        ])

    def _format_alert(self, data) -> str:
        coverage = data.get("coverage_ratio")
        if coverage is not None and coverage < LOW_COVERAGE_THRESHOLD:
            return (f"⚠ 覆蓋率過低：僅 {float(coverage) * 100:.1f}% 持倉有有效報價，"
                    "其餘不計入")
        return ""

    # -- rows ------------------------------------------------------------
    def _sort_key(self, holding, column):
        if column == "weight":
            value = holding.get("weight")
        elif column == "change":
            value = holding.get("change_pct")
        elif column == "contribution":
            value = holding.get("nav_contribution")
        elif column == "age":
            value = holding.get("quote_age_seconds")
        else:
            value = None
        return (value is not None, value if value is not None else 0.0)

    def _sort_by(self, column) -> None:
        if self._closed:
            return
        if self._sort_column == column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column, self._sort_desc = column, True
        if self._last_payload is not None:
            self._render_rows(self._last_payload)

    def _render_rows(self, data):
        for item in self.tree.get_children():
            self.tree.delete(item)

        holdings = list((data or {}).get("holdings") or [])
        if self._sort_column is not None:
            holdings.sort(key=lambda row: self._sort_key(row, self._sort_column),
                          reverse=self._sort_desc)

        session_state = (data.get("session") or {}).get("session_state") or "UNKNOWN"
        for holding in holdings:
            change_val = holding.get("cny_change")
            if change_val is None:
                change_val = holding.get("change_pct")
            quality = holding.get("quality_status") or (
                "last_known" if session_state in _IDLE_SESSIONS else "missing"
            )
            if quality in ("missing", "invalid"):
                tag = "missing"
            elif quality == "stale":
                tag = "stale"
            elif quality == "last_known":
                tag = "last_known"
            elif change_val is not None and change_val > 0:
                tag = "positive"
            elif change_val is not None and change_val < 0:
                tag = "negative"
            else:
                tag = ""

            quote_time = holding.get("quote_time")
            quote_time_str = _et_text(quote_time)[11:19] + " ET" if quote_time else "--"
            age = holding.get("quote_age_seconds")
            age_str = f"{age}s" if age is not None else "--"
            status_code = holding.get("status_code") or holding.get("status")

            self.tree.insert("", "end", values=(
                holding.get("ticker") or "--",
                holding.get("name") or "",
                _cell(holding.get("weight")),
                holding.get("market") or "--",
                holding.get("currency") or "--",
                holding.get("quote_session") or "--",
                _cell(holding.get("regular_price")),
                _cell(holding.get("post_price")),
                _cell(holding.get("settlement_price")),
                holding.get("quote_basis_label") or "--",
                _cell(holding.get("local_change"), "{:+.2f}%"),
                _cell(holding.get("fx_change"), "{:+.2f}%"),
                _cell(holding.get("cny_change"), "{:+.2f}%"),
                _cell(holding.get("nav_contribution"), "{:+.2f}%"),
                quote_time_str, age_str,
                self._status_text(status_code),
            ), tags=(tag,))

    # -- provider payload -------------------------------------------------
    def _update_error_ui(self, data):
        """A failed refresh never wipes the last good snapshot (M4-08)."""
        messages = data.get("messages") or []
        message = messages[0] if messages else "刷新失敗"
        if self._last_payload is None:
            self.tree.delete(*self.tree.get_children())
            self.lbl_estimate.configure(text="無有效報價（非基金預估漲幅）",
                                        foreground=TEXT_FAINT)
            self.lbl_summary.configure(text="")
            self.lbl_alert.configure(text=f"⚠ {message}", foreground="#b71c1c")
        else:
            snapshot = (self._last_payload or {}).get("snapshot") or {}
            data_time = _parse_instant(snapshot.get("fetched_at"))
            stamp = _et_text(data_time) if data_time is not None else "--"
            self.lbl_alert.configure(
                text=f"⚠ {message}｜保留上一筆有效資料（非即時）｜資料時間：{stamp}",
                foreground="#b71c1c")
        self.lbl_time.configure(
            text=f"最后更新: {_et_text(self._clock())} (非即時，等待下一次成功刷新)"
        )

    def _update_ui(self, data):
        if self._closed or not self.is_running:
            return
        if str(data.get("status") or "").lower() == "error":
            self._update_error_ui(data)
            return
        self._last_payload = data
        self._refresh_failures = 0
        self._last_error = None

        # 刷新節奏由 session 決定（CLOSED/HOLIDAY/UNKNOWN 退避），不可寫死 60 秒。
        self._apply_interval(data)

        # 更新顶部大字：已覆蓋持倉平均（非基金預估漲幅）
        est = data.get("estimate_return")
        if est is not None:
            color = "#e53935" if est > 0 else "#43a047" if est < 0 else "#333333"
            self.lbl_estimate.configure(
                text=f"已覆蓋持倉平均：{est:+.2f}%（非基金預估漲幅）",
                foreground=color,
            )
        else:
            self.lbl_estimate.configure(text="無有效報價（非基金預估漲幅）",
                                        foreground=TEXT_FAINT)

        # 昨日实际与期货参考
        yest = data.get("yesterday_official_return")
        nq = data.get("nq_futures_return")
        yest_str = f"{yest:+.2f}%" if yest is not None else "N/A"
        nq_str = f"{nq:+.2f}%" if nq is not None else "N/A"

        # 盤後預估的覆蓋率：避免把「只有部分持倉有盤後數據」的結果
        # 當成整檔基金的漲跌（Coverage Ratio + 對淨值的實際貢獻）
        cov = data.get("coverage_ratio")
        contrib = data.get("covered_weighted_return")

        detail = f"昨日实际净值: {yest_str}  |  纳指期货: {nq_str}"
        if cov is not None:
            detail += f"  |  持仓覆盖: {cov*100:.1f}%"
        if contrib is not None:
            detail += f"  |  已覆盖部分对净值贡献: {contrib:+.2f}%"
        uncovered = data.get("uncovered_weight")
        if uncovered is not None and uncovered > 0:
            detail += f"  |  未覆盖权重: {uncovered*100:.1f}%（未估算）"
        mapping = data.get("mapping") or {}
        if mapping.get("unmapped"):
            detail += "  |  未映射代码: " + "、".join(mapping["unmapped"])

        messages = data.get("messages") or []
        if messages:
            detail += f"  |  {messages[0]}"
        self.lbl_detail.configure(text=detail)

        # M3：口徑、三段拆解、五桶權重（最小新增，版面沿用既有 detail 標籤）
        detail_lines = []
        holdings_scope = data.get("holdings_scope")
        scope_label = data.get("scope_label")
        if holdings_scope or scope_label:
            scope_str = scope_text(holdings_scope) if holdings_scope else "--"
            detail_lines.append(f"口径：{scope_str} · {scope_label or '--'}")

        local_pct = data.get("local_contribution")
        fx_pct = data.get("fx_contribution")
        interaction_pct = data.get("interaction_contribution")
        known_pct = data.get("known_nav_contribution")
        if None not in (local_pct, fx_pct, interaction_pct, known_pct):
            detail_lines.append(
                f"贡献拆解：本地 {local_pct:+.2f}% + 汇率 {fx_pct:+.2f}%"
                f" + 交叉项 {interaction_pct:+.2f}% = 净值贡献 {known_pct:+.2f}%"
            )

        weights = data.get("weights") or {}
        if weights:
            detail_lines.append(
                "权重分桶：覆盖 {covered:.2%} / 过旧 {stale:.2%} / 缺失 {missing:.2%}"
                " / 未支援 {unsupported:.2%} / 未揭露 {undisclosed:.2%}".format(
                    covered=weights.get("covered") or 0.0,
                    stale=weights.get("stale") or 0.0,
                    missing=weights.get("missing") or 0.0,
                    unsupported=weights.get("unsupported") or 0.0,
                    undisclosed=weights.get("undisclosed") or 0.0,
                )
            )

        if cov is not None and cov < 0.10:
            detail_lines.append(
                f"覆盖过低（{cov:.1%}）：已覆盖持仓平均值不是基金涨跌"
            )
        if detail_lines:
            self.lbl_detail.configure(text=detail + "\n" + "\n".join(detail_lines))

        self.lbl_summary.configure(text=self._format_summary(data))

        # alert：低覆蓋 → 紅字；rate-limited → 橘字（不得混成 provider error）
        alert = self._format_alert(data)
        provider = data.get("provider") or {}
        if provider.get("unavailable_reason") == "rate-limited":
            self.lbl_alert.configure(text=_RATE_LIMIT_ALERT, foreground="#e65100")
        else:
            self.lbl_alert.configure(text=alert,
                                     foreground="#b71c1c" if alert else "#333333")

        now_str = _et_text(self._clock())
        self.lbl_time.configure(
            text=f"最后更新: {now_str} (每 {self._base_interval_ms // 1000} 秒自动刷新)"
        )
        self.lbl_session.configure(text=self._session_line(data),
                                   foreground="#b71c1c" if (
                                       (data.get("provider") or {}).get("error")
                                   ) else TEXT_MUTED)

        self._render_rows(data)

    # -- lifecycle -------------------------------------------------------
    def close(self, *, timeout: float = 2.0):
        """停止刷新循環：取消定時器、等拉取線程退出，再銷毀窗口。"""
        if self._closed:
            return
        self._closed = True
        self.is_running = False

        for after_id in (self._poll_id, self._refresh_id):
            if after_id:
                self._after_ids.discard(after_id)
                try:
                    self.after_cancel(after_id)
                except Exception:  # noqa: BLE001 - 關窗時不必噴錯
                    log.debug("取消定時器失敗: %s", after_id, exc_info=True)
        self._poll_id = self._refresh_id = None

        for after_id in sorted(self._after_ids):
            try:
                self.after_cancel(after_id)
            except Exception:  # noqa: BLE001 - 關窗時不必噴錯
                log.debug("取消殘留定時器失敗: %s", after_id, exc_info=True)
        self._after_ids.clear()

        thread = self._fetch_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=_bounded_timeout(timeout))

        try:
            self.destroy()
        finally:
            callback = self._on_close_callback
            if callback is not None:
                try:
                    callback()
                except Exception:  # noqa: BLE001 - 回調失敗不影響關窗
                    log.debug("盤後監控窗口關閉回調失敗", exc_info=True)

    def on_close(self):
        self.close()
