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
"""設定對話框「Alpaca 憑證」區塊的測試。

跟 ``test_settings_dialog_paths.py`` 一樣刻意不建立 Tk root（這台機器的 Tcl
不穩，會踩 ``Can't find a usable init.tcl``），只測可以抽成純函式的部分：
遮罩、狀態文字、輸入整理、連線結果文案，以及「Secret 不會出現在任何字串
輸出裡」。實際存檔走真正的 ``fa.config.user_config``，但把
``FA_CONFIG_DIR`` 指到臨時目錄。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from fa.config import user_config as uc
from fa.data.alpaca_provider import (
    UNAVAILABLE_AUTH_FAILED,
    UNAVAILABLE_NO_BARS,
    UNAVAILABLE_NOT_SUBSCRIBED,
    UNAVAILABLE_RATE_LIMITED,
    UNAVAILABLE_TRANSPORT,
)
from fa.gui import settings_dialog as sd
from fa.gui.settings_dialog import (
    ALPACA_DISABLED_TEXT,
    ALPACA_PROBE_WINDOW,
    _alpaca_detail_text,
    _alpaca_env_warning,
    _alpaca_inputs,
    _alpaca_probe_message,
    _alpaca_status_text,
    _alpaca_test_pair,
    _masked_secret,
    _probe_alpaca,
    _scrub_alpaca,
)

_KEY = "PKABCDEFGHIJKLMNOP"
_SECRET = "s3cr3t-very-secret-value-do-not-leak"

_ENV_KEYS = (
    "FA_ALPACA_KEY_ID",
    "FA_ALPACA_SECRET",
    "FA_CONFIG_DIR",
)


@pytest.fixture()
def clean_env(monkeypatch, tmp_path: Path):
    """臨時設定目錄 + 清掉 Alpaca 環境變數，避免讀到使用者的真的設定。"""
    with monkeypatch.context() as patch:
        for name in _ENV_KEYS:
            patch.delenv(name, raising=False)
        patch.setenv("FA_CONFIG_DIR", str(tmp_path))
        yield tmp_path


# ---------------------------------------------------------------- 遮罩 -----
def test_masked_secret_is_fixed_and_reveals_nothing():
    masked = _masked_secret(_SECRET)
    assert masked == "••••••（已儲存）"
    assert _SECRET not in masked
    # 固定遮罩不透露前後字元，連長度都看不出來
    assert masked == _masked_secret("x" * 200)


def test_masked_secret_is_unset_for_blank_values():
    assert _masked_secret("") == "（未設定）"
    assert _masked_secret("   ") == "（未設定）"
    assert _masked_secret(None) == "（未設定）"


def test_detail_text_masks_both_values():
    text = _alpaca_detail_text(_KEY, _SECRET, "config")
    assert _SECRET not in text
    assert _KEY not in text
    assert "PK•" in text or "PKAB" in text or "••••" in text
    assert "Secret" in text


def test_detail_text_gives_hint_when_unset():
    text = _alpaca_detail_text("", "", "none")
    assert "儲存" in text
    assert _SECRET not in text


# ------------------------------------------------------------ 狀態文字 -----
def test_status_text_enabled_from_config():
    assert _alpaca_status_text(_KEY, _SECRET, "config") == "已啟用（來源：使用者設定檔）"


def test_status_text_enabled_from_env():
    assert _alpaca_status_text(_KEY, _SECRET, "env") == "已啟用（來源：環境變數）"


def test_status_text_unknown_source_does_not_crash():
    assert "已啟用" in _alpaca_status_text(_KEY, _SECRET, "wat")


def test_status_text_disabled_explains_overnight_consequence():
    for source in ("none", "config", "env"):
        text = _alpaca_status_text("", "", source)
        assert text == ALPACA_DISABLED_TEXT
        assert "隔夜" in text
        assert "未啟用" in text


def test_status_text_needs_both_fields():
    assert _alpaca_status_text(_KEY, "", "config") == ALPACA_DISABLED_TEXT
    assert _alpaca_status_text("", _SECRET, "config") == ALPACA_DISABLED_TEXT


def test_env_warning_only_for_env_source():
    assert _alpaca_env_warning("env")
    assert "FA_ALPACA_KEY_ID" in _alpaca_env_warning("env")
    assert _alpaca_env_warning("config") == ""
    assert _alpaca_env_warning("none") == ""


# ------------------------------------------------------------ 輸入整理 -----
def test_inputs_require_something_to_save():
    key_id, secret, error = _alpaca_inputs("", "", None)
    assert (key_id, secret) == ("", "")
    assert error and "Key ID" in error


def test_inputs_reject_placeholder_whitespace():
    assert _alpaca_inputs("   ", "\t", ("", ""))[2]


def test_inputs_fill_from_current_when_blank():
    key_id, secret, error = _alpaca_inputs("", "", (_KEY, _SECRET))
    assert error is None
    assert (key_id, secret) == (_KEY, _SECRET)


def test_inputs_prefer_new_values():
    key_id, secret, error = _alpaca_inputs(f"  {_KEY}  ", _SECRET, ("old", "old"))
    assert error is None
    assert (key_id, secret) == (_KEY, _SECRET)


def test_inputs_mix_new_and_stored():
    key_id, secret, error = _alpaca_inputs("", "new-secret-value-123", (_KEY, _SECRET))
    assert error is None
    assert (key_id, secret) == (_KEY, "new-secret-value-123")


def test_inputs_reject_too_short_values():
    _key_id, _secret, error = _alpaca_inputs("PK123", "short", None)
    assert error is not None
    assert "Alpaca" in error


def test_inputs_never_echo_the_secret():
    _key_id, _secret, error = _alpaca_inputs(_KEY, "short", None)
    assert error is not None
    assert "short" not in error


def test_test_pair_falls_back_to_resolved_credentials():
    assert _alpaca_test_pair("", "", (_KEY, _SECRET, "env")) == (_KEY, _SECRET)


def test_test_pair_prefers_typed_values():
    assert _alpaca_test_pair("typed-key-123456", "typed-secret-123456",
                             (_KEY, _SECRET, "config")) == (
        "typed-key-123456", "typed-secret-123456")


def test_test_pair_handles_missing_resolution():
    assert _alpaca_test_pair("", "", None) == ("", "")


# ------------------------------------------------------------- scrub ------
def test_scrub_alpaca_removes_secret_entirely():
    text = f"401 for {_KEY} with secret {_SECRET}"
    cleaned = _scrub_alpaca(text, _KEY, _SECRET)
    assert _SECRET not in cleaned
    assert _KEY not in cleaned
    assert "••••••" in cleaned


def test_scrub_alpaca_keeps_unrelated_text():
    assert _scrub_alpaca("連線失敗：timeout", _KEY, _SECRET) == "連線失敗：timeout"


# -------------------------------------------------------- 連線結果文案 -----
def test_probe_message_success_and_no_bars_both_say_success():
    text = _alpaca_probe_message("", ok=True, seconds=0.5)
    assert text.startswith("連線成功")
    no_bars = _alpaca_probe_message(UNAVAILABLE_NO_BARS, ok=True, seconds=0.5)
    assert no_bars.startswith("連線成功")
    assert "沒有 BOATS 成交" in no_bars


def test_probe_message_auth_failure_is_actionable():
    text = _alpaca_probe_message(UNAVAILABLE_AUTH_FAILED, ok=False)
    assert "憑證無效" in text
    assert "401" in text


def test_probe_message_subscription_and_rate_limit():
    assert "方案" in _alpaca_probe_message(UNAVAILABLE_NOT_SUBSCRIBED, ok=False)
    assert "頻繁" in _alpaca_probe_message(UNAVAILABLE_RATE_LIMITED, ok=False)


def test_probe_message_transport_hides_the_url_blob():
    url = ("ConnectionError: HTTPConnectionPool(host='127.0.0.1', port=9): "
           "Max retries exceeded with url: /v2/stocks/AAPL/bars?feed=boats "
           "(Caused by NewConnectionError(...))")
    text = _alpaca_probe_message(UNAVAILABLE_TRANSPORT, ok=False, error=url)
    assert text == "連線失敗：無法連上 Alpaca（網路不通，或被防火牆／代理阻擋）"
    assert "/v2/stocks" not in text


def test_probe_message_names_timeouts():
    text = _alpaca_probe_message(UNAVAILABLE_TRANSPORT, ok=False,
                                 error="ReadTimeout: HTTPConnectionPool ... timed out")
    assert "timeout" in text
    assert "時限" in text


def test_probe_message_short_unknown_error_is_kept():
    text = _alpaca_probe_message("", ok=False, error="weird failure")
    assert text == "連線失敗：weird failure"


def test_probe_message_empty_reason_still_readable():
    assert "連線失敗" in _alpaca_probe_message("", ok=False)


# ------------------------------------------------------------ 連線測試 -----
def _fake_fetch(**overrides):
    def fetch(tickers, start, end, *, credentials=None, session=None,
              limit=10, timeout=10.0):
        calls = SimpleNamespace(tickers=tickers, start=start, end=end,
                                credentials=credentials, limit=limit,
                                timeout=timeout)
        result = SimpleNamespace(ok=True, unavailable_reason="", error="",
                                 calls=calls)
        for name, value in overrides.items():
            setattr(result, name, value)
        return result

    return fetch


def test_probe_returns_success_for_ok_result():
    ok, text = _probe_alpaca(_KEY, _SECRET, fetch=_fake_fetch(),
                             now=datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc))
    assert ok is True
    assert text.startswith("連線成功")


def test_probe_treats_empty_window_as_success():
    ok, text = _probe_alpaca(_KEY, _SECRET,
                             fetch=_fake_fetch(ok=False,
                                               unavailable_reason=UNAVAILABLE_NO_BARS))
    assert ok is True
    assert "沒有 BOATS 成交" in text


def test_probe_reports_auth_failure():
    ok, text = _probe_alpaca(_KEY, _SECRET,
                             fetch=_fake_fetch(ok=False,
                                               unavailable_reason=UNAVAILABLE_AUTH_FAILED))
    assert ok is False
    assert "401" in text


def test_probe_asks_for_small_window():
    seen = {}

    def fetch(tickers, start, end, **kwargs):
        seen.update(tickers=tickers, start=start, end=end, **kwargs)
        return SimpleNamespace(ok=True, unavailable_reason="", error="")

    moment = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    _probe_alpaca(_KEY, _SECRET, fetch=fetch, now=moment, timeout=3.0)
    assert seen["tickers"] == ["AAPL"]
    assert seen["end"] == moment
    assert seen["start"] == moment - ALPACA_PROBE_WINDOW
    assert seen["timeout"] == 3.0
    assert seen["credentials"].secret == _SECRET


def test_probe_naive_now_is_treated_as_utc():
    seen = {}

    def fetch(tickers, start, end, **kwargs):
        seen["end"] = end
        return SimpleNamespace(ok=True, unavailable_reason="", error="")

    _probe_alpaca(_KEY, _SECRET, fetch=fetch, now=datetime(2026, 12, 3, 12, 0))
    assert seen["end"].tzinfo is timezone.utc


def test_probe_without_credentials_never_calls_network():
    def fetch(*_args, **_kwargs):
        raise AssertionError("不該打網路")

    for key_id, secret in (("", _SECRET), (_KEY, ""), ("", "")):
        ok, text = _probe_alpaca(key_id, secret, fetch=fetch)
        assert ok is False
        assert "未設定" in text


def test_probe_swallows_exceptions_and_scrubs_them():
    def fetch(*_args, **_kwargs):
        raise RuntimeError(f"boom key={_KEY} secret={_SECRET}")

    ok, text = _probe_alpaca(_KEY, _SECRET, fetch=fetch)
    assert ok is False
    assert _SECRET not in text
    assert _KEY not in text
    assert text.startswith("連線失敗")


# ------------------------------------------------------- 存檔往返 --------
def test_save_then_resolve_returns_config(clean_env):
    path = uc.set_alpaca_credentials(_KEY, _SECRET)
    assert path == clean_env / "config.json"
    assert uc.resolve_alpaca_credentials() == (_KEY, _SECRET, "config")


def test_clear_returns_none(clean_env):
    uc.set_alpaca_credentials(_KEY, _SECRET)
    uc.clear_alpaca_credentials()
    assert uc.resolve_alpaca_credentials() == ("", "", "none")


def test_env_wins_over_config(clean_env, monkeypatch):
    uc.set_alpaca_credentials(_KEY, _SECRET)
    monkeypatch.setenv("FA_ALPACA_KEY_ID", "ENVKEY1234567890")
    monkeypatch.setenv("FA_ALPACA_SECRET", "env-secret-123456")
    assert uc.resolve_alpaca_credentials() == (
        "ENVKEY1234567890", "env-secret-123456", "env")


def test_saved_credentials_status_is_enabled(clean_env):
    uc.set_alpaca_credentials(_KEY, _SECRET)
    key_id, secret, source = uc.resolve_alpaca_credentials()
    assert _alpaca_status_text(key_id, secret, source) == "已啟用（來源：使用者設定檔）"
    assert _SECRET not in _alpaca_detail_text(key_id, secret, source)


# ------------------------------------------------- Secret 不外洩 --------
def test_secret_never_appears_in_any_display_string(clean_env):
    """把 GUI 會產生的每一種字串都湊起來，搜尋 Secret 原文。"""
    key_id, secret, source = uc.resolve_alpaca_credentials()
    pieces = [
        _masked_secret(secret),
        _alpaca_status_text(key_id, secret, source),
        _alpaca_detail_text(key_id, secret, source),
        _alpaca_env_warning(source),
        _alpaca_probe_message(UNAVAILABLE_TRANSPORT, ok=False, error=secret),
        _scrub_alpaca(f"error {secret}", key_id, secret),
    ]
    for piece in pieces:
        assert _SECRET not in piece
    # 遮罩後的 Key ID 也只有前三後四
    assert _SECRET not in sd._alpaca_detail_text(_KEY, _SECRET, "config")


def test_public_surface_lists_alpaca_helpers():
    expected = {
        "_alpaca_detail_text",
        "_alpaca_env_warning",
        "_alpaca_inputs",
        "_alpaca_probe_message",
        "_alpaca_status_text",
        "_alpaca_test_pair",
        "_masked_secret",
        "_probe_alpaca",
        "_scrub_alpaca",
    }
    assert expected <= set(sd.__all__)


def test_alpaca_constants_do_not_contain_secret():
    blob = " ".join(
        str(value) for value in vars(sd).values()
        if isinstance(value, str)
    )
    assert _SECRET not in blob


def test_config_file_mode_is_private(clean_env):
    """設定檔本身含 Secret，所以必須只有自己可讀（Windows 不支援 chmod 就跳過）。"""
    if os.name == "nt":
        pytest.skip("Windows 沒有 POSIX 檔案權限")
    path = uc.set_alpaca_credentials(_KEY, _SECRET)
    assert (path.stat().st_mode & 0o077) == 0


def test_probe_window_is_short():
    """窗口必須小到不會翻幾十頁，否則測試連線會很慢。"""
    assert timedelta(minutes=1) <= ALPACA_PROBE_WINDOW <= timedelta(hours=2)
