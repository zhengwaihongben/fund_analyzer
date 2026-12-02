# -*- coding: utf-8 -*-
"""「設定 DeepSeek API Key」對話框。

對話框只做三件事：顯示目前金鑰狀態、儲存／清除金鑰、用 ``list_models``
打一次連線測試。金鑰本身不會出現在訊息列、日誌或例外文字裡——例外訊息
會先經過 :func:`_scrub_secret` 把金鑰換成遮罩值。

這個模組由 :meth:`fa.gui.app.FundAnalyzerGUI.open_settings` 延遲載入，所以
模組層級的 ``fa.config.user_config`` / ``fa.data.deepseek`` import 不會拖慢
GUI 冷啟動。
"""
from __future__ import annotations

import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Iterable

from fa.config.user_config import (
    clear_api_key,
    get_api_key,
    legacy_key_hint,
    masked_key,
    resolve_api_key,
    set_api_key,
    source_label,
    validate_api_key,
)
from fa.data.deepseek import (
    DeepSeekAuthError,
    DeepSeekError,
    MissingApiKeyError,
    _reset_model_cache,
    list_models,
)
from fa.gui.theme import (
    BG_APP,
    FONT_BASE,
    FONT_MONO,
    PAD_CARD,
    PAD_SECTION,
    TEXT_HINT,
    TEXT_MUTED,
)
from fa.utils.logging_setup import get_logger

__all__ = ["SettingsDialog", "_format_test_error", "_format_test_result"]

log = get_logger(__name__)

# theme.py 目前只有中性色，沒有成功／錯誤／警告的語意色。先在這裡定義，
# 若之後別的畫面也要用，應該搬進 fa/gui/theme.py 共用。
COLOR_OK = "#1b7f3b"
COLOR_ERROR = "#b3261e"
COLOR_WARN = "#9a5b00"

DIALOG_WIDTH = 560
DIALOG_MIN_HEIGHT = 300
MSG_MAX_CHARS = 160
MODEL_LIST_LIMIT = 4
_SECRET_MIN_CHARS = 8


# ---------------------------------------------------------------- 純函式 -----

def _model_names(models: Iterable[Any] | None, limit: int = MODEL_LIST_LIMIT):
    """從 ``list_models`` 的回傳值取出模型名稱（容忍 dict 或純字串）。"""
    names: list[str] = []
    for item in models or ():
        if isinstance(item, dict):
            name = item.get("id") or item.get("name")
        else:
            name = item
        name = str(name).strip() if name else ""
        if name:
            names.append(name)
    return names[:limit], len(names) > limit


def _format_test_result(models: Iterable[Any] | None, seconds: float,
                        limit: int = MODEL_LIST_LIMIT) -> str:
    """把一次成功的連線測試格式化給訊息列用。

    >>> _format_test_result([{"id": "deepseek-flash"}], 0.42)
    '連線成功 · 0.42s · 可用模型：deepseek-flash'
    """
    names, truncated = _model_names(models, limit)
    elapsed = f"{max(0.0, float(seconds)):.2f}s"
    shown = ", ".join(names) if names else "（無）"
    if truncated:
        shown += "…"
    return f"連線成功 · {elapsed} · 可用模型：{shown}"


def _scrub_secret(text: str, key: str | None) -> str:
    """把文字裡的完整金鑰換成遮罩值；太短的字串不處理，避免誤傷。"""
    if not text or not key or len(key) < _SECRET_MIN_CHARS or key not in text:
        return text
    try:
        return text.replace(key, masked_key(key))
    except Exception:  # noqa: BLE001 - 遮罩失敗時寧可不顯示原文
        return "（訊息含敏感內容，已省略）"


def _format_test_error(exc: BaseException, key: str | None = None) -> str:
    """把測試連線的例外轉成一句使用者看得懂的話。"""
    if isinstance(exc, DeepSeekAuthError):
        return "金鑰無效或已被停用"
    if isinstance(exc, MissingApiKeyError):
        return "尚未設定金鑰"
    if isinstance(exc, DeepSeekError):
        detail = _scrub_secret(str(exc), key).strip()
        return f"連線失敗：{detail or exc.__class__.__name__}"
    # requests 的連線／逾時錯誤沒有共同基底類別，一律當網路問題。
    detail = _scrub_secret(str(exc), key).strip() or exc.__class__.__name__
    return f"連線失敗：{detail}"


def _call_list_models(key: str):
    """呼叫 ``list_models(api_key=...)``。

    若安裝到的 DeepSeek 客戶端還是舊版（只讀環境變數、沒有 ``api_key``
    參數），寧可講清楚也不要偷偷拿別的金鑰去測。
    """
    try:
        return list_models(api_key=key)
    except TypeError as exc:
        if "api_key" not in str(exc):
            raise
        raise DeepSeekError(
            "目前安裝的 DeepSeek 客戶端不支援指定金鑰，請更新程式。") from exc


def _clip(text: str, limit: int = MSG_MAX_CHARS) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------- 對話框 -----

class SettingsDialog(tk.Toplevel):
    """Modal 的 DeepSeek API Key 設定視窗。

    ``on_saved`` 只在「儲存」成功後呼叫；清除金鑰不呼叫，避免把清除誤報成
    「已更新」。
    """

    def __init__(self, parent: tk.Misc, on_saved: Callable[[], None] | None = None):
        super().__init__(parent)
        self._parent = parent
        self._on_saved = on_saved
        self._busy = False
        self._closed = False

        self.title("設定 DeepSeek API Key")
        self.resizable(False, False)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", self._on_escape)
        # 視窗第一次 map 時再搶一次 grab：Toplevel 剛建立時 Windows 常以
        # 「window not viewable」拒絕 grab_set。
        self.bind("<Map>", self._on_first_map, add="+")

        self.key_var = tk.StringVar(value="")
        self.show_var = tk.BooleanVar(value=False)
        self.masked_var = tk.StringVar(value="")
        self.source_var = tk.StringVar(value="")
        self.legacy_var = tk.StringVar(value="")
        self.message_var = tk.StringVar(value="")

        self._build()
        self._refresh_status()
        self._show_message("可先按「測試連線」確認金鑰可用，再按「儲存」。", "muted")
        self._place_over_parent()
        self._grab()

        self.key_entry.focus_set()

    # ---- layout ------------------------------------------------------
    def _build(self) -> None:
        outer = ttk.Frame(self, padding=PAD_CARD)
        outer.pack(fill="both", expand=True)

        # 標題列已經寫著「設定 DeepSeek API Key」，內文不再重複一次，
        # 直接從一句信任說明進到狀態區。
        ttk.Label(
            outer,
            text="金鑰只會存在本機的使用者設定檔，不會上傳到其他地方。",
            style="Hint.TLabel",
        ).pack(anchor="w", pady=(0, PAD_SECTION))

        # 1) 目前狀態
        status = ttk.LabelFrame(outer, text=" 目前狀態 ", style="Section.TLabelframe")
        status.pack(fill="x")

        row = ttk.Frame(status)
        row.pack(fill="x")
        ttk.Label(row, text="目前金鑰", style="Hint.TLabel").pack(side="left")
        ttk.Label(row, textvariable=self.masked_var,
                  font=(FONT_MONO, 10)).pack(side="left", padx=(8, 14))
        ttk.Label(row, textvariable=self.source_var,
                  style="Faint.TLabel").pack(side="left")

        # 舊 api_key.txt 提示：只有偵測到檔案時才 pack 出來。
        self.legacy_frame = ttk.Frame(status)
        self.legacy_label = ttk.Label(
            self.legacy_frame,
            text="偵測到舊的 api_key.txt（已停用），內容不會被讀取。"
                 "如需沿用，請把金鑰貼到下方欄位後儲存。",
            foreground=COLOR_WARN,
            wraplength=DIALOG_WIDTH - 2 * PAD_CARD - 2 * 12,
            justify="left",
        )
        self.legacy_label.pack(anchor="w")
        self.legacy_path = tk.Entry(
            self.legacy_frame,
            textvariable=self.legacy_var,
            state="readonly",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            readonlybackground=BG_APP,
            foreground=TEXT_HINT,
            font=(FONT_MONO, 8),
        )
        self.legacy_path.pack(fill="x", pady=(2, 0))

        # 2) 輸入列
        entry_box = ttk.LabelFrame(outer, text=" 設定金鑰 ",
                                   style="Section.TLabelframe")
        entry_box.pack(fill="x", pady=(PAD_SECTION, 0))

        entry_row = ttk.Frame(entry_box)
        entry_row.pack(fill="x")
        self.key_entry = ttk.Entry(entry_row, textvariable=self.key_var,
                                   show="*", width=44)
        self.key_entry.pack(side="left", fill="x", expand=True)
        self.show_check = ttk.Checkbutton(entry_row, text="顯示",
                                          variable=self.show_var,
                                          command=self._toggle_show)
        self.show_check.pack(side="left", padx=(8, 0))
        ttk.Label(entry_box, text="留白 = 不修改目前金鑰。",
                  style="Faint.TLabel").pack(anchor="w", pady=(6, 0))

        # 3) 按鈕列
        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(PAD_SECTION, 0))

        self.test_btn = ttk.Button(buttons, text="測試連線", command=self._on_test)
        self.test_btn.pack(side="left", padx=(0, 6))
        self.save_btn = ttk.Button(buttons, text="儲存", command=self._on_save)
        self.save_btn.pack(side="left", padx=(0, 6))
        self.clear_btn = ttk.Button(buttons, text="清除金鑰", command=self._on_clear)
        self.clear_btn.pack(side="left")
        self.close_btn = ttk.Button(buttons, text="關閉", command=self.close)
        self.close_btn.pack(side="right")

        # 4) 訊息列（單行，成功／失敗用顏色區分）
        self.message_label = ttk.Label(outer, textvariable=self.message_var,
                                       anchor="w", justify="left")
        self.message_label.pack(fill="x", pady=(PAD_SECTION - 2, 0))

    # ---- 狀態 --------------------------------------------------------
    def _refresh_status(self) -> None:
        """重新讀取金鑰狀態；測試與儲存後都會呼叫，方便外部重複觸發。"""
        try:
            key, source = resolve_api_key()
        except Exception as exc:  # noqa: BLE001 - 設定檔壞掉不該讓對話框開不起來
            log.warning("讀取 API Key 狀態失敗：%s", _scrub_secret(str(exc), None))
            self.masked_var.set("（讀取失敗）")
            self.source_var.set("無法讀取使用者設定")
            key, source = None, "none"
        else:
            self.masked_var.set(masked_key(key))
            self.source_var.set(f"來源：{source_label(source)}")

        try:
            hint = legacy_key_hint()
        except Exception:  # noqa: BLE001 - 舊檔偵測失敗不影響主要流程
            hint = None
        if hint:
            self.legacy_var.set(str(hint))
            if not self.legacy_frame.winfo_manager():
                self.legacy_frame.pack(fill="x", pady=(8, 0))
        else:
            self.legacy_var.set("")
            self.legacy_frame.pack_forget()
        return key, source

    def _show_message(self, text: str, kind: str = "info") -> None:
        colour = {
            "ok": COLOR_OK,
            "error": COLOR_ERROR,
            "busy": TEXT_MUTED,
        }.get(kind, TEXT_MUTED)
        self.message_var.set(_clip(text))
        try:
            self.message_label.configure(foreground=colour)
        except tk.TclError:
            pass

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for button in (self.test_btn, self.save_btn, self.clear_btn):
            button.configure(state=state)

    # ---- 動作 --------------------------------------------------------
    def _toggle_show(self) -> None:
        self.key_entry.configure(show="" if self.show_var.get() else "*")

    def _on_test(self) -> None:
        if self._busy:
            return
        raw = self.key_var.get().strip()
        key = raw or get_api_key()
        if not key:
            self._show_message("尚未設定金鑰", "error")
            return
        problem = validate_api_key(key)
        if problem:
            self._show_message(problem, "error")
            return

        self._set_busy(True)
        self._show_message("正在連線…", "busy")
        threading.Thread(target=self._test_worker, args=(key,),
                         name="deepseek-key-test", daemon=True).start()

    def _test_worker(self, key: str) -> None:
        """背景執行緒：只碰網路，不碰 Tk；結果交回主執行緒。"""
        started = time.perf_counter()
        try:
            models = _call_list_models(key)
        except Exception as exc:  # noqa: BLE001 - 任何失敗都要變成一句訊息
            self._post(self._finish_test, False, _format_test_error(exc, key))
            return
        elapsed = time.perf_counter() - started
        self._post(self._finish_test, True, _format_test_result(models, elapsed))

    def _post(self, callback: Callable[..., None], *args: Any) -> None:
        try:
            self.after(0, callback, *args)
        except (tk.TclError, RuntimeError):
            # 視窗在測試途中被關掉，沒有人要收結果了。
            pass

    def _finish_test(self, ok: bool, text: str) -> None:
        if self._closed or not self.winfo_exists():
            return
        self._set_busy(False)
        self._show_message(text, "ok" if ok else "error")

    def _on_save(self) -> None:
        if self._busy:
            return
        raw = self.key_var.get().strip()
        if not raw:
            self._show_message("請先貼上要儲存的金鑰；留白不會修改目前設定。", "error")
            return
        try:
            set_api_key(raw)
        except ValueError as exc:
            self._show_message(str(exc), "error")
            return
        except Exception as exc:  # noqa: BLE001 - I/O 失敗也要留在訊息列
            self._show_message(f"儲存失敗：{_scrub_secret(str(exc), raw)}", "error")
            return

        _reset_model_cache()
        self.key_var.set("")
        self.show_var.set(False)
        self.key_entry.configure(show="*")
        self._refresh_status()
        self._show_message(f"已儲存（來源：{source_label('config')}）", "ok")
        log.info("已儲存 DeepSeek API Key（來源：使用者設定檔）")
        self._notify_saved()

    def _on_clear(self) -> None:
        if self._busy:
            return
        if not messagebox.askyesno(
            "清除金鑰",
            "確定要清除已儲存的金鑰嗎？\n清除後會改用環境變數，或視為未設定。",
            parent=self,
        ):
            return
        try:
            clear_api_key()
        except Exception as exc:  # noqa: BLE001
            self._show_message(f"清除失敗：{_scrub_secret(str(exc), None)}", "error")
            return

        _reset_model_cache()
        self.key_var.set("")
        self._refresh_status()
        self._show_message("已清除，將改用環境變數或視為未設定", "ok")
        log.info("已清除 DeepSeek API Key")

    def _notify_saved(self) -> None:
        if self._on_saved is None:
            return
        try:
            self._on_saved()
        except Exception:  # noqa: BLE001 - 主視窗的 callback 不該弄壞對話框
            log.exception("API Key 儲存後的 callback 失敗")

    # ---- 視窗 --------------------------------------------------------
    def _place_over_parent(self) -> None:
        self.update_idletasks()
        width = DIALOG_WIDTH
        height = max(DIALOG_MIN_HEIGHT, self.winfo_reqheight())
        parent = self._parent
        x = y = None
        try:
            if parent is not None and parent.winfo_viewable():
                pw, ph = parent.winfo_width(), parent.winfo_height()
                px, py = parent.winfo_rootx(), parent.winfo_rooty()
                x = px + max(0, (pw - width) // 2)
                y = py + max(0, (ph - height) // 2)
        except tk.TclError:
            x = y = None
        if x is None or y is None:
            x = max(0, (self.winfo_screenwidth() - width) // 2)
            y = max(0, (self.winfo_screenheight() - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def _grab(self) -> None:
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _on_first_map(self, _event=None) -> None:
        self.unbind("<Map>")
        if self._closed:
            return
        self._grab()

    def _on_escape(self, _event=None) -> str:
        self.close()
        return "break"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
