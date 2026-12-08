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
"""設定對話框「AI 模型」區塊的測試。

跟 ``test_settings_dialog_alpaca.py`` 一樣不建立 Tk root（這台機器的 Tcl
不穩，會踩 ``Can't find a usable init.tcl``），只測可以抽成純函式的部分：
供應商選單字串、狀態列文案、模型清單整理，以及「儲存」實際會走的那串
``user_config`` 呼叫。設定檔指向臨時目錄，不會動到使用者的真設定。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from fa.config import user_config as uc
from fa.gui import settings_dialog as sd
from fa.gui.settings_dialog import (
    _ai_status_text,
    _format_models_message,
    _list_provider_models,
    _load_llm_api,
    _model_choices,
    _pid_from_choice,
    _provider_catalog,
    _provider_choice,
)

_PROVIDERS = ("deepseek", "glm", "kimi", "qwen", "openai", "gemini")
_KEY = "sk-" + "a1b2c3d4" * 4

_ENV_KEYS = tuple(f"FA_{pid.upper()}_API_KEY" for pid in _PROVIDERS) + (
    "FA_DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY",
    "FA_CONFIG_DIR",
)


@pytest.fixture()
def clean_config(monkeypatch, tmp_path: Path):
    """臨時設定目錄 + 清掉所有金鑰環境變數，避免讀到真的設定。"""
    with monkeypatch.context() as patch:
        for name in _ENV_KEYS:
            patch.delenv(name, raising=False)
        patch.setenv("FA_CONFIG_DIR", str(tmp_path))
        yield tmp_path


# ------------------------------------------------------------ 供應商清單 -----
def test_catalog_lists_all_six_providers():
    catalog = _provider_catalog()
    ids = [row[0] for row in catalog]
    for pid in _PROVIDERS:
        assert pid in ids
    for _pid, label, base_url, model in catalog:
        assert label.strip()
        assert base_url.startswith("http")
        assert model.strip()


def test_provider_choice_round_trips_through_the_combobox():
    for row in _provider_catalog():
        choice = _provider_choice(row)
        assert row[0] in choice and row[1] in choice
        assert _pid_from_choice(choice) == row[0]


def test_pid_from_choice_accepts_bare_id_and_rejects_noise():
    assert _pid_from_choice("glm") == "glm"
    assert _pid_from_choice("   ") is None
    assert _pid_from_choice(None) is None
    assert _pid_from_choice("不存在的供應商") is None


def test_preset_row_falls_back_when_id_is_unknown():
    row = sd._preset_row("no-such-provider")
    assert row == _provider_catalog()[0]


# ---------------------------------------------------------------- 狀態列 -----
def test_status_text_for_active_provider():
    text = _ai_status_text("Kimi", "sk-••••abcd", "config")
    assert text.startswith("目前使用：Kimi")
    assert "使用者設定" in text
    assert "sk-••••abcd" in text


def test_status_text_when_browsing_another_provider():
    text = _ai_status_text("Kimi", "（未設定）", "none", "DeepSeek")
    assert "目前使用：DeepSeek" in text
    assert "本頁：Kimi" in text
    assert "（未設定）" in text


def test_status_text_does_not_repeat_same_provider():
    text = _ai_status_text("GLM", "abc••••wxyz", "env", "GLM")
    assert text.count("目前使用") == 1


# ---------------------------------------------------------------- 模型清單 -----
def test_model_choices_handles_dicts_strings_and_duplicates():
    models = [{"id": "a"}, "b", {"name": "c"}, {"id": "a"}, "", None]
    assert _model_choices(models) == ["a", "b", "c"]


def test_model_choices_respects_limit():
    models = [f"m{i}" for i in range(100)]
    assert len(_model_choices(models, limit=5)) == 5


def test_format_models_message_counts_models():
    text = _format_models_message([{"id": "a"}, {"id": "b"}], 0.5)
    assert text == "連線成功 · 0.50s · 2 個模型"


def test_format_models_message_handles_empty_result():
    assert _format_models_message([], 0.0) == "連線成功 · 0.00s · 0 個模型"


# ------------------------------------------------------------ 設定 API -----
def test_llm_api_is_present():
    api = _load_llm_api()
    if api is None:
        pytest.skip("多供應商設定 API 尚未合併到這個工作區")
    for name in sd._LLM_API_NAMES:
        assert callable(api[name])


def test_list_provider_models_rejects_unknown_provider():
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")
    with pytest.raises(ValueError):
        _list_provider_models("no-such-provider", _KEY)


class _FakeClient:
    """假 client：只記下被傳入的金鑰，回一份模型清單。"""

    def __init__(self, models):
        self.models = models
        self.calls = []

    def list_models(self, api_key=None):
        self.calls.append(api_key)
        return self.models


def test_list_provider_models_uses_shared_client(monkeypatch):
    """有 fa.llm.get_client 時就走它，而且把使用者輸入的金鑰傳下去。"""
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")
    client = _FakeClient([{"id": "glm-4.5"}, "glm-4.5-air"])
    monkeypatch.setattr(sd, "_GET_CLIENT", lambda pid: client)

    models = _list_provider_models("glm", _KEY)

    assert client.calls == [_KEY]
    assert list(models) == [{"id": "glm-4.5"}, "glm-4.5-air"]


def test_list_provider_models_keeps_deepseek_legacy_path(monkeypatch):
    """沒有 get_client 時，DeepSeek 仍走原本的 list_models 包裝。"""
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")
    monkeypatch.setattr(sd, "_GET_CLIENT", False)
    monkeypatch.setattr(sd, "_call_list_models", lambda key: ["deepseek-chat"])

    assert list(_list_provider_models("deepseek", _KEY)) == ["deepseek-chat"]


def test_list_provider_models_says_when_provider_is_unsupported(monkeypatch):
    """其他家沒有 get_client 時講清楚「這個版本不支援」，不是假裝斷線。"""
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")
    monkeypatch.setattr(sd, "_GET_CLIENT", False)

    with pytest.raises(sd.DeepSeekError):
        _list_provider_models("kimi", _KEY)


def test_save_sequence_persists_provider_key_model_and_base_url(clean_config):
    """把「儲存」按鈕會做的那串呼叫走一遍，確認設定檔真的留下來。"""
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")

    url = "https://open.bigmodel.cn/api/paas/v4"
    uc.set_llm_provider("glm")
    uc.set_llm_api_key("glm", _KEY)
    uc.set_llm_model("glm", "glm-4.5")
    uc.set_llm_base_url("glm", url)

    settings = uc.get_llm_provider_settings("glm")
    assert settings["api_key"] == _KEY
    assert settings["model"] == "glm-4.5"
    assert settings["base_url"] == url
    assert uc.get_llm_settings()["provider"] == "glm"
    key, source = uc.resolve_llm_api_key("glm")
    assert (key, source) == (_KEY, "config")


def test_masked_key_hides_the_secret(clean_config):
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")
    uc.set_llm_api_key("deepseek", _KEY)
    masked = uc.masked_llm_key("deepseek")
    assert masked != _KEY
    assert _KEY not in masked
    assert masked.endswith(_KEY[-4:])


def test_clear_key_only_touches_one_provider(clean_config):
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")
    uc.set_llm_api_key("deepseek", _KEY)
    uc.set_llm_api_key("kimi", _KEY)
    uc.clear_llm_api_key("deepseek")
    assert uc.get_llm_provider_settings("deepseek")["api_key"] in ("", None)
    assert uc.get_llm_provider_settings("kimi")["api_key"] == _KEY


def test_empty_base_url_means_use_preset(clean_config):
    if _load_llm_api() is None:
        pytest.skip("多供應商設定 API 尚未合併")
    uc.set_llm_base_url("kimi", "https://example.invalid/v1")
    uc.set_llm_base_url("kimi", "")
    assert uc.get_llm_provider_settings("kimi")["base_url"] == ""
