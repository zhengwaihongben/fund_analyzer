# -*- coding: utf-8 -*-
"""多供應商 LLM 核心層測試（``fa.llm.*`` 與 ``user_config`` 的 llm 段）。

每個測試都：

* 把 ``FA_CONFIG_DIR`` 指到 ``tmp_path``，永遠不碰使用者真正的 ``config.json``；
* 清掉所有 ``FA_*`` / ``DEEPSEEK_API_KEY`` 環境變數，避免機器上的金鑰影響結果；
* 重置 ``fa.llm`` 的客戶端快取與 ``fa.data.deepseek`` 的模型快取。

網路一律用 ``mock.patch("fa.llm.openai_compat.requests.request")`` 攔掉；
``_sleep`` 換成假函式，退避重試不會真的等待。
"""

import json
import os
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
from unittest import mock

import pytest
import requests

import fa.llm as llm
from fa.config import user_config as uc
from fa.data import deepseek as ds
from fa.llm import base
from fa.llm.deepseek_provider import DeepSeekProvider
from fa.llm.openai_compat import OpenAICompatProvider
from fa.llm.presets import PRESETS
from fa.llm.registry import available_providers, get_preset

_GOOD_KEY = "glm-key-0123456789abcdef"
_PRESET_VALUES = {
    "deepseek": ("https://api.deepseek.com", "deepseek-flash"),
    "glm": ("https://open.bigmodel.cn/api/paas/v4", "glm-4.5"),
    "kimi": ("https://api.moonshot.ai/v1", "kimi-k2"),
    "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "openai": ("https://api.openai.com/v1", "gpt-4.1"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/",
               "gemini-2.5-pro"),
}


class _FakeResponse:
    """``requests.Response`` 的最小替身：只要 status_code / text / json()。"""

    def __init__(self, status_code, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        if text is not None:
            self.text = text
        elif payload is None:
            self.text = ""
        else:
            self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        if self._payload is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith("FA_") or name == "DEEPSEEK_API_KEY":
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FA_CONFIG_DIR", str(tmp_path))
    llm.reset_client()
    ds._reset_model_cache()
    yield tmp_path
    llm.reset_client()
    ds._reset_model_cache()


def _provider(provider_id="glm", preset=None):
    preset = preset or get_preset(provider_id)
    if provider_id != "deepseek":
        uc.set_llm_api_key(provider_id, _GOOD_KEY)
    return OpenAICompatProvider(preset)


def _chat_payload(content="哈囉", model="glm-4.5"):
    return {
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


# ---------------------------------------------------------------- registry -----

class TestRegistry:
    def test_available_providers_are_all_six(self):
        assert available_providers() == [
            "deepseek", "gemini", "glm", "kimi", "openai", "qwen"]

    def test_unknown_id_raises_value_error_listing_choices(self):
        with pytest.raises(ValueError) as ctx:
            get_preset("nope")
        message = str(ctx.value)
        assert "nope" in message
        for provider_id in _PRESET_VALUES:
            assert provider_id in message

    def test_id_is_case_and_space_insensitive(self):
        assert get_preset("  GLM ").id == "glm"

    def test_presets_have_every_required_field(self):
        for provider_id, preset in PRESETS.items():
            assert preset.id == provider_id
            assert preset.label
            assert preset.base_url.startswith("https://")
            assert preset.default_model
            assert isinstance(preset.key_env, tuple) and preset.key_env
            assert isinstance(preset.capabilities, frozenset)
            assert preset.capabilities
            assert preset.search_via in {"native-api", "chat-tool", "none"}
            assert preset.doc_url.startswith("https://")

    @pytest.mark.parametrize("provider_id,expected", sorted(_PRESET_VALUES.items()))
    def test_preset_endpoint_and_default_model(self, provider_id, expected):
        preset = PRESETS[provider_id]
        assert (preset.base_url, preset.default_model) == expected

    def test_deepseek_is_the_only_provider_with_fetch(self):
        assert PRESETS["deepseek"].capabilities >= {"search", "fetch", "thinking"}
        for provider_id in ("glm", "kimi", "qwen", "openai", "gemini"):
            assert "fetch" not in PRESETS[provider_id].capabilities

    def test_gemini_and_glm_do_not_check_sk_prefix(self):
        assert PRESETS["gemini"].key_prefix_ok is None
        assert PRESETS["glm"].key_prefix_ok is None
        assert PRESETS["deepseek"].key_prefix_ok == "sk-"


# ------------------------------------------------------------ base 容器 -----

class TestDataclasses:
    def test_search_result_to_dict_and_frozen(self):
        item = base.SearchResult(title="t", url="https://a", authority=3)
        assert item.to_dict()["url"] == "https://a"
        assert item.is_authoritative is True
        assert item.is_high_quality is False
        with pytest.raises(FrozenInstanceError):
            item.title = "x"

    def test_search_response_to_dict(self):
        response = base.SearchResponse(
            query="q", results=(base.SearchResult(url="https://a"),),
            raw={"x": 1}, provider="glm")
        data = response.to_dict()
        assert data["provider"] == "glm"
        assert data["results"][0]["url"] == "https://a"
        assert response.is_empty is False

    def test_error_hierarchy(self):
        for cls in (base.MissingApiKeyError, base.AuthError, base.RateLimitError,
                    base.UnavailableError, base.ResponseError,
                    base.UnsupportedCapability):
            assert issubclass(cls, base.LLMError)


# --------------------------------------------------- OpenAICompatProvider -----

class TestOpenAICompatChat:
    def test_parses_string_content_and_citation_shapes(self):
        payload = _chat_payload()
        payload["choices"][0]["message"]["annotations"] = [
            {"type": "url_citation",
             "url_citation": {"url": "https://a.example", "title": "A"}},
            {"type": "url_citation", "url": "https://b.example",
             "title": "B", "cited_text": "節錄"},
            {"type": "url_citation", "url_citation": {"url": "https://a.example"}},
        ]
        uc.set_llm_base_url("glm", "https://example.test/v4")
        provider = _provider()
        with mock.patch("fa.llm.openai_compat.requests.request",
                        return_value=_FakeResponse(200, payload)) as request:
            result = provider.chat([{"role": "user", "content": "hi"}],
                                   model="glm-4.5")

        assert result.text == "哈囉"
        assert result.model == "glm-4.5"
        assert result.usage["total_tokens"] == 5
        assert [c["url"] for c in result.citations] == [
            "https://a.example", "https://b.example"]
        assert result.citations[0]["title"] == "A"
        assert result.citations[1]["cited_text"] == "節錄"

        call = request.call_args
        assert call.args == ("POST", "https://example.test/v4/chat/completions")
        assert call.kwargs["headers"]["Authorization"] == f"Bearer {_GOOD_KEY}"
        body = call.kwargs["json"]
        assert body["model"] == "glm-4.5"
        assert body["temperature"] == 0.3
        assert body["max_tokens"] == 2000
        assert "thinking" not in body

    def test_parses_segmented_content(self):
        payload = {
            "choices": [{"message": {"content": [
                {"type": "text", "text": "第一段"},
                {"type": "text", "text": "第二段"},
            ]}}],
        }
        provider = _provider()
        with mock.patch("fa.llm.openai_compat.requests.request",
                        return_value=_FakeResponse(200, payload)):
            assert provider.chat([{"role": "user", "content": "hi"}],
                                 model="glm-4.5").text == "第一段第二段"

    def test_response_format_is_forwarded_verbatim(self):
        provider = _provider()
        with mock.patch("fa.llm.openai_compat.requests.request",
                        return_value=_FakeResponse(200, _chat_payload())) as request:
            provider.chat([{"role": "user", "content": "hi"}], model="glm-4.5",
                          response_format={"type": "json_object"})
        assert request.call_args.kwargs["json"]["response_format"] == {
            "type": "json_object"}

    def test_temperature_and_thinking_only_when_supported(self):
        preset = replace(get_preset("glm"), capabilities=frozenset({"search"}))
        provider = _provider(preset=preset)
        with mock.patch("fa.llm.openai_compat.requests.request",
                        return_value=_FakeResponse(200, _chat_payload())) as request:
            provider.chat([{"role": "user", "content": "hi"}], model="glm-4.5",
                          thinking={"type": "disabled"})
        body = request.call_args.kwargs["json"]
        assert "temperature" not in body
        assert "thinking" not in body

    @pytest.mark.parametrize("thinking", [
        {"type": "disabled"},
        {"thinking": {"type": "disabled"}},
    ])
    def test_thinking_is_wrapped_for_supporting_preset(self, thinking):
        uc.set_llm_api_key("deepseek", "sk-test-deepseek-123456")
        provider = OpenAICompatProvider(PRESETS["deepseek"])
        with mock.patch("fa.llm.openai_compat.requests.request",
                        return_value=_FakeResponse(200, _chat_payload())) as request:
            provider.chat([{"role": "user", "content": "hi"}],
                          model="deepseek-flash", thinking=thinking)
        assert request.call_args.kwargs["json"]["thinking"] == {"type": "disabled"}

    def test_empty_messages_rejected_before_any_request(self):
        provider = _provider()
        with mock.patch("fa.llm.openai_compat.requests.request") as request:
            with pytest.raises(ValueError):
                provider.chat([], model="glm-4.5")
        request.assert_not_called()

    def test_chat_without_key_raises_missing_key(self):
        provider = OpenAICompatProvider(get_preset("kimi"))
        with pytest.raises(base.MissingApiKeyError) as ctx:
            provider.chat([{"role": "user", "content": "hi"}], model="kimi-k2")
        assert "FA_KIMI_API_KEY" in str(ctx.value)


@contextmanager
def _patched(*responses):
    """在 ``with`` 區塊內把網路換成假回應，並把 ``_sleep`` 換成假的。

    ``responses`` 依序當成 ``requests.request`` 的回傳值（或例外實例，讓
    ``side_effect`` 拋出）；回傳 ``(provider, request, sleep)``。
    """
    provider = _provider()
    with mock.patch("fa.llm.openai_compat.requests.request",
                    side_effect=list(responses)) as request, \
            mock.patch("fa.llm.openai_compat._sleep") as sleep:
        yield provider, request, sleep


class TestOpenAICompatErrors:
    def test_401_is_auth_error_without_retry(self):
        with _patched(_FakeResponse(401, {"error": "bad"})) as (
                provider, request, sleep):
            with pytest.raises(base.AuthError):
                provider.list_models()
        assert request.call_count == 1
        sleep.assert_not_called()

    def test_403_is_auth_error(self):
        with _patched(_FakeResponse(403, text="no")) as (provider, _r, _s):
            with pytest.raises(base.AuthError):
                provider.list_models()

    def test_429_is_rate_limit_after_three_attempts(self):
        with _patched(*[_FakeResponse(429, text="slow")] * 3) as (
                provider, request, sleep):
            with pytest.raises(base.RateLimitError):
                provider.list_models()
        assert request.call_count == 3
        assert [call.args[0] for call in sleep.call_args_list] == [1.0, 2.0]

    def test_500_is_unavailable_after_retries(self):
        with _patched(*[_FakeResponse(503, text="down")] * 3) as (
                provider, request, _sleep):
            with pytest.raises(base.UnavailableError) as ctx:
                provider.list_models()
        assert request.call_count == 3
        assert "503" in str(ctx.value)

    def test_other_4xx_is_response_error(self):
        with _patched(_FakeResponse(400, text="bad schema")) as (
                provider, request, sleep):
            with pytest.raises(base.ResponseError) as ctx:
                provider.list_models()
        assert "400" in str(ctx.value)
        assert request.call_count == 1
        sleep.assert_not_called()

    def test_connection_error_is_unavailable(self):
        with _patched(*[requests.ConnectionError("boom")] * 3) as (
                provider, _request, _sleep):
            with pytest.raises(base.UnavailableError):
                provider.list_models()

    def test_invalid_json_is_response_error(self):
        with _patched(_FakeResponse(200, text="<html>")) as (
                provider, _request, _sleep):
            with pytest.raises(base.ResponseError):
                provider.list_models()

    def test_key_is_redacted_in_error_messages(self):
        leaked = '{"error": "invalid %s"}' % _GOOD_KEY
        with _patched(_FakeResponse(400, text=leaked)) as (
                provider, _request, _sleep):
            with pytest.raises(base.ResponseError) as ctx:
                provider.list_models()
        assert _GOOD_KEY not in str(ctx.value)
        assert "***" in str(ctx.value)


class TestOpenAICompatModels:
    def test_list_models_parses_and_sorts_ids(self):
        payload = {"data": [{"id": "b-model"}, {"id": " a-model "}, {"x": 1}, "junk"]}
        provider = _provider()
        with mock.patch("fa.llm.openai_compat.requests.request",
                        return_value=_FakeResponse(200, payload)) as request:
            assert provider.list_models() == ["a-model", "b-model"]
        assert request.call_args.args == ("GET", "https://open.bigmodel.cn"
                                          "/api/paas/v4/models")

    def test_resolve_model_prefers_configured_model(self):
        uc.set_llm_model("glm", "glm-4.5-air")
        provider = _provider()
        with mock.patch("fa.llm.openai_compat.requests.request") as request:
            assert provider.resolve_model(allow_network=False) == "glm-4.5-air"
        request.assert_not_called()

    def test_resolve_model_falls_back_to_preset(self):
        provider = _provider()
        assert provider.resolve_model(allow_network=False) == "glm-4.5"


class TestOpenAICompatUnsupported:
    def test_search_raises_unsupported(self):
        with pytest.raises(base.UnsupportedCapability):
            _provider().search("q")

    def test_fetch_raises_unsupported_for_non_deepseek(self):
        with pytest.raises(base.UnsupportedCapability):
            _provider().fetch("https://example.test")

    def test_supports_uses_preset_capabilities(self):
        provider = _provider()
        assert provider.supports("search") is True
        assert provider.supports("fetch") is False
        assert provider.supports("json_mode") is True


# ------------------------------------------------------ DeepSeekProvider -----

class TestDeepSeekProvider:
    def test_provider_id_and_capabilities(self):
        provider = DeepSeekProvider()
        assert provider.provider_id == "deepseek"
        assert provider.supports("search") and provider.supports("fetch")
        assert provider.supports("thinking")

    def test_chat_delegates_and_converts(self):
        ds_result = ds.ChatResult(
            text="答案", model="deepseek-flash",
            citations=({"type": "url_citation", "url": "https://a"},),
            usage={"total_tokens": 9}, raw={"choices": []})
        with mock.patch("fa.llm.deepseek_provider._ds.chat",
                        return_value=ds_result) as chat:
            result = DeepSeekProvider().chat(
                [{"role": "user", "content": "hi"}], model="deepseek-flash",
                response_format={"type": "json_object"}, thinking={"type": "x"})
        assert isinstance(result, base.ChatResult)
        assert result.text == "答案"
        assert result.citations[0]["url"] == "https://a"
        assert result.usage["total_tokens"] == 9
        assert chat.call_args.kwargs["response_format"] == {"type": "json_object"}

    def test_search_delegates_and_tags_provider(self):
        ds_response = ds.SearchResponse(
            query="q", results=(ds.SearchResult(title="t", url="https://a"),),
            raw={"results": []})
        with mock.patch("fa.llm.deepseek_provider._ds.search",
                        return_value=ds_response) as search:
            response = DeepSeekProvider().search("q", count=5, need_content=True)
        assert response.provider == "deepseek"
        assert response.results[0].title == "t"
        assert search.call_args.kwargs["count"] == 5
        assert search.call_args.kwargs["need_content"] is True

    def test_fetch_delegates(self):
        ds_response = ds.FetchResponse(url="https://a", title="T", content="C")
        with mock.patch("fa.llm.deepseek_provider._ds.fetch",
                        return_value=ds_response):
            response = DeepSeekProvider().fetch("https://a")
        assert (response.url, response.title, response.content) == (
            "https://a", "T", "C")

    def test_list_models_and_api_key_delegate(self):
        with mock.patch("fa.llm.deepseek_provider._ds.list_models",
                        return_value=["deepseek-flash"]) as models, \
                mock.patch("fa.llm.deepseek_provider._ds.api_key",
                           return_value="sk-x") as key:
            provider = DeepSeekProvider()
            assert provider.list_models() == ["deepseek-flash"]
            assert provider.api_key() == "sk-x"
        models.assert_called_once()
        key.assert_called_once()

    @pytest.mark.parametrize("ds_error,llm_error", [
        (ds.MissingApiKeyError, base.MissingApiKeyError),
        (ds.DeepSeekAuthError, base.AuthError),
        (ds.DeepSeekRateLimitError, base.RateLimitError),
        (ds.DeepSeekUnavailableError, base.UnavailableError),
        (ds.DeepSeekResponseError, base.ResponseError),
    ])
    def test_errors_are_translated(self, ds_error, llm_error):
        with mock.patch("fa.llm.deepseek_provider._ds.api_key",
                        side_effect=ds_error("壞掉了")):
            with pytest.raises(llm_error) as ctx:
                DeepSeekProvider().api_key()
        assert "壞掉了" in str(ctx.value)


# -------------------------------------------------------- get_client 等 -----

class TestGetClient:
    def test_default_provider_is_deepseek(self):
        assert llm.active_provider() == "deepseek"

    def test_get_client_picks_implementation(self):
        assert isinstance(llm.get_client(), DeepSeekProvider)
        assert isinstance(llm.get_client("deepseek"), DeepSeekProvider)
        glm = llm.get_client("glm")
        assert isinstance(glm, OpenAICompatProvider)
        assert glm.provider_id == "glm"

    def test_get_client_unknown_id_raises(self):
        with pytest.raises(ValueError):
            llm.get_client("nope")

    def test_default_client_is_cached_until_reset(self):
        first = llm.default_client()
        assert llm.default_client() is first
        llm.reset_client()
        assert llm.default_client() is not first

    def test_active_provider_follows_config(self):
        uc.set_llm_provider("qwen")
        assert llm.active_provider() == "qwen"
        assert llm.get_client().provider_id == "qwen"


# ------------------------------------------------------- 設定檔 / 金鑰 -----

class TestLLMConfigMigration:
    def test_legacy_deepseek_key_is_synthesised(self, isolated_env):
        legacy = "sk-legacy-key-1234567890"
        uc.config_path().write_text(
            json.dumps({"deepseek": {"api_key": legacy}}), encoding="utf-8")

        settings = uc.get_llm_settings()
        assert settings["provider"] == "deepseek"
        assert settings["providers"]["deepseek"]["api_key"] == legacy
        # 只讀不寫：檔案裡仍然沒有 llm 段。
        assert "llm" not in json.loads(uc.config_path().read_text(encoding="utf-8"))

    def test_empty_config_uses_default_provider(self):
        assert uc.get_llm_settings() == {"provider": "deepseek", "providers": {}}

    def test_provider_settings_default_to_empty_strings(self):
        assert uc.get_llm_provider_settings("kimi") == {
            "api_key": "", "base_url": "", "model": ""}

    def test_set_and_get_provider_settings_roundtrip(self):
        uc.set_llm_api_key("kimi", "  'sk-kimi-abcdefgh'  ")
        uc.set_llm_base_url("kimi", "https://proxy.test/v1/")
        uc.set_llm_model("kimi", "kimi-k2")
        settings = uc.get_llm_provider_settings("kimi")
        # base_url 原樣保存（結尾斜線由客戶端組 URL 時吃掉，見下一個測試）。
        assert settings == {"api_key": "sk-kimi-abcdefgh",
                            "base_url": "https://proxy.test/v1/",
                            "model": "kimi-k2"}

    def test_base_url_with_trailing_slash_does_not_double_slash(self):
        uc.set_llm_base_url("glm", "https://proxy.test/v4/")
        provider = _provider()
        with mock.patch("fa.llm.openai_compat.requests.request",
                        return_value=_FakeResponse(200, _chat_payload())) as request:
            provider.chat([{"role": "user", "content": "hi"}], model="glm-4.5")
        assert request.call_args.args[1] == "https://proxy.test/v4/chat/completions"

    def test_set_llm_provider_writes_and_rejects_unknown(self):
        uc.set_llm_provider("openai")
        assert uc.get_llm_settings()["provider"] == "openai"
        before = uc.config_path().read_text(encoding="utf-8")
        with pytest.raises(ValueError):
            uc.set_llm_provider("nope")
        assert uc.config_path().read_text(encoding="utf-8") == before

    def test_other_sections_are_preserved(self):
        uc.save({"gui": {"theme": "深色"}})
        uc.set_llm_api_key("glm", _GOOD_KEY)
        assert uc.load()["gui"] == {"theme": "深色"}

    def test_deepseek_key_mirrors_legacy_section(self):
        key = "sk-deepseek-mirror-123456"
        uc.set_llm_api_key("deepseek", key)
        cfg = uc.load()
        assert cfg["deepseek"]["api_key"] == key
        assert cfg["llm"]["providers"]["deepseek"]["api_key"] == key
        # 舊的讀取路徑（fa.data.deepseek → resolve_api_key）也看得到。
        assert uc.get_api_key() == key
        assert uc.resolve_api_key() == (key, "config")

    def test_resolve_api_key_reads_only_new_section(self):
        key = "sk-only-in-new-section-1234"
        uc.save({"llm": {"providers": {"deepseek": {"api_key": key}}}})
        assert uc.resolve_api_key() == (key, "config")

    def test_clear_removes_key_but_keeps_other_fields(self):
        uc.set_llm_api_key("glm", _GOOD_KEY)
        uc.set_llm_model("glm", "glm-4.5-air")
        uc.clear_llm_api_key("glm")
        settings = uc.get_llm_provider_settings("glm")
        assert settings["api_key"] == ""
        assert settings["model"] == "glm-4.5-air"

    def test_clear_deepseek_also_clears_legacy_key(self):
        uc.set_llm_api_key("deepseek", "sk-deepseek-clear-123456")
        uc.clear_llm_api_key("deepseek")
        cfg = uc.load()
        assert "api_key" not in cfg.get("deepseek", {})
        assert "deepseek" not in cfg.get("llm", {}).get("providers", {})

    def test_empty_model_and_base_url_delete_the_keys(self):
        uc.set_llm_model("glm", "glm-4.5-air")
        uc.set_llm_base_url("glm", "https://proxy.test/v1")
        uc.set_llm_model("glm", "")
        uc.set_llm_base_url("glm", "")
        assert uc.get_llm_settings()["providers"] == {}


class TestResolveLLMKey:
    def test_env_wins_over_config(self, monkeypatch):
        uc.set_llm_api_key("glm", _GOOD_KEY)
        monkeypatch.setenv("FA_GLM_API_KEY", "  glm-from-env-123456  ")
        assert uc.resolve_llm_api_key("glm") == ("glm-from-env-123456", "env")

    def test_config_used_without_env(self):
        uc.set_llm_api_key("kimi", "sk-kimi-config-1234")
        assert uc.resolve_llm_api_key("kimi") == ("sk-kimi-config-1234", "config")

    def test_deepseek_legacy_env_is_honoured(self, monkeypatch):
        monkeypatch.delenv("FA_DEEPSEEK_API_KEY", raising=False)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-compat-env-123456")
        assert uc.resolve_llm_api_key("deepseek") == ("sk-compat-env-123456", "env")

    def test_legacy_env_only_applies_to_deepseek(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-compat-env-123456")
        assert uc.resolve_llm_api_key("glm") == (None, "none")

    def test_deepseek_legacy_config_is_honoured(self):
        uc.config_path().write_text(
            json.dumps({"deepseek": {"api_key": "sk-legacy-config-1234"}}),
            encoding="utf-8")
        assert uc.resolve_llm_api_key("deepseek") == (
            "sk-legacy-config-1234", "config")

    def test_none_when_nothing_is_set(self):
        assert uc.resolve_llm_api_key("openai") == (None, "none")

    def test_masked_key(self):
        assert uc.masked_llm_key("glm") == "（未設定）"
        uc.set_llm_api_key("glm", "glm-key-abcdefghijkl")
        masked = uc.masked_llm_key("glm")
        assert masked.startswith("glm") and masked.endswith("ijkl")
        assert "abcdefgh" not in masked


class TestValidateLLMKey:
    def test_rejects_blank(self):
        assert uc.validate_llm_api_key("glm", "   ") is not None

    def test_rejects_inner_whitespace(self):
        assert "空白" in uc.validate_llm_api_key("glm", "glm key 12345678")

    def test_rejects_too_short_and_too_long(self):
        assert uc.validate_llm_api_key("glm", "short") is not None
        assert uc.validate_llm_api_key("glm", "x" * 401) is not None

    def test_accepts_boundaries(self):
        assert uc.validate_llm_api_key("glm", "a" * 8) is None
        assert uc.validate_llm_api_key("glm", "a" * 400) is None

    def test_deepseek_requires_sk_prefix(self):
        assert uc.validate_llm_api_key(
            "deepseek", "sk-abcdefghij") is None
        assert "sk-" in uc.validate_llm_api_key("deepseek", "abcdefghij")

    def test_gemini_does_not_require_sk_prefix(self):
        assert uc.validate_llm_api_key("gemini", "AIzaSyAbcdefghij") is None
        assert uc.validate_llm_api_key("gemini", "not-sk-but-long") is None

    def test_glm_accepts_id_dot_secret_form(self):
        assert uc.validate_llm_api_key("glm", "1234567890.abcdefghij") is None

    def test_qwen_requires_sk_prefix(self):
        assert uc.validate_llm_api_key("qwen", "sk-abcdefghij") is None
        assert uc.validate_llm_api_key("qwen", "abcdefghij") is not None

    def test_unknown_provider_raises(self):
        with pytest.raises(ValueError):
            uc.validate_llm_api_key("nope", "abcdefghij")

    def test_set_rejects_invalid_key_without_writing(self):
        with pytest.raises(ValueError):
            uc.set_llm_api_key("deepseek", "not-a-key")
        assert uc.config_path().exists() is False
