# -*- coding: utf-8 -*-
"""Post-market monitor window (QDII time-zone blind spot).

Monitor-M1: the status bar reports the US session state from
:mod:`fa.market.session`, the table shows each holding's quote time, age, session
and quality, and the headline is labelled as the **covered holdings average**,
never as a fund-level forecast.  The worker/queue/close lifecycle is unchanged.
"""
from __future__ import annotations

import datetime
import queue
import threading

import tkinter as tk
from tkinter import ttk
from zoneinfo import ZoneInfo

from fa.analysis.post_market import fetch_post_market_estimate
from fa.gui.formatting import scope_text
from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

_ET = ZoneInfo("America/New_York")
_IDLE_SESSIONS = ("CLOSED", "HOLIDAY", "UNKNOWN")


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
        data = fetch_post_market_estimate(fund_code, save_dir, now=now)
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


class PostMarketWindow(tk.Toplevel):
    def __init__(self, master, fund_code, save_dir, on_close=None, clock=None):
        super().__init__(master)
        self.title(f"盘后/盘前监控 - {fund_code}")
        self.geometry("1100x620")
        self.fund_code = fund_code
        self.save_dir = save_dir
        self._on_close_callback = on_close
        self._clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))

        self.is_running = True
        self._fetching = False
        self._closed = False
        self.result_queue = queue.Queue()
        self._last_payload = None
        self._refresh_interval_ms = 60000

        # 生命週期：close() 之後不再排任何 after() 定時器
        self._fetch_thread = None
        self._poll_id = None
        self._refresh_id = None

        self._build_ui()
        self.refresh_data()
        self._poll_id = self.after(200, self._poll_result_queue)

        # 窗口关闭时停止循环
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self):
        # 顶部信息区
        top_frame = ttk.Frame(self, padding=10)
        top_frame.pack(fill="x")

        self.lbl_session = ttk.Label(top_frame, text="", font=("Arial", 9),
                                     foreground="#555555")
        self.lbl_session.pack(anchor="w", pady=(0, 4))

        self.lbl_estimate = ttk.Label(top_frame, text="计算中...", font=("Arial", 22, "bold"))
        self.lbl_estimate.pack(pady=4)

        self.lbl_detail = ttk.Label(top_frame, text="", font=("Arial", 11))
        self.lbl_detail.pack(pady=2)

        self.lbl_time = ttk.Label(top_frame, text="", foreground="#888888", font=("Arial", 9))
        self.lbl_time.pack(pady=2)

        # 表格区（M3：拆分本地/汇率/交叉项，工作階段移到上方 session 行）
        columns = ("ticker", "name", "weight", "currency", "regular", "post",
                   "local", "fx", "cny", "contribution", "quote_time", "age",
                   "status")
        self.tree = ttk.Treeview(self, columns=columns, show="headings", height=12)
        self.tree.heading("ticker", text="代码")
        self.tree.heading("name", text="名称")
        self.tree.heading("weight", text="权重(%)")
        self.tree.heading("currency", text="币别")
        self.tree.heading("regular", text="参考收市")
        self.tree.heading("post", text="最新报价")
        self.tree.heading("local", text="本地涨跌(%)")
        self.tree.heading("fx", text="汇率涨跌(%)")
        self.tree.heading("cny", text="人民币涨跌(%)")
        self.tree.heading("contribution", text="净值贡献")
        self.tree.heading("quote_time", text="报价时间(美东)")
        self.tree.heading("age", text="Age")
        self.tree.heading("status", text="状态")

        self.tree.column("ticker", width=80, anchor="center")
        self.tree.column("name", width=120, anchor="w")
        self.tree.column("weight", width=62, anchor="e")
        self.tree.column("currency", width=54, anchor="center")
        self.tree.column("regular", width=82, anchor="e")
        self.tree.column("post", width=82, anchor="e")
        self.tree.column("local", width=82, anchor="e")
        self.tree.column("fx", width=82, anchor="e")
        self.tree.column("cny", width=88, anchor="e")
        self.tree.column("contribution", width=78, anchor="e")
        self.tree.column("quote_time", width=130, anchor="center")
        self.tree.column("age", width=60, anchor="e")
        self.tree.column("status", width=120, anchor="center")

        self.tree.pack(fill="both", expand=True, padx=10, pady=10)

        # 颜色标签
        self.tree.tag_configure('positive', foreground='#e53935')  # 红色
        self.tree.tag_configure('negative', foreground='#43a047')  # 绿色
        self.tree.tag_configure('stale', foreground='#f39c12')     # 橙色
        self.tree.tag_configure('missing', foreground='#999999')   # 灰色
        self.tree.tag_configure('last_known', foreground='#607d8b')  # 藍灰

    def refresh_data(self):
        """啟動一次後台拉取；下一輪在上一輪完成後才排隊，避免任務堆疊。"""
        if self._closed or not self.is_running or self._fetching:
            return
        self._fetching = True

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
                    interval = 60
                    session = payload.get("session") or {}
                    try:
                        interval = int(session.get("refresh_interval_seconds") or 60)
                    except (TypeError, ValueError):
                        interval = 60
                    self._refresh_interval_ms = max(1, interval) * 1000
                else:
                    log.warning("盤後監控刷新失敗: %s", payload)
                    self._show_provider_failure(payload)
                # 只有這一輪真正結束後才排下一輪，避免多個線程同時拉取
                self._refresh_id = self.after(self._refresh_interval_ms, self.refresh_data)
        except queue.Empty:
            pass
        self._poll_id = self.after(1000, self._poll_result_queue)

    def _show_provider_failure(self, error):
        """Keep the previous snapshot and surface the limitation (D6)."""
        kind = type(error).__name__
        last = ""
        if self._last_payload is not None:
            provider = self._last_payload.get("provider") or {}
            if provider.get("last_success_at"):
                last = f"｜上次成功更新：{provider['last_success_at']}"
        self.lbl_session.configure(
            text=f"provider error: {kind}{last}｜保留上一筆資料（非即時）",
            foreground="#b71c1c",
        )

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
        quality = "last_known" if state in _IDLE_SESSIONS else data.get("overall_quality", "--")
        line = (
            f"Market：US｜Session：{state}｜美東：{_et_text(current)}"
            f"｜snapshot：{span}｜fetched_at：{_et_text(fetched_at)}"
            f"｜provider：{provider.get('provider', 'yfinance')}（{provider_ok}）"
            f"｜品質：{quality}｜日曆：{years}"
        )
        if provider_error:
            line += f"｜provider error：{provider_error}"
        if state == "UNKNOWN":
            line += f"｜日曆只到 {years}，未收錄此年份（最後已知資料，非即時）"
        elif state in ("CLOSED", "HOLIDAY"):
            line += "｜休市（最後已知資料，非即時）"
        elif state == "EARLY_CLOSE":
            line += "｜早收後（13:00 收市）"
        return line

    def _update_ui(self, data):
        if self._closed or not self.is_running:
            return
        self._last_payload = data

        # 刷新節奏由 session 決定（CLOSED/HOLIDAY/UNKNOWN 退避），不可寫死 60 秒。
        interval = 60
        session = data.get("session") or {}
        try:
            interval = int(session.get("refresh_interval_seconds") or 60)
        except (TypeError, ValueError):
            interval = 60
        self._refresh_interval_ms = max(1, interval) * 1000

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
                                        foreground="#888888")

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

        now_str = _et_text(self._clock())
        self.lbl_time.configure(
            text=f"最后更新: {now_str} (每 {self._refresh_interval_ms // 1000} 秒自动刷新)"
        )
        self.lbl_session.configure(text=self._session_line(data),
                                   foreground="#b71c1c" if (
                                       (data.get("provider") or {}).get("error")
                                   ) else "#555555")

        # 更新表格
        for item in self.tree.get_children():
            self.tree.delete(item)

        session_state = (data.get("session") or {}).get("session_state") or "UNKNOWN"
        for holding in data.get("holdings", []):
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

            def _price(value):
                return f"{value:.2f}" if value is not None else "--"

            def _pct(value):
                return f"{value:+.2f}%" if value is not None else "--"

            quote_time = holding.get("quote_time")
            quote_time_str = _et_text(quote_time)[11:19] + " ET" if quote_time else "--"
            age = holding.get("quote_age_seconds")
            age_str = f"{age}s" if age is not None else "--"
            status_str = holding.get("status") or quality

            self.tree.insert("", "end", values=(
                holding["ticker"], holding["name"], f"{holding['weight']:.2f}",
                holding.get("currency") or "--",
                _price(holding.get("regular_price")),
                _price(holding.get("post_price")),
                _pct(holding.get("local_change")),
                _pct(holding.get("fx_change")),
                _pct(holding.get("cny_change")),
                _pct(holding.get("nav_contribution")),
                quote_time_str, age_str, status_str,
            ), tags=(tag,))

    def close(self, *, timeout: float = 2.0):
        """停止刷新循環：取消定時器、等拉取線程退出，再銷毀窗口。"""
        if self._closed:
            return
        self._closed = True
        self.is_running = False

        for after_id in (self._poll_id, self._refresh_id):
            if after_id:
                try:
                    self.after_cancel(after_id)
                except Exception:
                    log.debug("取消定時器失敗: %s", after_id, exc_info=True)
        self._poll_id = self._refresh_id = None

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
                except Exception:
                    log.debug("盤後監控窗口關閉回調失敗", exc_info=True)

    def on_close(self):
        self.close()
