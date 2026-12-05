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
"""趨勢標注入口：把分析的淨值交給 trends_recogniser 的標注器。

這裡只負責「啟動」與「回報」，不重寫編輯器：

1. 重新抓一次完整淨值（標注需要全量，不能被分析頁的起始日期截斷）；
2. 複製到 ``<workspace>/data/non_labelled/``；
3. 沒有候選檔時執行 ``scripts/make_candidates.py``；
4. 同步等待 ``tools/labeler.py``（使用者自己關閉標注器才繼續）；
5. 執行 ``scripts/validate_labels.py`` 驗證標注結果。

``<workspace>/data/labelled/`` 是人手標注的唯一真實來源，本模組只讀不寫，
也絕不刪除 ``data/.autosave`` 底下的草稿。

``trend_label_job`` 是模組層級函式、只吃純資料：WorkerBridge 會拒絕 bound
method 與捕獲 GUI 物件的 closure（``fa/gui/worker.py`` 的 T-9 契約）。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import messagebox, ttk

log = logging.getLogger(__name__)

__all__ = ["TrendLabelWindow", "summarize_validate", "trend_label_job"]

# labeler 需要 numpy/scipy/matplotlib；-X utf8 讓中文路徑與輸出不受 Windows
# 主控台編碼影響。
_UTF8_FLAGS = ("-X", "utf8")
_CANDIDATES_TIMEOUT_SECONDS = 300
_STDERR_TAIL_CHARS = 2000
_STDERR_TAIL_LINES = 20

_SEGMENT_RE = re.compile(r"(\d+)\s*段")
_ERROR_RE = re.compile(r"(\d+)\s*error", re.IGNORECASE)
_WARN_RE = re.compile(r"(\d+)\s*warn", re.IGNORECASE)
_TOTAL_RE = re.compile(
    r"合計[^\n]*?(\d+)\s*error[^\n]*?(\d+)\s*warn", re.IGNORECASE)


def _tail_chars(text: str | None, limit: int = _STDERR_TAIL_CHARS) -> str:
    """Last ``limit`` characters of a child process' stderr."""
    return (text or "").strip()[-limit:]


def _tail_lines(text: str | None, limit: int = _STDERR_TAIL_LINES) -> str:
    """Last ``limit`` lines of a child process' stderr."""
    lines = (text or "").strip().splitlines()
    return "\n".join(lines[-limit:])


def _run(argv: list[str], workspace: Path, *, timeout: float | None = None):
    """Run one child process inside the labeler workspace (UTF-8 text mode)."""
    return subprocess.run(
        argv,
        cwd=str(workspace),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def summarize_validate(stdout: str) -> dict[str, Any]:
    """Parse ``validate_labels.py`` output into a small summary.

    The script prints lines such as
    ``OK  data/labelled/000001.csv [000001]: 12 段, 0 error, 2 warn`` and a
    final ``合計 1 檔：0 error, 2 warn`` (validate_labels.py:111-119).  The
    regexes are deliberately loose: anything unrecognised becomes 0 and the
    raw text stays available for the GUI to show.
    """
    text = stdout or ""
    total = _TOTAL_RE.search(text)
    if total is not None:
        errors = int(total.group(1))
        warnings = int(total.group(2))
    else:
        errors = sum(int(m.group(1)) for m in _ERROR_RE.finditer(text))
        warnings = sum(int(m.group(1)) for m in _WARN_RE.finditer(text))

    segments = sum(int(m.group(1)) for m in _SEGMENT_RE.finditer(text))
    ok = None
    if text.strip():
        ok = re.search(r"\bFAIL\b", text) is None

    return {
        "segments": segments,
        "errors": errors,
        "warnings": warnings,
        "ok": ok,
        "raw": text,
    }


def trend_label_job(reporter, fund_code: str, out_dir, db_path,
                    settings: dict, skip_candidates: bool = False) -> dict:
    """Worker-side trend labelling: plain data in, plain dict out.

    ``out_dir`` is the analysis output root (``out_dir/<fund_code>/`` holds the
    NAV CSV).  ``settings`` carries ``trend_label_workspace`` and
    ``trend_label_python`` from :func:`fa.config.merge_config`.  ``db_path`` is
    accepted for symmetry with the other GUI jobs; labelling never reads the
    database.
    """
    started = time.monotonic()
    del db_path  # 標注流程不讀資料庫；保留參數讓呼叫端維持同一種形狀

    try:
        workspace_raw = str(settings.get("trend_label_workspace") or "").strip()
        python_raw = str(settings.get("trend_label_python") or "").strip()
        workspace = Path(workspace_raw).expanduser() if workspace_raw else Path("")
        python = Path(python_raw).expanduser() if python_raw else Path("")

        reporter.report("檢查趨勢標注環境…")
        if not workspace_raw or not workspace.is_dir():
            message = (f"找不到趨勢標注專案：{workspace_raw or '（未設定）'}；"
                       f"請在設定裡修改 trend_label_workspace。")
            log.warning("[%s] %s", fund_code, message)
            return {"ok": False, "stage": "workspace_missing", "message": message}

        if not python_raw or not python.is_file():
            message = (f"找不到趨勢標注用的 Python：{python_raw or '（未設定）'}；"
                       f"請在設定裡修改 trend_label_python。")
            log.warning("[%s] %s", fund_code, message)
            return {"ok": False, "stage": "python_missing", "message": message}

        reporter.report("重新抓取完整淨值歷史（標注需要全量資料）…")
        from fa.data.nav import fetch_nav  # 延遲 import：GUI 冷啟動不載入 pandas

        save_dir = Path(out_dir) / fund_code
        save_dir.mkdir(parents=True, exist_ok=True)
        nav = fetch_nav(fund_code, save_dir)
        if nav is None or getattr(nav, "empty", True):
            return {"ok": False, "stage": "no_nav",
                    "message": "查無淨值，請先在分析頁抓取。"}

        reporter.report("把淨值複製到標注專案…")
        source_csv = save_dir / f"{fund_code}_daily_nav.csv"
        if not source_csv.is_file():
            return {"ok": False, "stage": "no_nav",
                    "message": f"找不到淨值檔：{source_csv}；請先在分析頁抓取。"}
        nav_dir = workspace / "data" / "non_labelled"
        nav_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_csv, nav_dir / source_csv.name)

        candidate_csv = workspace / "data" / "candidates" / f"{fund_code}.csv"
        if skip_candidates:
            reporter.report("跳過候選產生，直接開啟標注器…")
        elif candidate_csv.is_file():
            reporter.report("已有候選檔，跳過候選產生…")
        else:
            reporter.report("產生趨勢候選（可能需要幾分鐘）…")
            try:
                proc = _run(
                    [str(python), *_UTF8_FLAGS, "scripts/make_candidates.py",
                     "--funds", fund_code],
                    workspace,
                    timeout=_CANDIDATES_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired:
                message = f"候選產生逾時（{_CANDIDATES_TIMEOUT_SECONDS} 秒）。"
                log.warning("[%s] %s", fund_code, message)
                return {"ok": False, "stage": "candidates_failed",
                        "can_open": True, "returncode": None,
                        "stderr_tail": "", "message": message}
            if proc.returncode != 0:
                tail = _tail_chars(proc.stderr)
                log.warning("[%s] make_candidates 失敗（exit %s）：%s",
                            fund_code, proc.returncode, tail)
                return {"ok": False, "stage": "candidates_failed",
                        "can_open": True, "returncode": int(proc.returncode),
                        "stderr_tail": tail,
                        "message": f"候選產生失敗（exit {proc.returncode}）。"}

        reporter.report("已開啟標注器；完成標注並關閉標注器後會自動驗證…")
        # 同步等待：使用者在標注器裡工作多久就等多久，不設 timeout。
        proc = _run(
            [str(python), *_UTF8_FLAGS, "tools/labeler.py", "--fund", fund_code],
            workspace,
        )
        if proc.returncode != 0:
            tail = _tail_lines(proc.stderr)
            log.warning("[%s] labeler 失敗（exit %s）：%s",
                        fund_code, proc.returncode, tail)
            return {"ok": False, "stage": "labeler_failed", "can_open": False,
                    "returncode": int(proc.returncode), "stderr_tail": tail,
                    "message": f"標注器異常結束（exit {proc.returncode}）。"}

        reporter.report("驗證標注結果…")
        label_csv = workspace / "data" / "labelled" / f"{fund_code}.csv"
        proc = _run(
            [str(python), *_UTF8_FLAGS, "scripts/validate_labels.py",
             str(label_csv)],
            workspace,
        )
        return {
            "ok": True,
            "stage": "done",
            "validate_stdout": proc.stdout or "",
            "validate_stderr": proc.stderr or "",
            "validate_rc": int(proc.returncode),
            "label_csv": str(label_csv),
            "expanded_dir": str(workspace / "data" / "labelled"),
            "elapsed": round(time.monotonic() - started, 2),
        }
    except Exception as exc:  # noqa: BLE001 - 背景任務必須回傳乾淨的錯誤字串
        log.exception("[%s] 趨勢標注背景任務失敗", fund_code)
        return {"ok": False, "stage": "error", "message": str(exc)}


class TrendLabelWindow(tk.Toplevel):
    """Small progress window for one trend-label run.

    All Tk access happens on the main thread: the WorkerBridge delivers
    progress through ``after()`` polling, so :meth:`set_step` is only ever
    called from the event loop — never from the worker thread.
    """

    def __init__(self, master, fund_code: str, *, on_close=None):
        super().__init__(master)
        self.fund_code = fund_code
        self._on_close = on_close
        self._expanded_dir: str | None = None
        self._running = False
        self._closed = False

        self.title(self._window_title())
        self.geometry("480x230")
        self.minsize(420, 210)
        self.resizable(False, False)
        try:
            self.transient(master.winfo_toplevel())
        except Exception:  # noqa: BLE001 - transient is cosmetic
            log.debug("設定趨勢標注視窗的 transient 失敗", exc_info=True)

        body = ttk.Frame(self, padding=(16, 14))
        body.pack(fill="both", expand=True)

        ttk.Label(body, text="狀態", style="Faint.TLabel").pack(anchor="w")
        self._step_var = tk.StringVar(value="準備中…")
        ttk.Label(body, textvariable=self._step_var, wraplength=440,
                  justify="left").pack(anchor="w", pady=(2, 8))

        self._bar = ttk.Progressbar(body, mode="indeterminate")
        self._bar.pack(fill="x", pady=(0, 10))

        ttk.Label(
            body,
            text="標注器會另開視窗；完成標注並關閉它之後，這裡會自動驗證結果。",
            style="Faint.TLabel", wraplength=440, justify="left",
        ).pack(anchor="w", pady=(0, 10))

        actions = ttk.Frame(body)
        actions.pack(fill="x", side="bottom")
        self._open_btn = ttk.Button(actions, text="開啟已標注資料夾",
                                    command=self._open_expanded, state="disabled")
        self._open_btn.pack(side="left")
        ttk.Button(actions, text="關閉", command=self.close).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.focus_set()
        except tk.TclError:
            pass

    # -- state -----------------------------------------------------------
    def _window_title(self) -> str:
        return f"趨勢標注 — {self.fund_code}"

    def alive(self) -> bool:
        """True while the Toplevel still exists (main thread only)."""
        if self._closed:
            return False
        try:
            return bool(self.winfo_exists())
        except tk.TclError:
            return False

    @property
    def running(self) -> bool:
        return self._running

    def set_fund_code(self, fund_code: str) -> None:
        self.fund_code = fund_code
        if not self.alive():
            return
        try:
            self.title(self._window_title())
        except tk.TclError:
            pass

    def begin(self, message: str = "準備中…") -> None:
        """Mark the window busy and start the indeterminate bar."""
        self._running = True
        self._expanded_dir = None
        if not self.alive():
            return
        try:
            self._open_btn.configure(state="disabled")
            self.set_step(message)
            self._bar.start(12)
        except tk.TclError:
            pass

    def set_step(self, message: Any) -> None:
        """Update the step line (called from the Tk main thread only)."""
        if not self.alive():
            return
        try:
            self._step_var.set(str(message))
        except tk.TclError:
            pass

    def _stop_bar(self) -> None:
        try:
            self._bar.stop()
        except tk.TclError:
            pass

    def show_result(self, payload: dict) -> None:
        """Show the terminal success message and enable the folder button."""
        self._running = False
        self._stop_bar()
        if not self.alive():
            return
        summary = summarize_validate(str(payload.get("validate_stdout") or ""))
        rc = payload.get("validate_rc")
        text = (f"完成：{summary['segments']} 段、"
                f"{summary['errors']} 個 error、{summary['warnings']} 個 warning")
        if rc not in (0, None):
            text += f"（驗證結束代碼 {rc}）"
        self.set_step(text)
        self._expanded_dir = payload.get("expanded_dir")
        if self._expanded_dir and os.path.isdir(self._expanded_dir):
            try:
                self._open_btn.configure(state="normal")
            except tk.TclError:
                pass

    def show_failure(self, message: str) -> None:
        self._running = False
        self._stop_bar()
        self.set_step(message or "標注流程未完成。")

    # -- actions ---------------------------------------------------------
    def _open_expanded(self) -> None:
        path = self._expanded_dir
        if not path:
            return
        try:
            os.startfile(path)  # noqa: S606 - Windows shell open of a fixed dir
        except Exception as exc:  # noqa: BLE001 - opening a folder must not crash
            log.warning("開啟標注資料夾失敗：%s", exc)
            messagebox.showerror("錯誤", f"無法開啟資料夾：\n{path}\n\n{exc}",
                                 parent=self)

    def close(self, timeout=None) -> None:
        # WindowRegistry.close_all() 會帶 timeout 呼叫；那種情況是程式關閉，
        # 不該再彈確認框卡住收尾。
        if self._running and timeout is None:
            still = messagebox.askyesno(
                "關閉趨勢標注",
                "標注流程仍在執行，關閉這個視窗不會停止標注器。\n仍要關閉嗎？",
                parent=self,
            )
            if not still:
                return
        self._running = False
        self._closed = True
        self._stop_bar()
        try:
            self.destroy()
        except tk.TclError:
            pass
        if callable(self._on_close):
            self._on_close()
