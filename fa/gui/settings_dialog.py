# -*- coding: utf-8 -*-
"""「設定」對話框：AI 模型供應商、Alpaca 憑證與趨勢標注路徑。

AI 模型區可切換 DeepSeek／智譜 GLM／Kimi／Qwen／OpenAI／Gemini，填該家的
API Key、模型與 Base URL，並可打一次 ``list_models`` 測連線。切換供應商
只把未存的輸入暫存在記憶體，按「儲存」才寫檔。若這台安裝還沒有多供應商
設定 API（``fa.config.user_config`` 的 ``*_llm_*`` 系列與
``fa.llm.registry``），整個區塊退回原本的 DeepSeek 單一金鑰介面，行為與
舊版一致。

金鑰本身不會出現在訊息列、日誌或例外文字裡——例外訊息會先經過
:func:`_scrub_secret` 把金鑰換成遮罩值。

Alpaca 區塊（隔夜報價，選填）管理 ``fa.data.alpaca_provider`` 需要的 APCA
Key ID 與 Secret：憑證只寫進使用者設定檔，provider 端本來就是「有憑證才
登記」，所以這裡完全不需要碰 provider 邏輯。Secret 只以固定遮罩顯示；
「測試連線」在背景執行緒打一次最小的 BOATS bars 請求，結果用 ``after()``
回主執行緒，例外不會冒到 Tk callback（也就不會產生 crash.log）。

趨勢標注區讓使用者指定 trends_recogniser 專案目錄與標注器用的
``python.exe``，寫進使用者設定檔；實際解析與寫入交給
``fa.config.user_config`` 的 ``*_trend_label_paths`` 系列函式。若那個模組
還沒有這組 API（舊安裝或另一支分支尚未合併），整段會隱藏，對話框照常
可用。

這個模組由 :meth:`fa.gui.app.FundAnalyzerGUI.open_settings` 延遲載入，所以
模組層級的 ``fa.config.user_config`` / ``fa.data.deepseek`` import 不會拖慢
GUI 冷啟動。
"""
from __future__ import annotations

import threading
import time
import tkinter as tk
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable, Iterable

from fa.config.user_config import (
    clear_alpaca_credentials,
    clear_api_key,
    get_alpaca_credentials,
    get_api_key,
    legacy_key_hint,
    masked_key,
    normalise_api_key,
    resolve_alpaca_credentials,
    resolve_api_key,
    set_alpaca_credentials,
    set_api_key,
    source_label,
    validate_alpaca_value,
    validate_api_key,
)
from fa.data.alpaca_provider import (
    UNAVAILABLE_AUTH_FAILED,
    UNAVAILABLE_NO_BARS,
    UNAVAILABLE_NOT_CONFIGURED,
    UNAVAILABLE_NOT_SUBSCRIBED,
    UNAVAILABLE_RATE_LIMITED,
    UNAVAILABLE_TRANSPORT,
    AlpacaCredentials,
    fetch_bars,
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
    PAD_COMPACT,
    PAD_SECTION,
    TEXT_HINT,
    TEXT_MUTED,
)
from fa.utils.logging_setup import get_logger

__all__ = [
    "SettingsDialog",
    "_ai_status_text",
    "_alpaca_detail_text",
    "_alpaca_env_warning",
    "_alpaca_inputs",
    "_alpaca_probe_message",
    "_alpaca_status_text",
    "_alpaca_test_pair",
    "_clean_path_inputs",
    "_format_models_message",
    "_format_test_error",
    "_format_test_result",
    "_is_dir",
    "_is_file",
    "_list_provider_models",
    "_load_llm_api",
    "_masked_secret",
    "_model_choices",
    "_paths_status_text",
    "_pid_from_choice",
    "_probe_alpaca",
    "_provider_catalog",
    "_provider_choice",
    "_scrub_alpaca",
    "_transport_hint",
]

log = get_logger(__name__)

# theme.py 目前只有中性色，沒有成功／錯誤／警告的語意色。先在這裡定義，
# 若之後別的畫面也要用，應該搬進 fa/gui/theme.py 共用。
COLOR_OK = "#1b7f3b"
COLOR_ERROR = "#b3261e"
COLOR_WARN = "#9a5b00"

DIALOG_WIDTH = 640
DIALOG_MIN_HEIGHT = 300
SCREEN_MARGIN = 24
MSG_MAX_CHARS = 160
MODEL_LIST_LIMIT = 4
PATH_ENTRY_WIDTH = 52
_SECRET_MIN_CHARS = 8

# 趨勢標注路徑 API 的快取：None = 還沒問過，False = 問過但不存在。
_PATHS_API = None


def _usable_screen_height() -> int:
    """可用畫面高度（Windows 扣掉工作列）；問不到就退回螢幕高度。"""
    try:
        import ctypes

        class _Rect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        rect = _Rect()
        # SPI_GETWORKAREA = 0x0030
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0,
                                                      ctypes.byref(rect), 0):
            height = int(rect.bottom - rect.top)
            if height > 200:
                return height
    except Exception:
        pass
    return 0

_SOURCE_LABELS = {
    "config": "使用者設定",
    "default": "預設值",
    "env": "環境變數",
}


def _load_paths_api():
    """取得趨勢標注路徑 API：``(get, resolve, set)``；沒有就回 ``None``。

    ``fa.config.user_config`` 的這組函式由另一個分支提供，舊安裝會 import
    不到。這裡逐次嘗試並快取結果（成功與失敗都記住），呼叫端只要判斷
    ``is None`` 就能整段隱藏，不必讓整個對話框跟著壞掉。
    """
    global _PATHS_API
    if _PATHS_API is not None:
        return _PATHS_API or None
    try:
        from fa.config.user_config import (
            get_trend_label_paths,
            resolve_trend_label_paths,
            set_trend_label_paths,
        )
    except ImportError:
        _PATHS_API = False
        return None
    _PATHS_API = (get_trend_label_paths, resolve_trend_label_paths,
                  set_trend_label_paths)
    return _PATHS_API


# ------------------------------------------------------------ AI 模型 -----
# 多供應商設定 API（``fa.config.user_config`` 的 ``*_llm_*`` 系列）與
# ``fa.llm.registry`` 由另一支分支提供，這裡同樣延遲載入並快取。兩者都
# 沒有時，:meth:`SettingsDialog._build` 會退回原本的 DeepSeek 單一金鑰
# 區塊——舊安裝不必跟著改。

_LLM_API_NAMES = (
    "get_llm_settings",
    "set_llm_provider",
    "get_llm_provider_settings",
    "set_llm_api_key",
    "clear_llm_api_key",
    "set_llm_model",
    "set_llm_base_url",
    "resolve_llm_api_key",
    "validate_llm_api_key",
    "masked_llm_key",
)

#: 有的版本把「目前生效的供應商」放在 ``fa.llm.active_provider()``，有的放在
#: ``user_config.active_llm_provider()``；兩邊都認，缺一個不算沒 API。
_LLM_ACTIVE_NAMES = ("active_llm_provider",)

_LLM_API = None
_LLM_REGISTRY = None
_GET_CLIENT = None

#: registry 還沒合併時的墊檔：六家供應商的名字、預設端點與預設模型。
#: 只影響下拉選單先顯示什麼；真正呼叫 API 一律走 registry 的 preset。
_AI_FALLBACK_PRESETS = (
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("glm", "智譜 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4.5"),
    ("kimi", "Kimi", "https://api.moonshot.cn/v1", "kimi-k2-0711-preview"),
    ("qwen", "Qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "qwen-plus"),
    ("openai", "OpenAI", "https://api.openai.com/v1", "gpt-4o-mini"),
    ("gemini", "Gemini",
     "https://generativelanguage.googleapis.com/v1beta/openai",
     "gemini-2.0-flash"),
)
_FALLBACK_BY_ID = {row[0]: row for row in _AI_FALLBACK_PRESETS}
LLM_MODEL_LIMIT = 60
AI_HINT_TEXT = ("金鑰只存在本機使用者設定檔。API Key 留白 = 不修改已儲存的"
                "金鑰；Base URL 留白 = 使用該供應商預設。")


def _load_llm_api():
    """取得多供應商設定 API（dict：函式名 → 函式）；沒有就回 ``None``。"""
    global _LLM_API
    if _LLM_API is not None:
        return _LLM_API or None
    try:
        from fa.config import user_config as uc
    except ImportError:
        _LLM_API = False
        return None
    api = {}
    for name in _LLM_API_NAMES:
        func = getattr(uc, name, None)
        if func is None:
            _LLM_API = False
            return None
        api[name] = func
    for name in _LLM_ACTIVE_NAMES:
        func = getattr(uc, name, None)
        if func is not None:
            api[name] = func
    _LLM_API = api
    return api


def _load_registry():
    """取得 ``(available_providers, get_preset)``；沒有就回 ``None``。"""
    global _LLM_REGISTRY
    if _LLM_REGISTRY is not None:
        return _LLM_REGISTRY or None
    try:
        from fa.llm.registry import available_providers, get_preset
    except ImportError:
        _LLM_REGISTRY = False
        return None
    _LLM_REGISTRY = (available_providers, get_preset)
    return _LLM_REGISTRY


def _load_get_client():
    """取得 ``fa.llm.get_client``；沒有就回 ``None``（退回 DeepSeek 舊路徑）。"""
    global _GET_CLIENT
    if _GET_CLIENT is not None:
        return _GET_CLIENT or None
    try:
        from fa.llm import get_client
    except ImportError:
        _GET_CLIENT = False
        return None
    _GET_CLIENT = get_client
    return get_client


def _provider_catalog():
    """回 ``[(pid, label, base_url, default_model), …]``。

    registry 在就用它的 preset；任何一段失敗都退回 :data:`_AI_FALLBACK_PRESETS`，
    寧可顯示墊檔值也不要讓設定視窗開不起來。
    """
    registry = _load_registry()
    if registry is None:
        return list(_AI_FALLBACK_PRESETS)
    available, get_preset = registry
    try:
        ids = [str(pid).strip() for pid in (available() or ())]
    except Exception:  # noqa: BLE001 - registry 壞掉時退回墊檔
        log.warning("讀取 LLM 供應商清單失敗", exc_info=True)
        return list(_AI_FALLBACK_PRESETS)

    catalog = []
    for pid in ids:
        if not pid:
            continue
        fallback = _FALLBACK_BY_ID.get(pid, (pid, pid, "", ""))
        label, base_url, model = fallback[1], fallback[2], fallback[3]
        try:
            preset = get_preset(pid)
        except Exception:  # noqa: BLE001 - 單一 preset 壞掉不影響其他家
            log.warning("讀取 LLM preset 失敗：%s", pid, exc_info=True)
        else:
            label = str(getattr(preset, "label", "") or label)
            base_url = str(getattr(preset, "base_url", "") or base_url)
            model = str(getattr(preset, "default_model", "") or model)
        catalog.append((pid, label, base_url, model))
    return catalog or list(_AI_FALLBACK_PRESETS)


def _preset_row(pid: str | None) -> tuple[str, str, str, str]:
    """單一供應商的 ``(pid, label, base_url, default_model)``。

    ``pid`` 不在清單裡（設定檔留了舊值）時退回墊檔的第一筆，避免 UI 空掉。
    """
    wanted = str(pid or "").strip()
    catalog = _provider_catalog()
    for row in catalog:
        if row[0] == wanted:
            return row
    return catalog[0]


def _provider_choice(row: tuple[str, str, str, str]) -> str:
    """下拉選單的顯示字串：中文名 + id。

    >>> _provider_choice(("glm", "智譜 GLM", "", ""))
    '智譜 GLM（glm）'
    """
    return f"{row[1]}（{row[0]}）"


def _pid_from_choice(choice: str | None) -> str | None:
    """把下拉選單的字串換回供應商 id；認不出來回 ``None``。"""
    text = str(choice or "").strip()
    if not text:
        return None
    for row in _provider_catalog():
        if text == _provider_choice(row):
            return row[0]
    # 也接受使用者直接打 id（可編輯的情況）或中文名。
    lowered = text.lower()
    for row in _provider_catalog():
        if lowered == row[0].lower() or text == row[1]:
            return row[0]
    return None


def _model_choices(models: Iterable[Any] | None,
                   limit: int = LLM_MODEL_LIMIT) -> list[str]:
    """把 ``list_models`` 的回傳值整理成下拉選項（去重、保序）。"""
    names: list[str] = []
    for item in models or ():
        if isinstance(item, dict):
            name = item.get("id") or item.get("name")
        else:
            name = item
        name = str(name).strip() if name else ""
        if name and name not in names:
            names.append(name)
        if len(names) >= limit:
            break
    return names


def _format_models_message(models: Iterable[Any] | None, seconds: float) -> str:
    """一次成功的模型清單查詢，寫成一句話。

    >>> _format_models_message([{"id": "a"}, {"id": "b"}], 0.5)
    '連線成功 · 0.50s · 2 個模型'
    """
    names = _model_choices(models)
    elapsed = f"{max(0.0, float(seconds)):.2f}s"
    return f"連線成功 · {elapsed} · {len(names)} 個模型"


def _ai_status_text(label: str, masked: str, source: str,
                    active_label: str = "") -> str:
    """AI 區塊的狀態列：「目前使用」＋這一頁的供應商與遮罩金鑰。

    正在看的供應商就是實際生效的那家時只講一次，避免同一句話出現兩遍。
    """
    origin = _SOURCE_LABELS.get(str(source or ""), "預設值")
    key = str(masked or "").strip() or "（未設定）"
    if not active_label or active_label == label:
        return f"目前使用：{label}（{origin}） · 金鑰：{key}"
    return f"目前使用：{active_label} · 本頁：{label}（{origin}） · 金鑰：{key}"


def _list_provider_models(provider_id: str, key: str) -> Iterable[Any] | None:
    """用指定金鑰列出某家供應商的模型。

    ``fa.llm.get_client`` 在就用它；還沒合併時，DeepSeek 走既有的
    :func:`_call_list_models`，其他家則講清楚「這個版本還不支援」，而不是
    假裝連線失敗。
    """
    factory = _load_get_client()
    if factory is not None:
        return factory(provider_id).list_models(api_key=key)
    if provider_id == "deepseek":
        return _call_list_models(key)
    raise DeepSeekError(
        f"目前的版本還不支援 {_preset_row(provider_id)[1]} 的連線測試，請更新程式。")


# ---------------------------------------------------------------- 純函式 -----

def _is_dir(path: str | None) -> bool:
    """路徑是不是既有的目錄；空字串、非法字元一律回 False。"""
    text = str(path or "").strip()
    if not text:
        return False
    try:
        return Path(text).is_dir()
    except (OSError, ValueError):
        return False


def _is_file(path: str | None) -> bool:
    """路徑是不是既有的檔案；空字串、非法字元一律回 False。"""
    text = str(path or "").strip()
    if not text:
        return False
    try:
        return Path(text).is_file()
    except (OSError, ValueError):
        return False


def _clean_path_inputs(workspace_raw: str,
                       python_raw: str) -> tuple[str, str, str | None]:
    """整理兩個輸入框並驗證；回 ``(workspace, python, error)``。

    空字串一律允許（代表「回復預設值」），非空時必須真的存在。錯誤訊息
    會把路徑原文寫進去，方便使用者對照自己剛剛貼上的內容。
    """
    workspace = str(workspace_raw or "").strip()
    python = str(python_raw or "").strip()
    if workspace and not _is_dir(workspace):
        return workspace, python, f"趨勢標注專案目錄不存在：{workspace}"
    if python and not _is_file(python):
        return workspace, python, f"標注器 Python 不存在：{python}"
    return workspace, python, None


def _paths_status_text(paths: dict | None) -> str:
    """把 ``resolve_trend_label_paths()`` 的結果寫成一句話。"""
    paths = paths or {}
    workspace = str(paths.get("workspace") or "").strip()
    sources = paths.get("source") or {}
    source = str(sources.get("workspace") or "default") if isinstance(sources, dict) else "default"
    label = _SOURCE_LABELS.get(source, "預設值")
    shown = workspace or "（未設定）"
    return f"目前生效：{shown}（來源：{label}）"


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
    # fa.llm 的例外刻意不在模組層 import（舊安裝沒有這個套件），用名字判斷
    # 就足以把最常見的兩種講清楚。
    name = exc.__class__.__name__
    if name == "AuthError":
        return "金鑰無效或已被停用"
    if name == "MissingApiKeyError":
        return "尚未設定金鑰"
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


# ---------------------------------------------------------------- Alpaca -----
# 這一區只做「輸入／保存／測試」，provider 端（fa/data/alpaca_provider.py）
# 本來就是「有憑證才登記」，所以不必也不該在這裡改任何行情邏輯。
#
# Secret 的規則：只以固定遮罩 ``_ALPACA_SECRET_STORED`` 出現，任何要顯示的
# 文字都先過 :func:`_scrub_alpaca`，寧可少講也不把原文寫進畫面或日誌。

ALPACA_PROBE_TIMEOUT = 10.0
#: 連線測試只看最近半小時：範圍夠小（不會翻幾十頁），又足以判斷「認證通不通」。
#: 這個窗口沒有 bar（週末、休市）算成功，因為那只代表沒有成交，不是憑證有問題。
ALPACA_PROBE_WINDOW = timedelta(minutes=30)
ALPACA_PROBE_TICKER = "AAPL"
ALPACA_PROBE_LIMIT = 10
ALPACA_DISABLED_TEXT = "未啟用：隔夜時段將顯示「來源不提供隔夜資料」"
ALPACA_HINT_TEXT = ("只在兩欄都有值時啟用；留白 = 不改動目前已儲存的憑證。"
                    "環境變數（FA_ALPACA_KEY_ID / FA_ALPACA_SECRET）優先於這裡的設定。")
_ALPACA_SCRUBBED = "••••••"
_ALPACA_SECRET_STORED = "••••••（已儲存）"
_ALPACA_UNSET = "（未設定）"
_ALPACA_SOURCE_LABELS = {
    "config": "使用者設定檔",
    "env": "環境變數",
}


def _masked_secret(secret: str) -> str:
    """Secret 的顯示值：固定遮罩，**不**露出前後字元。

    DeepSeek 的 :func:`masked_key` 會留前三後四；Secret 比 key 敏感，這裡只
    回一個固定字串，連長度都不透露。
    """
    return _ALPACA_SECRET_STORED if normalise_api_key(secret) else _ALPACA_UNSET


def _alpaca_status_text(key_id: str, secret: str, source: str) -> str:
    """一句話說明 Alpaca 憑證現在有沒有生效。

    >>> _alpaca_status_text("PKABCDEFGHIJ", "x" * 20, "config")
    '已啟用（來源：使用者設定檔）'
    """
    if key_id and secret:
        label = _ALPACA_SOURCE_LABELS.get(source, "未知來源")
        return f"已啟用（來源：{label}）"
    return ALPACA_DISABLED_TEXT


def _alpaca_detail_text(key_id: str, secret: str, source: str) -> str:
    """第二行細節：Key ID 遮罩 + Secret 遮罩；沒有憑證時給下一步提示。

    Secret 永遠不會以原文或「前後字元」的形式出現在這裡。
    """
    if key_id and secret:
        return f"Key ID：{masked_key(key_id)} · Secret：{_masked_secret(secret)}"
    del source  # 只有「有沒有憑證」會影響這一行
    return "填好 Key ID 與 Secret 後按「儲存」即會啟用 Alpaca 隔夜行情。"


def _alpaca_env_warning(source: str) -> str:
    """來源是環境變數時的提醒：設定檔存了也不會生效（環境變數優先）。

    回空字串代表不需要顯示這一行。
    """
    if source == "env":
        return ("環境變數優先：這裡儲存的值不會生效，"
                "除非先移除 FA_ALPACA_KEY_ID / FA_ALPACA_SECRET。")
    return ""


def _alpaca_inputs(key_id_raw: str, secret_raw: str,
                   current: tuple[str, str] | None) -> tuple[str, str, str | None]:
    """把兩個輸入框整理成要寫入的 ``(key_id, secret)``，回 ``(key_id, secret, error)``。

    規則：空白欄位沿用 ``current``（設定檔裡已存的值），所以只想換 Secret 時
    不必重打 Key ID；兩欄都空、而且沒有可沿用的值才算錯。驗證交給
    :func:`fa.config.user_config.validate_alpaca_value`，錯誤訊息原樣回傳。
    """
    stored_key, stored_secret = (current or ("", ""))[:2]
    key_id = normalise_api_key(key_id_raw) or normalise_api_key(stored_key)
    secret = normalise_api_key(secret_raw) or normalise_api_key(stored_secret)
    if not key_id and not secret:
        return key_id, secret, "請輸入 Alpaca Key ID 與 Secret（留白不會修改已儲存的憑證）。"
    for value, label in ((key_id, "Alpaca Key ID"), (secret, "Alpaca Secret")):
        problem = validate_alpaca_value(value, label=label)
        if problem:
            return key_id, secret, problem
    return key_id, secret, None


def _alpaca_test_pair(key_id_raw: str, secret_raw: str,
                      resolved: tuple[str, str, str] | None) -> tuple[str, str]:
    """測試連線要用的 ``(key_id, secret)``。

    輸入框有值就用輸入框（測「還沒儲存的值」），空的那一欄退回目前生效的
    憑證（含環境變數），這樣只換 Secret 時也能直接測。
    """
    resolved_key, resolved_secret = (resolved or ("", "", "none"))[:2]
    key_id = normalise_api_key(key_id_raw) or normalise_api_key(resolved_key)
    secret = normalise_api_key(secret_raw) or normalise_api_key(resolved_secret)
    return key_id, secret


def _scrub_alpaca(text: str, key_id: str = "", secret: str = "") -> str:
    """把文字裡的 Key ID / Secret 換成遮罩；Secret 只換成固定遮罩。

    比 :func:`_scrub_secret` 更嚴格：不保留 Secret 的前三後四，避免例外訊息
    或供應商回應把片段帶到畫面、日誌上。
    """
    cleaned = str(text or "")
    if key_id and len(key_id) >= _SECRET_MIN_CHARS and key_id in cleaned:
        cleaned = cleaned.replace(key_id, masked_key(key_id))
    if secret and len(secret) >= _SECRET_MIN_CHARS and secret in cleaned:
        cleaned = cleaned.replace(secret, _ALPACA_SCRUBBED)
    return cleaned


def _transport_hint(error: str) -> str:
    """把「網路層例外」壓成一句看得懂的話。

    ``fetch_bars`` 的傳輸錯誤原文是 requests 的例外字串，裡面塞滿了整個
    URL（還帶 query string）。直接貼進 640px 的對話框只會被截斷成亂碼，
    所以這裡只留下原因類別；原文長度不超過一句話時才照登。
    """
    low = str(error or "").lower()
    if "timeout" in low or "timed out" in low:
        return "timeout（Alpaca 沒有在時限內回應）"
    if any(token in low for token in (
            "connection", "newconnectionerror", "name resolution",
            "getaddrinfo", "ssl", "proxy", "certificate")):
        return "無法連上 Alpaca（網路不通，或被防火牆／代理阻擋）"
    detail = " ".join(str(error or "").split())
    if not detail:
        return "無法連上 Alpaca（原因不明）"
    return detail if len(detail) <= 100 else detail[:99] + "…"


def _alpaca_probe_message(reason: str, *, ok: bool, seconds: float = 0.0,
                          error: str = "") -> str:
    """把一次 Alpaca 連線測試的結果寫成一句話（不拋例外、不含 Secret）。"""
    elapsed = f"{max(0.0, float(seconds)):.2f}s"
    if ok and reason == UNAVAILABLE_NO_BARS:
        # 401/403 之外最常見的「不是錯」：這個窗口沒有 BOATS 成交。
        return f"連線成功 · {elapsed} · 憑證可用（此時間窗沒有 BOATS 成交，屬正常）"
    if ok:
        return f"連線成功 · {elapsed} · 憑證可用，BOATS 隔夜資料可讀取"
    if reason == UNAVAILABLE_AUTH_FAILED:
        return "連線失敗：憑證無效（401），請確認 Key ID 與 Secret"
    if reason == UNAVAILABLE_NOT_SUBSCRIBED:
        return "連線失敗：目前方案不含 BOATS 隔夜資料（403/422）"
    if reason == UNAVAILABLE_RATE_LIMITED:
        return "連線失敗：請求過於頻繁（429），請稍後再試"
    if reason == UNAVAILABLE_NOT_CONFIGURED:
        return "未設定 Alpaca 憑證"
    if reason == UNAVAILABLE_TRANSPORT or not reason:
        return f"連線失敗：{_transport_hint(error)}"
    detail = " ".join(str(error or "").split())
    return f"連線失敗：{detail[:100]}" if detail else "連線失敗：無法連上 Alpaca（原因不明）"


def _probe_alpaca(key_id: str, secret: str, *, fetch: Callable[..., Any] | None = None,
                  now: datetime | None = None,
                  timeout: float = ALPACA_PROBE_TIMEOUT) -> tuple[bool, str]:
    """打一次最小的 BOATS bars 請求，回 ``(是否可用, 一句話結果)``。

    重用 :func:`fa.data.alpaca_provider.fetch_bars`（它本身就把 401/403/429/
    網路錯誤變成 ``unavailable_reason``，不拋例外），所以這裡不需要另寫 HTTP。
    ``fetch`` / ``now`` 只給測試注入假的 client 與固定時間。

    任何例外都在這裡被接住並轉成文字——這個函式給背景執行緒呼叫，不能讓
    例外穿過 ``after()`` 落到 Tk。
    """
    if not key_id or not secret:
        return False, "未設定 Alpaca 憑證"
    client = fetch if fetch is not None else fetch_bars
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    started = time.perf_counter()
    try:
        result = client(
            [ALPACA_PROBE_TICKER],
            moment - ALPACA_PROBE_WINDOW,
            moment,
            credentials=AlpacaCredentials(key_id=key_id, secret=secret),
            timeout=timeout,
            limit=ALPACA_PROBE_LIMIT,
        )
    except Exception as exc:  # noqa: BLE001 - 背景執行緒不能讓例外跑出去
        detail = _scrub_alpaca(str(exc) or type(exc).__name__, key_id, secret)
        return False, f"連線失敗：{detail}"

    elapsed = time.perf_counter() - started
    reason = str(getattr(result, "unavailable_reason", "") or "")
    success = bool(getattr(result, "ok", False)) or reason == UNAVAILABLE_NO_BARS
    detail = _scrub_alpaca(str(getattr(result, "error", "") or ""), key_id, secret)
    return success, _alpaca_probe_message(reason, ok=success, seconds=elapsed,
                                          error=detail)


# ---------------------------------------------------------------- 對話框 -----

class SettingsDialog(tk.Toplevel):
    """Modal 的設定視窗：AI 模型供應商、Alpaca 憑證與趨勢標注路徑。

    ``on_saved`` 只在「AI 模型」儲存成功後呼叫；切換供應商、清除金鑰、
    以及 Alpaca 與路徑的儲存都不呼叫，避免把無關的變動誤報成「API Key
    已更新」。
    """

    def __init__(self, parent: tk.Misc, on_saved: Callable[[], None] | None = None):
        super().__init__(parent)
        self._parent = parent
        self._on_saved = on_saved
        self._busy = False
        self._alpaca_busy = False
        self._ai_busy = False
        self._closed = False

        self.title("設定")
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

        # AI 模型：供應商、金鑰、模型、Base URL（未存的輸入暫存在記憶體）
        self.provider_var = tk.StringVar(value="")
        self.ai_key_var = tk.StringVar(value="")
        self.ai_show_var = tk.BooleanVar(value=False)
        self.ai_model_var = tk.StringVar(value="")
        self.ai_base_url_var = tk.StringVar(value="")
        self.ai_status_var = tk.StringVar(value="")
        self.ai_message_var = tk.StringVar(value="")
        self.ai_frame = None
        self.ai_buttons = ()
        self._ai_pid: str | None = None
        self._ai_drafts: dict[str, dict[str, str]] = {}

        # Alpaca 隔夜報價憑證（選填；憑證存在才會登記 provider）
        self.alpaca_key_var = tk.StringVar(value="")
        self.alpaca_secret_var = tk.StringVar(value="")
        self.alpaca_show_var = tk.BooleanVar(value=False)
        self.alpaca_status_var = tk.StringVar(value="")
        self.alpaca_detail_var = tk.StringVar(value="")
        self.alpaca_env_var = tk.StringVar(value="")
        self.alpaca_message_var = tk.StringVar(value="")
        self.alpaca_frame = None
        self.alpaca_buttons = ()

        # 趨勢標注路徑（外部設定檔裡的值；空 = 未設定）
        self.workspace_var = tk.StringVar(value="")
        self.python_var = tk.StringVar(value="")
        self.paths_status_var = tk.StringVar(value="")
        self.paths_frame = None
        self.save_paths_btn = None
        self.browse_buttons = ()

        self._build()
        self._refresh_ai()
        self._refresh_status()
        self._refresh_alpaca()
        self._refresh_paths()
        self._show_message("儲存後立即生效，不需重啟程式。", "muted")
        self._place_over_parent()
        self._grab()

        self.key_entry.focus_set()

    # ---- layout ------------------------------------------------------
    def _build(self) -> None:
        # 區塊一個接一個長，1366×768 的筆電上會比螢幕還高。內容放進 Canvas，
        # 需要時才出現捲軸：視窗高度封頂在可用範圍，底部按鈕因此一定按得到。
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self._body_view = body
        self._scrollbar = ttk.Scrollbar(body, orient="vertical")
        self._body = tk.Canvas(body, borderwidth=0, highlightthickness=0,
                               background=BG_APP, yscrollincrement=24)
        self._body.configure(yscrollcommand=self._scrollbar.set)
        self._scrollbar.configure(command=self._body.yview)
        self._body.pack(side="left", fill="both", expand=True)

        outer = ttk.Frame(self._body, padding=PAD_CARD)
        self._outer = outer
        self._body_window = self._body.create_window((0, 0), window=outer,
                                                     anchor="nw")
        outer.bind("<Configure>", self._sync_body, add="+")
        self._body.bind("<Configure>", self._sync_body, add="+")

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

        # 2) AI 模型：有多供應商設定 API 就用新區塊；舊安裝（或分支還沒
        #    合併）退回原本的 DeepSeek 單一金鑰區塊，行為與舊版一致。
        if _load_llm_api() is not None:
            self._build_ai_section(outer)
        else:
            self._build_deepseek_section(outer)

        # 3) Alpaca 隔夜報價憑證（選填；自己的按鈕列與訊息列）
        self._build_alpaca_section(outer)

        # 4) 趨勢標注路徑（沒有對應的設定 API 時整段不出現）
        self._build_paths_section(outer)

        # 5) 只有「關閉」留在最底部：各區塊的動作都待在自己的區塊裡，
        #    免得三組「儲存」混在同一列分不清作用對象。
        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(PAD_SECTION, 0))
        self.close_btn = ttk.Button(buttons, text="關閉", command=self.close)
        self.close_btn.pack(side="right")

        # 6) 訊息列（單行，成功／失敗用顏色區分）
        self.message_label = ttk.Label(outer, textvariable=self.message_var,
                                       anchor="w", justify="left")
        self.message_label.pack(fill="x", pady=(PAD_SECTION - 2, 0))

        self._bind_wheel(outer)

    def _bind_wheel(self, widget: tk.Misc) -> None:
        """把滾輪綁在每個子元件上（不影響其他視窗的 bind_all）。"""
        try:
            widget.bind("<MouseWheel>", self._on_body_wheel, add="+")
            for child in widget.winfo_children():
                self._bind_wheel(child)
        except tk.TclError:
            pass

    def _sync_body(self, _event=None) -> None:
        """內容或視窗尺寸變了：更新捲動範圍、內寬與捲軸。"""
        try:
            self._body.configure(scrollregion=self._body.bbox("all"))
            width = self._body.winfo_width()
            if width > 1:
                self._body.itemconfigure(self._body_window, width=width)
        except tk.TclError:
            return
        self._sync_scrollbar()

    def _sync_scrollbar(self) -> None:
        """只有內容比視窗高時才把捲軸排進來，內容剛好時畫面不多一條。"""
        try:
            needed = self._outer.winfo_reqheight() > self._body.winfo_height() + 1
            shown = self._scrollbar.winfo_ismapped()
        except tk.TclError:
            return
        try:
            if needed and not shown:
                self._scrollbar.pack(side="right", fill="y", before=self._body)
            elif not needed and shown:
                self._scrollbar.pack_forget()
                self._body.yview_moveto(0)
        except tk.TclError:
            pass

    def _on_body_wheel(self, event) -> None:
        """滾輪只在內容溢出、而且游標真的在這個視窗裡時才捲動。"""
        try:
            if not self._scrollbar.winfo_ismapped():
                return
        except tk.TclError:
            return
        widget = getattr(event, "widget", None)
        while widget is not None:
            if widget is self:
                break
            widget = getattr(widget, "master", None)
        else:
            return
        step = -1 if getattr(event, "delta", 0) > 0 else 1
        try:
            self._body.yview_scroll(step, "units")
        except tk.TclError:
            pass

    def _build_deepseek_section(self, outer: ttk.Frame) -> None:
        """舊版介面：只有 DeepSeek 一把金鑰。

        只有拿不到多供應商設定 API 時才會用到；行為與舊版完全相同，連
        按鈕順序都沒動，讓舊安裝不必跟著升級。
        """
        entry_box = ttk.LabelFrame(outer, text=" DeepSeek API Key ",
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

        deepseek_buttons = ttk.Frame(entry_box)
        deepseek_buttons.pack(fill="x", pady=(PAD_SECTION - 2, 0))
        self.clear_btn = ttk.Button(deepseek_buttons, text="清除金鑰",
                                    command=self._on_clear)
        self.clear_btn.pack(side="right")
        self.save_btn = ttk.Button(deepseek_buttons, text="儲存", command=self._on_save)
        self.save_btn.pack(side="right", padx=(0, 6))
        self.test_btn = ttk.Button(deepseek_buttons, text="測試連線",
                                   command=self._on_test)
        self.test_btn.pack(side="right", padx=(0, 6))
        self.ai_buttons = ()

    def _build_ai_section(self, outer: ttk.Frame) -> None:
        """AI 模型區：供應商、API Key、模型、Base URL 與自己的動作列。

        四列欄位靠左對齊，標籤在欄 0、控制項從欄 1 起；按鈕與訊息留在區塊
        內，跟下面的 Alpaca 區對稱，免得幾組同名按鈕混在視窗底部。
        """
        frame = ttk.LabelFrame(outer, text=" AI 模型 ", style="Section.TLabelframe")
        frame.pack(fill="x", pady=(PAD_SECTION, 0))
        frame.columnconfigure(1, weight=1)
        self.ai_frame = frame
        wrap = DIALOG_WIDTH - 2 * PAD_CARD - 2 * PAD_SECTION - 8

        ttk.Label(frame, text="供應商:", style="Hint.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8))
        self.provider_box = ttk.Combobox(
            frame, textvariable=self.provider_var, state="readonly", width=28,
            values=[_provider_choice(row) for row in _provider_catalog()])
        self.provider_box.grid(row=0, column=1, sticky="w")
        self.provider_box.bind("<<ComboboxSelected>>", self._on_provider_change)

        ttk.Label(frame, text="API Key:", style="Hint.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=(PAD_COMPACT, 0))
        key_row = ttk.Frame(frame)
        key_row.grid(row=1, column=1, columnspan=2, sticky="we",
                     pady=(PAD_COMPACT, 0))
        self.ai_key_entry = ttk.Entry(key_row, textvariable=self.ai_key_var,
                                      show="•", width=36)
        self.ai_key_entry.pack(side="left", fill="x", expand=True)
        self.ai_show_check = ttk.Checkbutton(
            key_row, text="顯示", variable=self.ai_show_var,
            command=self._toggle_ai_show)
        self.ai_show_check.pack(side="left", padx=(8, 0))

        ttk.Label(frame, text="模型:", style="Hint.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 8), pady=(PAD_COMPACT, 0))
        self.model_box = ttk.Combobox(frame, textvariable=self.ai_model_var,
                                      state="normal", width=28)
        self.model_box.grid(row=2, column=1, sticky="w", pady=(PAD_COMPACT, 0))

        ttk.Label(frame, text="Base URL:", style="Hint.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, 8), pady=(PAD_COMPACT, 0))
        self.ai_base_url_entry = ttk.Entry(
            frame, textvariable=self.ai_base_url_var, width=44)
        self.ai_base_url_entry.grid(row=3, column=1, columnspan=2, sticky="we",
                                    pady=(PAD_COMPACT, 0))

        ttk.Label(frame, text=AI_HINT_TEXT, style="Faint.TLabel",
                  wraplength=wrap, justify="left").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(PAD_COMPACT, 0))

        self.ai_status_label = ttk.Label(frame, textvariable=self.ai_status_var,
                                         style="Faint.TLabel", wraplength=wrap,
                                         justify="left")
        self.ai_status_label.grid(row=5, column=0, columnspan=3, sticky="w",
                                  pady=(PAD_COMPACT, 0))

        button_row = ttk.Frame(frame)
        button_row.grid(row=6, column=0, columnspan=3, sticky="e",
                        pady=(PAD_SECTION - 2, 0))
        self.ai_clear_btn = ttk.Button(button_row, text="清除此供應商金鑰",
                                       command=self._on_ai_clear_key)
        self.ai_clear_btn.pack(side="right")
        self.ai_test_btn = ttk.Button(button_row, text="測試連線",
                                      command=self._on_ai_test)
        self.ai_test_btn.pack(side="right", padx=(0, 6))
        self.ai_save_btn = ttk.Button(button_row, text="儲存",
                                      command=self._on_ai_save)
        self.ai_save_btn.pack(side="right", padx=(0, 6))

        self.ai_message_label = ttk.Label(
            frame, textvariable=self.ai_message_var, style="Faint.TLabel",
            wraplength=wrap, justify="left")
        self.ai_message_label.grid(row=7, column=0, columnspan=3, sticky="w",
                                   pady=(PAD_COMPACT, 0))

        # 對外沿用舊名稱：底部「關閉」以外的共用邏輯（busy 切換、焦點）
        # 不必知道這次畫的是新區塊還是舊區塊。
        self.key_entry = self.ai_key_entry
        self.test_btn = self.ai_test_btn
        self.save_btn = self.ai_save_btn
        self.clear_btn = self.ai_clear_btn
        self.ai_buttons = (self.ai_save_btn, self.ai_test_btn, self.ai_clear_btn)

    def _build_alpaca_section(self, outer: ttk.Frame) -> None:
        """Alpaca 憑證區：狀態、Key ID／Secret、自己的按鈕列與訊息列。

        按鈕放在區塊內，而不是擠進底部共用的那一列：底部已經有 DeepSeek 的
        「測試連線／儲存／清除金鑰」，再放一組同名按鈕會分不清作用對象。
        """
        frame = ttk.LabelFrame(outer, text=" Alpaca 隔夜報價（選填） ",
                               style="Section.TLabelframe")
        frame.pack(fill="x", pady=(PAD_SECTION, 0))
        frame.columnconfigure(1, weight=1)
        self.alpaca_frame = frame
        wrap = DIALOG_WIDTH - 2 * PAD_CARD - 2 * PAD_SECTION - 8

        self.alpaca_status_label = ttk.Label(
            frame, textvariable=self.alpaca_status_var, style="Hint.TLabel")
        self.alpaca_status_label.grid(row=0, column=0, columnspan=3, sticky="w")

        ttk.Label(frame, textvariable=self.alpaca_detail_var,
                  style="Faint.TLabel", font=(FONT_MONO, 9)).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(1, PAD_COMPACT))

        ttk.Label(frame, text="Key ID:", style="Hint.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 8))
        self.alpaca_key_entry = ttk.Entry(frame, textvariable=self.alpaca_key_var,
                                          width=44)
        self.alpaca_key_entry.grid(row=2, column=1, columnspan=2, sticky="we")

        ttk.Label(frame, text="Secret:", style="Hint.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, 8), pady=(PAD_COMPACT, 0))
        secret_row = ttk.Frame(frame)
        secret_row.grid(row=3, column=1, columnspan=2, sticky="we",
                        pady=(PAD_COMPACT, 0))
        self.alpaca_secret_entry = ttk.Entry(
            secret_row, textvariable=self.alpaca_secret_var, show="*", width=36)
        self.alpaca_secret_entry.pack(side="left", fill="x", expand=True)
        self.alpaca_show_check = ttk.Checkbutton(
            secret_row, text="顯示", variable=self.alpaca_show_var,
            command=self._toggle_alpaca_show)
        self.alpaca_show_check.pack(side="left", padx=(8, 0))

        ttk.Label(frame, text=ALPACA_HINT_TEXT, style="Faint.TLabel",
                  wraplength=wrap, justify="left").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(PAD_COMPACT, 0))

        # 只有來源是環境變數時才有字（grid_remove 讓空白列不佔高度）。
        self.alpaca_env_label = ttk.Label(
            frame, textvariable=self.alpaca_env_var, foreground=COLOR_WARN,
            wraplength=wrap, justify="left")
        self.alpaca_env_label.grid(row=5, column=0, columnspan=3, sticky="w",
                                   pady=(PAD_COMPACT, 0))
        self.alpaca_env_label.grid_remove()

        button_row = ttk.Frame(frame)
        button_row.grid(row=6, column=0, columnspan=3, sticky="e",
                        pady=(PAD_SECTION - 2, 0))
        self.alpaca_test_btn = ttk.Button(button_row, text="測試連線",
                                          command=self._on_test_alpaca)
        self.alpaca_test_btn.pack(side="left", padx=(0, 6))
        self.alpaca_save_btn = ttk.Button(button_row, text="儲存",
                                          command=self._on_save_alpaca)
        self.alpaca_save_btn.pack(side="left", padx=(0, 6))
        self.alpaca_clear_btn = ttk.Button(button_row, text="清除",
                                           command=self._on_clear_alpaca)
        self.alpaca_clear_btn.pack(side="left")
        self.alpaca_buttons = (self.alpaca_test_btn, self.alpaca_save_btn,
                               self.alpaca_clear_btn)

        self.alpaca_message_label = ttk.Label(
            frame, textvariable=self.alpaca_message_var, style="Faint.TLabel",
            wraplength=wrap, justify="left")
        self.alpaca_message_label.grid(row=7, column=0, columnspan=3, sticky="w",
                                       pady=(PAD_COMPACT, 0))

    def _build_paths_section(self, outer: ttk.Frame) -> None:
        """趨勢標注路徑區；沒有設定 API（舊安裝）就整段略過。"""
        if _load_paths_api() is None:
            return

        frame = ttk.LabelFrame(outer, text=" 趨勢標注 ",
                               style="Section.TLabelframe")
        frame.pack(fill="x", pady=(PAD_SECTION, 0))
        frame.columnconfigure(1, weight=1)
        self.paths_frame = frame

        ttk.Label(frame, text="趨勢標注專案目錄:", style="Hint.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8))
        self.workspace_entry = ttk.Entry(
            frame, textvariable=self.workspace_var, width=PATH_ENTRY_WIDTH)
        self.workspace_entry.grid(row=0, column=1, sticky="we")
        self.browse_workspace_btn = ttk.Button(
            frame, text="瀏覽…", width=7, command=self._browse_workspace)
        self.browse_workspace_btn.grid(row=0, column=2, sticky="e", padx=(8, 0))
        ttk.Label(
            frame,
            text="trends_recogniser 專案根目錄（含 tools/labeler.py）；留空 = 使用預設值",
            style="Faint.TLabel",
            wraplength=DIALOG_WIDTH - 2 * PAD_CARD - 2 * PAD_SECTION,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, PAD_SECTION - 2))

        ttk.Label(frame, text="標注器 Python:", style="Hint.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 8))
        self.python_entry = ttk.Entry(
            frame, textvariable=self.python_var, width=PATH_ENTRY_WIDTH)
        self.python_entry.grid(row=2, column=1, sticky="we")
        self.browse_python_btn = ttk.Button(
            frame, text="瀏覽…", width=7, command=self._browse_python)
        self.browse_python_btn.grid(row=2, column=2, sticky="e", padx=(8, 0))
        ttk.Label(
            frame,
            text="需含 numpy/scipy/matplotlib 的 python.exe；留空 = 使用預設值",
            style="Faint.TLabel",
            wraplength=DIALOG_WIDTH - 2 * PAD_CARD - 2 * PAD_SECTION,
            justify="left",
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(2, PAD_SECTION - 2))

        ttk.Label(frame, textvariable=self.paths_status_var,
                  style="Faint.TLabel").grid(
            row=4, column=0, columnspan=3, sticky="w")

        paths_buttons = ttk.Frame(frame)
        paths_buttons.grid(row=5, column=0, columnspan=3, sticky="e",
                           pady=(PAD_SECTION - 2, 0))
        self.save_paths_btn = ttk.Button(paths_buttons, text="儲存路徑",
                                         command=self._on_save_paths)
        self.save_paths_btn.pack(side="right")

        self.browse_buttons = (self.browse_workspace_btn, self.browse_python_btn)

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

    def _refresh_paths(self) -> None:
        """把使用者設定檔裡的路徑填進輸入框，並更新「目前生效」。"""
        api = _load_paths_api()
        if api is None or self.paths_frame is None:
            return
        get_paths, resolve_paths, _set_paths = api
        try:
            saved = get_paths() or {}
        except Exception:  # noqa: BLE001 - 設定檔壞掉不該讓對話框開不起來
            log.warning("讀取趨勢標注路徑設定失敗", exc_info=True)
            saved = {}
        self.workspace_var.set(str(saved.get("workspace") or ""))
        self.python_var.set(str(saved.get("python") or ""))
        self._refresh_paths_status()

    def _refresh_paths_status(self) -> None:
        """重算「目前生效：…（來源：…）」，只讀不寫。"""
        api = _load_paths_api()
        if api is None or self.paths_frame is None:
            return
        try:
            paths = api[1]() or {}
        except Exception:  # noqa: BLE001 - 解析失敗時講清楚，別讓畫面空白
            log.warning("解析趨勢標注路徑失敗", exc_info=True)
            self.paths_status_var.set("目前生效：（無法讀取設定）")
            return
        self.paths_status_var.set(_paths_status_text(paths))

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
        # 新舊兩種主區塊的按鈕都用同名屬性指向，這裡只需去重後統一切換。
        buttons = [b for b in (self.test_btn, self.save_btn, self.clear_btn,
                               self.save_paths_btn) if b is not None]
        buttons.extend(self.browse_buttons)
        buttons.extend(self.alpaca_buttons)
        buttons.extend(self.ai_buttons)
        for button in dict.fromkeys(buttons):
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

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

    # ---- AI 模型 ------------------------------------------------------
    def _current_pid(self) -> str | None:
        """這一頁正在看的供應商 id。"""
        return _pid_from_choice(self.provider_var.get())

    def _active_pid(self) -> str | None:
        """設定檔裡實際生效的供應商 id；讀不到就回 ``None``。"""
        api = _load_llm_api()
        if api is None:
            return None
        func = api.get("active_llm_provider")
        if func is None:
            try:
                from fa.llm import active_provider as func  # type: ignore[no-redef]
            except ImportError:
                return None
        try:
            pid = str(func() or "").strip()
        except Exception:  # noqa: BLE001 - 設定檔壞掉不該讓對話框開不起來
            log.warning("讀取目前 LLM 供應商失敗", exc_info=True)
            return None
        return pid or None

    def _refresh_ai(self) -> None:
        """開窗時把生效的供應商填進下拉，並載入它已存的設定。"""
        api = _load_llm_api()
        if api is None or self.ai_frame is None:
            return
        pid = self._active_pid() or _provider_catalog()[0][0]
        self._ai_pid = pid
        self.provider_var.set(_provider_choice(_preset_row(pid)))
        self._load_provider_into_ui(pid)
        self._refresh_ai_status()

    def _refresh_ai_status(self) -> None:
        """重算「目前使用：…」與遮罩金鑰；切換、儲存、清除後都呼叫。"""
        api = _load_llm_api()
        if api is None or self.ai_frame is None:
            return
        pid = self._current_pid() or self._active_pid()
        if not pid:
            self.ai_status_var.set("目前使用：（尚未設定供應商）")
            return
        label = _preset_row(pid)[1]
        try:
            _key, source = api["resolve_llm_api_key"](pid)
        except Exception:  # noqa: BLE001
            log.warning("讀取 LLM 金鑰狀態失敗（%s）", pid, exc_info=True)
            _key, source = None, ""
        try:
            masked = str(api["masked_llm_key"](pid) or "")
        except Exception:  # noqa: BLE001
            log.warning("遮罩 LLM 金鑰失敗（%s）", pid, exc_info=True)
            masked = "（無法讀取）"
        active = self._active_pid()
        active_label = _preset_row(active)[1] if active else ""
        self.ai_status_var.set(_clip(
            _ai_status_text(label, masked, str(source or ""), active_label)))

    def _store_ai_draft(self) -> None:
        """把這一頁還沒存的輸入暫存在記憶體（切換供應商前呼叫，不寫檔）。"""
        pid = self._ai_pid
        if not pid:
            return
        self._ai_drafts[pid] = {
            "api_key": self.ai_key_var.get().strip(),
            "model": self.ai_model_var.get().strip(),
            "base_url": self.ai_base_url_var.get().strip(),
        }

    def _load_provider_into_ui(self, pid: str) -> None:
        """把某家供應商的已存設定（或暫存草稿）填進四個欄位。

        金鑰一律不從設定檔讀回輸入框：留白代表「不修改」，這比把原文再
        顯示一次安全，也免得多踩一次遮罩的路徑。
        """
        api = _load_llm_api()
        _pid, _label, base_url, default_model = _preset_row(pid)
        stored: dict[str, Any] = {}
        if api is not None:
            try:
                stored = api["get_llm_provider_settings"](pid) or {}
            except Exception:  # noqa: BLE001 - 讀不到就當沒存過
                log.warning("讀取 LLM 供應商設定失敗（%s）", pid, exc_info=True)
                stored = {}
        draft = self._ai_drafts.get(pid, {})

        self.ai_show_var.set(False)
        try:
            self.ai_key_entry.configure(show="•")
        except tk.TclError:
            pass
        self.ai_key_var.set(draft.get("api_key", ""))
        self.ai_model_var.set(
            draft.get("model") or str(stored.get("model") or "") or default_model)
        self.ai_base_url_var.set(
            draft.get("base_url") or str(stored.get("base_url") or "") or base_url)
        try:
            self.model_box.configure(values=_model_choices(
                [self.ai_model_var.get(), default_model]))
        except tk.TclError:
            pass

    def _on_provider_change(self, _event=None) -> None:
        """換供應商：先記住這一頁的輸入，再載入新那家的值。"""
        if self._ai_busy:
            return
        pid = self._current_pid()
        if not pid or pid == self._ai_pid:
            return
        self._store_ai_draft()
        self._ai_pid = pid
        self._load_provider_into_ui(pid)
        self._refresh_ai_status()
        self._show_ai_message("已切換供應商；按「儲存」才會寫入設定。", "muted")

    def _toggle_ai_show(self) -> None:
        self.ai_key_entry.configure(show="" if self.ai_show_var.get() else "•")

    def _show_ai_message(self, text: str, kind: str = "info") -> None:
        colour = {
            "ok": COLOR_OK,
            "error": COLOR_ERROR,
            "busy": TEXT_MUTED,
        }.get(kind, TEXT_MUTED)
        self.ai_message_var.set(_clip(text))
        try:
            self.ai_message_label.configure(foreground=colour)
        except tk.TclError:
            pass

    def _set_ai_busy(self, busy: bool) -> None:
        self._ai_busy = busy
        state = "disabled" if busy else "normal"
        for button in self.ai_buttons:
            try:
                button.configure(state=state)
            except tk.TclError:
                pass
        # 測試與儲存互斥：連線中不該再按一次儲存把金鑰換掉。
        try:
            self.provider_box.configure(state="disabled" if busy else "readonly")
        except tk.TclError:
            pass

    def _on_ai_test(self) -> None:
        """測試連線：主執行緒擋掉明顯錯誤，網路丟背景執行緒。"""
        api = _load_llm_api()
        if api is None or self._ai_busy:
            return
        pid = self._current_pid()
        if not pid:
            self._show_ai_message("請先選擇供應商", "error")
            return
        raw = self.ai_key_var.get().strip()
        key = raw
        if not key:
            try:
                key = str(api["resolve_llm_api_key"](pid)[0] or "").strip()
            except Exception:  # noqa: BLE001 - 讀不到就當未設定
                key = ""
        if not key:
            self._show_ai_message(
                "尚未設定金鑰：請填入 API Key，或先儲存一次再測試", "error")
            return
        if raw:
            problem = api["validate_llm_api_key"](pid, raw)
            if problem:
                self._show_ai_message(_scrub_secret(str(problem), raw), "error")
                return

        self._set_ai_busy(True)
        self._show_ai_message("正在連線…", "busy")
        threading.Thread(target=self._ai_test_worker, args=(pid, key),
                         name="llm-connection-test", daemon=True).start()

    def _ai_test_worker(self, pid: str, key: str) -> None:
        """背景執行緒：只碰網路，不碰 Tk；結果交回主執行緒。"""
        started = time.perf_counter()
        try:
            models = _list_provider_models(pid, key)
        except Exception as exc:  # noqa: BLE001 - 任何失敗都要變成一句訊息
            self._post(self._finish_ai_test, False, _format_test_error(exc, key), [])
            return
        elapsed = time.perf_counter() - started
        self._post(self._finish_ai_test, True,
                   _format_models_message(models, elapsed),
                   _model_choices(models))

    def _finish_ai_test(self, ok: bool, text: str, names=()) -> None:
        if self._closed or not self.winfo_exists():
            return
        self._set_ai_busy(False)
        if ok and names:
            pid = self._current_pid()
            preset_model = _preset_row(pid)[3] if pid else ""
            try:
                self.model_box.configure(values=list(names))
            except tk.TclError:
                pass
            # 只在使用者還沒挑模型時才換成清單第一筆，避免蓋掉自己的選擇。
            if not self.ai_model_var.get().strip() or \
                    self.ai_model_var.get().strip() == preset_model:
                self.ai_model_var.set(names[0])
        self._show_ai_message(text, "ok" if ok else "error")

    def _on_ai_save(self) -> None:
        """儲存：先驗金鑰，再依序寫供應商／金鑰／模型／Base URL。"""
        api = _load_llm_api()
        if api is None or self._busy:
            return
        pid = self._current_pid()
        if not pid:
            self._show_ai_message("請先選擇供應商", "error")
            return
        key = self.ai_key_var.get().strip()
        model = self.ai_model_var.get().strip()
        base_url = self.ai_base_url_var.get().strip()
        if key:
            problem = api["validate_llm_api_key"](pid, key)
            if problem:
                self._show_ai_message(_scrub_secret(str(problem), key), "error")
                return

        try:
            api["set_llm_provider"](pid)
            if key:
                api["set_llm_api_key"](pid, key)
            if model:
                api["set_llm_model"](pid, model)
            # 輸入框裡還是預設端點時寫空字串：設定檔留白，之後 preset 換了
            # 才跟著換，不會被今天抄下來的網址綁住。
            stored_url = "" if base_url == _preset_row(pid)[2] else base_url
            api["set_llm_base_url"](pid, stored_url)
        except ValueError as exc:
            self._show_ai_message(_scrub_secret(str(exc), key), "error")
            return
        except Exception as exc:  # noqa: BLE001 - I/O 失敗留在訊息列
            self._show_ai_message(
                "儲存失敗：" + _scrub_secret(str(exc), key), "error")
            return

        if pid == "deepseek":  # 舊的模型快取只屬於 DeepSeek 客戶端
            _reset_model_cache()
        # 輸入框清空並重新上鎖，避免明文金鑰留在畫面上。
        self.ai_key_var.set("")
        self.ai_show_var.set(False)
        try:
            self.ai_key_entry.configure(show="•")
        except tk.TclError:
            pass
        self._ai_drafts[pid] = {"api_key": "", "model": model,
                                "base_url": base_url}
        self._refresh_ai_status()
        self._show_ai_message(f"已儲存 · 目前使用：{_preset_row(pid)[1]}", "ok")
        log.info("已儲存 LLM 設定（provider=%s, model=%s）",
                 pid, model or "（預設）")
        self._notify_saved()

    def _on_ai_clear_key(self) -> None:
        """只清這一家已儲存的金鑰，不動其他家與供應商選擇。"""
        api = _load_llm_api()
        if api is None or self._ai_busy:
            return
        pid = self._current_pid()
        if not pid:
            self._show_ai_message("請先選擇供應商", "error")
            return
        label = _preset_row(pid)[1]
        if not messagebox.askyesno(
            "清除金鑰",
            f"確定要清除 {label} 已儲存的金鑰嗎？\n"
            "清除後若沒有環境變數的備援金鑰，該供應商將無法使用。",
            parent=self,
        ):
            return
        try:
            api["clear_llm_api_key"](pid)
        except Exception as exc:  # noqa: BLE001
            self._show_ai_message(
                "清除失敗：" + _scrub_secret(str(exc), None), "error")
            return

        self.ai_key_var.set("")
        self._ai_drafts.pop(pid, None)
        self._refresh_ai_status()
        self._show_ai_message(f"已清除 {label} 的使用者設定金鑰", "ok")
        log.info("已清除 LLM 金鑰（provider=%s）", pid)

    # ---- Alpaca 憑證 --------------------------------------------------
    def _refresh_alpaca(self) -> None:
        """重讀 Alpaca 憑證狀態：一句話「有沒有生效」＋遮罩細節。"""
        try:
            key_id, secret, source = resolve_alpaca_credentials()
        except Exception:  # noqa: BLE001 - 設定檔壞掉不該讓對話框開不起來
            log.warning("讀取 Alpaca 憑證狀態失敗", exc_info=True)
            key_id, secret, source = "", "", "none"

        self.alpaca_status_var.set(_alpaca_status_text(key_id, secret, source))
        self.alpaca_detail_var.set(_alpaca_detail_text(key_id, secret, source))
        enabled = bool(key_id and secret)
        try:
            self.alpaca_status_label.configure(
                foreground=COLOR_OK if enabled else TEXT_HINT)
        except tk.TclError:
            pass

        warning = _alpaca_env_warning(source)
        self.alpaca_env_var.set(warning)
        try:
            if warning:
                self.alpaca_env_label.grid()
            else:
                self.alpaca_env_label.grid_remove()
        except tk.TclError:
            pass

    def _toggle_alpaca_show(self) -> None:
        self.alpaca_secret_entry.configure(
            show="" if self.alpaca_show_var.get() else "*")

    def _show_alpaca_message(self, text: str, kind: str = "info") -> None:
        colour = {
            "ok": COLOR_OK,
            "error": COLOR_ERROR,
            "busy": TEXT_MUTED,
        }.get(kind, TEXT_MUTED)
        self.alpaca_message_var.set(_clip(text))
        try:
            self.alpaca_message_label.configure(foreground=colour)
        except tk.TclError:
            pass

    def _set_alpaca_busy(self, busy: bool) -> None:
        self._alpaca_busy = busy
        state = "disabled" if busy else "normal"
        for button in self.alpaca_buttons:
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

    def _on_test_alpaca(self) -> None:
        """測試連線：先在主執行緒擋掉明顯的錯誤，再丟背景跑網路。"""
        if self._alpaca_busy:
            return
        try:
            resolved = resolve_alpaca_credentials()
        except Exception:  # noqa: BLE001 - 讀不到就當未設定
            resolved = ("", "", "none")
        key_id, secret = _alpaca_test_pair(
            self.alpaca_key_var.get(), self.alpaca_secret_var.get(), resolved)
        if not key_id or not secret:
            self._show_alpaca_message(
                "未設定 Alpaca 憑證：請填入 Key ID 與 Secret，或先設定環境變數。", "error")
            return

        self._set_alpaca_busy(True)
        self._show_alpaca_message("正在連線 Alpaca…", "busy")
        threading.Thread(target=self._alpaca_worker, args=(key_id, secret),
                         name="alpaca-credential-test", daemon=True).start()

    def _alpaca_worker(self, key_id: str, secret: str) -> None:
        """背景執行緒：只打網路，不碰 Tk；結果交給 ``_post`` 回主執行緒。"""
        try:
            ok, text = _probe_alpaca(key_id, secret)
        except Exception as exc:  # noqa: BLE001 - 背景執行緒不能讓例外跑出去
            ok, text = False, f"連線失敗：{_scrub_alpaca(str(exc), key_id, secret)}"
        self._post(self._finish_alpaca_test, ok, text)

    def _finish_alpaca_test(self, ok: bool, text: str) -> None:
        if self._closed or not self.winfo_exists():
            return
        self._set_alpaca_busy(False)
        self._show_alpaca_message(text, "ok" if ok else "error")

    def _on_save_alpaca(self) -> None:
        if self._alpaca_busy:
            return
        try:
            current = get_alpaca_credentials()
        except Exception:  # noqa: BLE001 - 讀不到就當沒存過
            current = ("", "")
        key_id, secret, error = _alpaca_inputs(
            self.alpaca_key_var.get(), self.alpaca_secret_var.get(), current)
        if error:
            self._show_alpaca_message(error, "error")
            return

        try:
            set_alpaca_credentials(key_id, secret)
        except ValueError as exc:
            self._show_alpaca_message(_scrub_alpaca(str(exc), key_id, secret),
                                      "error")
            return
        except Exception as exc:  # noqa: BLE001 - I/O 失敗留在訊息列
            self._show_alpaca_message(
                "儲存失敗：" + _scrub_alpaca(str(exc), key_id, secret), "error")
            return

        # 輸入框清空並重新上鎖，避免明文金鑰留在畫面上。
        self.alpaca_key_var.set("")
        self.alpaca_secret_var.set("")
        self.alpaca_show_var.set(False)
        self.alpaca_secret_entry.configure(show="*")
        self._refresh_alpaca()
        try:
            _, _, source = resolve_alpaca_credentials()
        except Exception:  # noqa: BLE001
            source = "config"
        if source == "env":
            self._show_alpaca_message(
                "已儲存到使用者設定檔 · 但目前仍以環境變數為準（見上方提醒）", "ok")
        else:
            self._show_alpaca_message(
                f"已儲存 · {_alpaca_status_text(key_id, secret, source)}", "ok")
        log.info("已儲存 Alpaca 憑證（Key ID 遮罩 %s，來源：%s）",
                 masked_key(key_id), _ALPACA_SOURCE_LABELS.get(source, "未知來源"))

    def _on_clear_alpaca(self) -> None:
        if self._alpaca_busy:
            return
        if not messagebox.askyesno(
            "清除 Alpaca 憑證",
            "確定要清除已儲存的 Alpaca Key ID 與 Secret 嗎？\n"
            "清除後隔夜時段會顯示「來源不提供隔夜資料」。",
            parent=self,
        ):
            return
        try:
            clear_alpaca_credentials()
        except Exception as exc:  # noqa: BLE001
            self._show_alpaca_message(
                "清除失敗：" + _scrub_alpaca(str(exc)), "error")
            return

        self.alpaca_key_var.set("")
        self.alpaca_secret_var.set("")
        self.alpaca_show_var.set(False)
        self.alpaca_secret_entry.configure(show="*")
        self._refresh_alpaca()
        try:
            key_id, secret, source = resolve_alpaca_credentials()
        except Exception:  # noqa: BLE001
            key_id, secret, source = "", "", "none"
        if key_id and secret:  # 還有環境變數撐著，別說「已停用」
            self._show_alpaca_message(
                f"已清除使用者設定 · {_alpaca_status_text(key_id, secret, source)}",
                "ok")
        else:
            self._show_alpaca_message(f"已清除 · {ALPACA_DISABLED_TEXT}", "ok")
        log.info("已清除 Alpaca 憑證（來源：使用者設定檔）")

    # ---- 趨勢標注路徑 ------------------------------------------------
    def _browse_workspace(self) -> None:
        """用資料夾選擇器挑 trends_recogniser 專案根目錄。"""
        from tkinter import filedialog

        current = self.workspace_var.get().strip()
        options = {"parent": self, "title": "選擇趨勢標注專案目錄",
                   "mustexist": True}
        if _is_dir(current):
            options["initialdir"] = current
        try:
            picked = filedialog.askdirectory(**options)
        except tk.TclError:
            return
        if picked:
            self.workspace_var.set(str(Path(picked)))

    def _browse_python(self) -> None:
        """挑標注器用的 python.exe。"""
        from tkinter import filedialog

        current = self.python_var.get().strip()
        options = {
            "parent": self,
            "title": "選擇標注器 Python",
            "filetypes": [("Python", "python.exe"), ("所有檔案", "*.*")],
        }
        if _is_file(current):
            options["initialdir"] = str(Path(current).parent)
            options["initialfile"] = Path(current).name
        try:
            picked = filedialog.askopenfilename(**options)
        except tk.TclError:
            return
        if picked:
            self.python_var.set(str(Path(picked)))

    def _on_save_paths(self) -> None:
        """驗證後寫入使用者設定檔；不呼叫金鑰的 ``on_saved``。"""
        if self._busy:
            return
        api = _load_paths_api()
        if api is None:
            self._show_message("目前的版本不支援趨勢標注路徑設定", "error")
            return

        workspace, python, error = _clean_path_inputs(
            self.workspace_var.get(), self.python_var.get())
        if error:
            self._show_message(error, "error")
            return

        try:
            api[2](workspace=workspace, python=python)
        except Exception as exc:  # noqa: BLE001 - I/O 失敗留在訊息列
            self._show_message(f"儲存失敗：{exc}", "error")
            return

        # 寫入的值可能被正規化（例如去尾斜線、展開 ~），重新讀一次才準。
        self._refresh_paths()
        self._show_message("已儲存趨勢標注路徑", "ok")
        log.info("已儲存趨勢標注路徑（workspace=%s, python=%s）",
                 workspace or "（預設）", python or "（預設）")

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
        # 高度跟內容走，但不出工作區：超過就靠捲軸捲，底部按鈕不會被工作列
        # 蓋掉（原本用 winfo_reqheight() 會撐到 790px 以上）。
        desired = self._outer.winfo_reqheight()
        room = (_usable_screen_height() or self.winfo_screenheight()) - SCREEN_MARGIN
        height = max(DIALOG_MIN_HEIGHT, min(desired, room))
        self._sync_scrollbar()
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
        # 置中到父視窗可能把對話框推出工作區，往下夾回來。
        y = max(0, min(y, max(0, (_usable_screen_height()
                                  or self.winfo_screenheight()) - height)))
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
