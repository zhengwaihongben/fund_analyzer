# -*- coding: utf-8 -*-
"""供應商 id → :class:`ProviderPreset` 的查表。

只有這一層知道「有哪些供應商」。設定檔裡出現未知 id 時，錯誤訊息直接列出
可用 id，GUI 與 CLI 都不用另外維護一份清單。
"""

from __future__ import annotations

from fa.llm.presets import PRESETS, ProviderPreset


def available_providers() -> list[str]:
    """所有支援的供應商 id（排序後，穩定順序方便顯示）。"""
    return sorted(PRESETS)


def get_preset(provider_id: str) -> ProviderPreset:
    """回傳 ``provider_id`` 的 preset；未知 id 拋 :class:`ValueError`。"""
    key = (provider_id or "").strip().lower()
    preset = PRESETS.get(key)
    if preset is None:
        choices = "、".join(available_providers())
        raise ValueError(
            f"未知的 LLM 供應商 id：{provider_id!r}；可用 id：{choices}"
        )
    return preset


def provider_label(provider_id: str) -> str:
    """顯示用的繁中名稱；未知 id 回原字串（不拋，GUI 列表用）。"""
    preset = PRESETS.get((provider_id or "").strip().lower())
    return preset.label if preset is not None else str(provider_id)


__all__ = ["available_providers", "get_preset", "provider_label"]
