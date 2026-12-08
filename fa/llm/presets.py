# -*- coding: utf-8 -*-
"""各供應商的靜態事實：端點、預設模型、金鑰環境變數與能力。

這裡只放「不會因為使用者設定而改變」的資料；使用者的金鑰與模型選擇在
:mod:`fa.config.user_config` 的 ``llm`` 段（可用 ``FA_<ID>_API_KEY`` 之類的
環境變數覆寫）。

``capabilities`` 是可選能力的字串集合，:meth:`LLMClient.supports` 直接查它：

* ``search`` —— 有原生搜尋端點（deepseek、或以 chat tool 包裝）；
* ``fetch`` —— 有原生抓正文端點（目前只有 deepseek）；
* ``thinking`` —— 請求可帶 ``thinking`` 參數（deepseek 的 reasoning 開關）；
* ``citations`` —— 回覆會帶可解析的 url_citation；
* ``citations-inline`` / ``grounding`` / ``search-no-sources`` —— 各家引用
  形式的差異標記，供上層決定要不要另外補來源；
* ``json_mode`` —— 接受 OpenAI 的 ``response_format={"type":"json_object"}``；
* ``temperature`` —— 請求可帶 ``temperature``（少數 reasoning 模型不接受）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderPreset:
    """一家供應商的靜態設定。

    ``key_prefix_ok`` 是「金鑰看起來該長怎樣」的粗略檢查；``None`` 表示不檢查
    前綴（GLM 的 ``id.secret``、Gemini 的 ``AIza...`` 都不是 ``sk-``）。
    """

    id: str
    label: str
    base_url: str
    default_model: str
    key_env: tuple[str, ...]
    key_prefix_ok: str | None
    capabilities: frozenset[str]
    search_via: str
    doc_url: str


PRESETS: dict[str, ProviderPreset] = {
    "deepseek": ProviderPreset(
        id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        default_model="deepseek-flash",
        key_env=("FA_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY"),
        key_prefix_ok="sk-",
        capabilities=frozenset({
            "search", "fetch", "thinking", "citations",
            "json_mode", "temperature",
        }),
        search_via="native-api",
        doc_url="https://api-docs.deepseek.com/",
    ),
    "glm": ProviderPreset(
        id="glm",
        label="智譜 GLM",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4.5",
        key_env=("FA_GLM_API_KEY",),
        key_prefix_ok=None,
        capabilities=frozenset({
            "search", "citations-inline", "json_mode", "temperature",
        }),
        search_via="chat-tool",
        doc_url="https://docs.bigmodel.cn/",
    ),
    "kimi": ProviderPreset(
        id="kimi",
        label="月之暗面 Kimi",
        base_url="https://api.moonshot.ai/v1",
        default_model="kimi-k2",
        key_env=("FA_KIMI_API_KEY",),
        key_prefix_ok="sk-",
        capabilities=frozenset({
            "search", "json_mode", "temperature",
        }),
        search_via="chat-tool",
        doc_url="https://platform.moonshot.ai/docs",
    ),
    "qwen": ProviderPreset(
        id="qwen",
        label="阿里雲通義千問",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        key_env=("FA_QWEN_API_KEY",),
        key_prefix_ok="sk-",
        capabilities=frozenset({
            "search", "search-no-sources", "json_mode", "temperature",
        }),
        search_via="chat-tool",
        doc_url="https://help.aliyun.com/zh/model-studio/",
    ),
    "openai": ProviderPreset(
        id="openai",
        label="OpenAI",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4.1",
        key_env=("FA_OPENAI_API_KEY",),
        key_prefix_ok="sk-",
        capabilities=frozenset({
            "search", "citations", "json_mode", "temperature",
        }),
        search_via="chat-tool",
        doc_url="https://platform.openai.com/docs",
    ),
    "gemini": ProviderPreset(
        id="gemini",
        label="Google Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        default_model="gemini-2.5-pro",
        key_env=("FA_GEMINI_API_KEY",),
        key_prefix_ok=None,
        capabilities=frozenset({
            "search", "grounding", "json_mode", "temperature",
        }),
        search_via="chat-tool",
        doc_url="https://ai.google.dev/gemini-api/docs",
    ),
}


__all__ = ["PRESETS", "ProviderPreset"]
