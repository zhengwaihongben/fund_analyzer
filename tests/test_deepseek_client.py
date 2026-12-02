# -*- coding: utf-8 -*-
"""DeepSeek 客戶端測試：重試策略、防禦性解析、key 不外洩、金鑰來源優先序。

全部離線：``requests.request`` 被換成假的回應，重試用的 sleep 也被換掉，
所以三個 5xx／429 案例不會真的等待；金鑰來源一律導向臨時目錄（``FA_CONFIG_DIR``），
不會碰到使用者機器上真正的設定檔。
"""

import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import requests

from fa.config import user_config
from fa.data import deepseek as ds
from fa.data.deepseek import (
    DeepSeekAuthError,
    DeepSeekError,
    DeepSeekRateLimitError,
    DeepSeekResponseError,
    DeepSeekUnavailableError,
    MissingApiKeyError,
    SearchResponse,
    SearchResult,
    api_key,
    base_url,
    chat,
    fetch,
    list_models,
    request_timeout,
    resolve_model,
    search,
)

_SECRET = "sk-test-key-NEVER-LOG-123"
_BASE = "https://api.deepseek.test"
_ENV_KEYS = (
    "FA_DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY",
    "FA_CONFIG_DIR",
    "FA_DEEPSEEK_BASE_URL",
    "FA_DEEPSEEK_TIMEOUT",
    "FA_NEWS_MODEL",
)

_MODELS_PAYLOAD = {
    "object": "list",
    "data": [
        {"id": "deepseek-v4", "object": "model"},
        {"id": "deepseek-flash", "object": "model"},
    ],
}

_SEARCH_PAYLOAD = {
    "object": "list",
    "results": [
        {
            "title": "央行降準",
            "url": "https://news.example.com/a",
            "snippet": "摘要一",
            "summary": "完整摘要一",
            "content": "正文一",
            "date": "2026-12-01T08:30:00Z",
            "authority": 4,
            "rerank_score": 2.75,
            "site_name": "example 新聞",
            "site_icon": "https://news.example.com/favicon.ico",
        },
        {"title": "只有標題與網址", "url": "https://blog.example.com/b"},
        {"title": "沒有網址的結果", "snippet": "應該被跳過"},
        {"title": "網址是 null", "url": None},
        {"title": "分數是字串", "url": "https://data.example.com/c",
         "authority": "3", "rerank_score": "1.5"},
        "不是 dict 的項目",
    ],
}

_CHAT_PAYLOAD = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "model": "deepseek-flash",
    "choices": [
        {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "text",
                        "text": "第一段",
                        "annotations": [
                            {
                                "type": "url_citation",
                                "url": "https://a.example.com/1",
                                "title": "引用 A",
                                "cited_text": "原文一",
                            },
                            {
                                "type": "web_search_result_location",
                                "url": "https://b.example.com/2",
                                "title": "引用 B",
                            },
                        ],
                    },
                    {
                        "type": "text",
                        "text": "第二段",
                        "annotations": [
                            {
                                "type": "url_citation",
                                "url": "https://a.example.com/1",
                                "title": "重複的引用 A",
                            },
                            {
                                "type": "url_citation",
                                "url_citation": {
                                    "url": "https://c.example.com/3",
                                    "title": "巢狀形狀的引用 C",
                                },
                            },
                        ],
                    },
                ],
            },
        },
        {
            "index": 1,
            "message": {
                "role": "assistant",
                "content": "純文字回覆",
                "annotations": [
                    {
                        "type": "url_citation",
                        "url": "https://d.example.com/4",
                        "title": "引用 D",
                    },
                ],
            },
        },
    ],
    "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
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


class _ClientCase(unittest.TestCase):
    """共同的環境隔離：清掉所有相關環境變數，再放進測試用的值。

    另外把 ``FA_CONFIG_DIR`` 指到每個測試新開的臨時目錄，確保測試永遠不會
    讀到使用者機器上真正的設定檔（也就永遠不會用到真實金鑰）。
    """

    def setUp(self):
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config_dir = Path(self._tmp.name)
        os.environ["FA_CONFIG_DIR"] = str(self.config_dir)
        os.environ["FA_DEEPSEEK_API_KEY"] = _SECRET
        os.environ["FA_DEEPSEEK_BASE_URL"] = _BASE
        ds._reset_model_cache()

    def tearDown(self):
        ds._reset_model_cache()
        self._env.stop()

    def _clear_env_keys(self):
        """把兩個金鑰環境變數都拿掉，讓斷言只看得到設定檔。"""
        for name in ("FA_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY"):
            os.environ.pop(name, None)

    def _save_config(self, cfg):
        """寫一份設定檔到這次測試的臨時設定目錄。"""
        return user_config.save(cfg)

    def _patch_request(self, *responses, **kwargs):
        return mock.patch("fa.data.deepseek.requests.request",
                          side_effect=list(responses), **kwargs)


class ConfigTests(_ClientCase):
    def test_error_hierarchy(self):
        for cls in (MissingApiKeyError, DeepSeekAuthError, DeepSeekRateLimitError,
                    DeepSeekUnavailableError, DeepSeekResponseError):
            self.assertTrue(issubclass(cls, DeepSeekError))

    def test_missing_key_raises_with_setup_hint(self):
        for key in _ENV_KEYS[:2]:
            os.environ.pop(key, None)
        with self.assertRaises(MissingApiKeyError) as ctx:
            api_key()
        message = str(ctx.exception)
        self.assertIn("FA_DEEPSEEK_API_KEY", message)
        self.assertIn("設定方式", message)
        self.assertNotIn(_SECRET, message)

    def test_key_falls_back_to_compat_env(self):
        os.environ.pop("FA_DEEPSEEK_API_KEY", None)
        os.environ["DEEPSEEK_API_KEY"] = "  key-from-compat-env  "
        self.assertEqual(api_key(), "key-from-compat-env")

    def test_key_is_stripped(self):
        os.environ["FA_DEEPSEEK_API_KEY"] = f"  {_SECRET}\n"
        self.assertEqual(api_key(), _SECRET)

    def test_blank_key_is_treated_as_missing(self):
        os.environ["FA_DEEPSEEK_API_KEY"] = "   "
        os.environ.pop("DEEPSEEK_API_KEY", None)
        with self.assertRaises(MissingApiKeyError):
            api_key()

    def test_base_url_default_and_trailing_slash(self):
        os.environ.pop("FA_DEEPSEEK_BASE_URL", None)
        self.assertEqual(base_url(), "https://api.deepseek.com")
        os.environ["FA_DEEPSEEK_BASE_URL"] = f"{_BASE}/"
        self.assertEqual(base_url(), _BASE)

    def test_timeout_default_and_clamping(self):
        os.environ.pop("FA_DEEPSEEK_TIMEOUT", None)
        self.assertEqual(request_timeout(), 60.0)
        os.environ["FA_DEEPSEEK_TIMEOUT"] = "1"
        self.assertEqual(request_timeout(), 5.0)
        os.environ["FA_DEEPSEEK_TIMEOUT"] = "10000"
        self.assertEqual(request_timeout(), 300.0)
        os.environ["FA_DEEPSEEK_TIMEOUT"] = "abc"
        self.assertEqual(request_timeout(), 60.0)


class ConfigFileTests(_ClientCase):
    """金鑰來源優先序：環境變數 > 使用者設定檔 > 沒有。"""

    def test_env_wins_over_config_file(self):
        self._save_config({"deepseek": {"api_key": "sk-from-config-file-0000"}})
        self.assertEqual(api_key(), _SECRET)

    def test_compat_env_also_wins_over_config_file(self):
        os.environ.pop("FA_DEEPSEEK_API_KEY", None)
        os.environ["DEEPSEEK_API_KEY"] = "sk-from-compat-env-1111"
        self._save_config({"deepseek": {"api_key": "sk-from-config-file-0000"}})
        self.assertEqual(api_key(), "sk-from-compat-env-1111")

    def test_config_file_used_when_env_missing(self):
        self._clear_env_keys()
        self._save_config({"deepseek": {"api_key": "  \"sk-from-config-file-0000\"  "}})
        self.assertEqual(api_key(), "sk-from-config-file-0000")

    def test_config_key_reaches_authorization_header(self):
        self._clear_env_keys()
        self._save_config({"deepseek": {"api_key": "sk-from-config-file-0000"}})
        with self._patch_request(_FakeResponse(200, _MODELS_PAYLOAD)) as request:
            self.assertEqual(list_models(), ["deepseek-flash", "deepseek-v4"])
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer sk-from-config-file-0000")

    def test_blank_config_key_raises_missing_key(self):
        self._clear_env_keys()
        self._save_config({"deepseek": {"api_key": "   "}})
        with self.assertRaises(MissingApiKeyError) as ctx:
            api_key()
        self.assertIn("設定方式", str(ctx.exception))

    def test_missing_config_file_raises_with_setup_hint(self):
        self._clear_env_keys()
        with self.assertRaises(MissingApiKeyError) as ctx:
            api_key()
        message = str(ctx.exception)
        self.assertIn("設定方式", message)
        self.assertIn("set_api_key.py", message)

    def test_broken_config_file_degrades_to_missing_key(self):
        self._clear_env_keys()
        (self.config_dir / "config.json").write_text("{壞掉的 JSON", encoding="utf-8")
        with self.assertRaises(MissingApiKeyError):
            api_key()

    def test_config_key_never_appears_in_logs(self):
        self._clear_env_keys()
        self._save_config({"deepseek": {"api_key": "sk-log-check-key-5555555555"}})
        with self.assertLogs("fa.data.deepseek", level="DEBUG") as records:
            self.assertEqual(api_key(), "sk-log-check-key-5555555555")
        self.assertTrue(records.records)
        for record in records.records:
            self.assertNotIn("sk-log-check-key-5555555555", record.getMessage())
            self.assertNotIn("sk-log-check-key-5555555555", str(record.args))


class ExplicitKeyTests(_ClientCase):
    """「測試連線」用：還沒儲存的金鑰直接帶進請求，但仍要遮罩。"""

    def test_explicit_key_is_used_and_sent_in_header(self):
        override = "sk-override-from-settings-dialog-9"
        with self._patch_request(_FakeResponse(200, _MODELS_PAYLOAD)) as request:
            self.assertEqual(list_models(api_key=override),
                             ["deepseek-flash", "deepseek-v4"])
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], f"Bearer {override}")

    def test_explicit_key_is_normalised_before_use(self):
        with self._patch_request(_FakeResponse(200, _MODELS_PAYLOAD)) as request:
            list_models(api_key="  'sk-override-abcdefghijkl'\ufeff\r\n")
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer sk-override-abcdefghijkl")

    def test_blank_explicit_key_falls_back_to_configured_key(self):
        with self._patch_request(_FakeResponse(200, _MODELS_PAYLOAD)) as request:
            list_models(api_key="   ")
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], f"Bearer {_SECRET}")

    def test_explicit_key_is_redacted_in_error_messages(self):
        override = "sk-leaky-override-abcdefghij"
        response = _FakeResponse(500, text='{"error": "sk-leaky-override-abcdefghij"}')
        with self._patch_request(response, response, response), \
                mock.patch("fa.data.deepseek._sleep"):
            with self.assertRaises(DeepSeekUnavailableError) as ctx:
                list_models(api_key=override)
        message = str(ctx.exception)
        self.assertIn("500", message)
        self.assertNotIn(override, message)


class TransportTests(_ClientCase):
    def test_401_raises_auth_error_and_does_not_retry(self):
        response = _FakeResponse(401, {"error": {"message": "invalid key"}})
        with self._patch_request(response) as request, \
                mock.patch("fa.data.deepseek._sleep") as sleep:
            with self.assertRaises(DeepSeekAuthError) as ctx:
                list_models()
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()
        self.assertNotIn(_SECRET, str(ctx.exception))
        self.assertIn("401", str(ctx.exception))

    def test_403_raises_auth_error(self):
        with self._patch_request(_FakeResponse(403, {"error": "forbidden"})):
            with self.assertRaises(DeepSeekAuthError):
                list_models()

    def test_429_is_retried_then_succeeds(self):
        responses = [
            _FakeResponse(429, {"error": "rate limited"}),
            _FakeResponse(200, _MODELS_PAYLOAD),
        ]
        with self._patch_request(*responses) as request, \
                mock.patch("fa.data.deepseek._sleep") as sleep:
            models = list_models()
        self.assertEqual(models, ["deepseek-flash", "deepseek-v4"])
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(1.0)

    def test_429_three_times_raises_rate_limit(self):
        responses = [_FakeResponse(429, {"error": "rate limited"})] * 3
        with self._patch_request(*responses) as request, \
                mock.patch("fa.data.deepseek._sleep") as sleep:
            with self.assertRaises(DeepSeekRateLimitError) as ctx:
                list_models()
        self.assertEqual(request.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1.0, 2.0])
        self.assertIn("429", str(ctx.exception))
        self.assertNotIn(_SECRET, str(ctx.exception))

    def test_500_and_502_are_retried(self):
        responses = [
            _FakeResponse(500, {"error": "boom"}),
            _FakeResponse(502, {"error": "bad gateway"}),
            _FakeResponse(200, _MODELS_PAYLOAD),
        ]
        with self._patch_request(*responses) as request, \
                mock.patch("fa.data.deepseek._sleep") as sleep:
            models = list_models()
        self.assertEqual(len(models), 2)
        self.assertEqual(request.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1.0, 2.0])

    def test_5xx_exhausted_raises_unavailable(self):
        with self._patch_request(*[_FakeResponse(503, {})] * 3), \
                mock.patch("fa.data.deepseek._sleep"):
            with self.assertRaises(DeepSeekUnavailableError):
                list_models()

    def test_connection_error_is_retried(self):
        responses = [requests.ConnectionError("連線被重設"),
                     _FakeResponse(200, _MODELS_PAYLOAD)]
        with self._patch_request(*responses) as request, \
                mock.patch("fa.data.deepseek._sleep") as sleep:
            models = list_models()
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(1.0)
        self.assertEqual(len(models), 2)

    def test_timeout_raises_unavailable_after_all_attempts(self):
        with self._patch_request(*[requests.Timeout("太慢")] * 3) as request, \
                mock.patch("fa.data.deepseek._sleep"):
            with self.assertRaises(DeepSeekUnavailableError):
                list_models()
        self.assertEqual(request.call_count, 3)

    def test_malformed_json_raises_response_error_without_retry(self):
        response = _FakeResponse(200, text="<html>不是 JSON</html>")
        with self._patch_request(response) as request, \
                mock.patch("fa.data.deepseek._sleep") as sleep:
            with self.assertRaises(DeepSeekResponseError):
                list_models()
        self.assertEqual(request.call_count, 1)
        sleep.assert_not_called()

    def test_other_4xx_includes_truncated_body(self):
        body = "x" * 2000
        response = _FakeResponse(400, text=body)
        with self._patch_request(response):
            with self.assertRaises(DeepSeekResponseError) as ctx:
                search("央行")
        message = str(ctx.exception)
        self.assertIn("400", message)
        self.assertLess(len(message), 700)
        self.assertNotIn("x" * 600, message)

    def test_key_stays_in_header_and_out_of_url_and_logs(self):
        responses = [
            _FakeResponse(429, {"error": "busy"}),
            _FakeResponse(200, _MODELS_PAYLOAD),
        ]
        with self.assertLogs("fa.data.deepseek", level="DEBUG") as captured:
            with self._patch_request(*responses) as request, \
                    mock.patch("fa.data.deepseek._sleep"):
                list_models()

        url = request.call_args.args[1]
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(url, f"{_BASE}/v1/models")
        self.assertNotIn(_SECRET, url)
        self.assertEqual(headers["Authorization"], f"Bearer {_SECRET}")
        self.assertTrue(captured.records, "應該留下除錯日誌")
        for record in captured.records:
            self.assertNotIn(_SECRET, record.getMessage())
            self.assertNotIn(_SECRET, str(record.args))


class SearchTests(_ClientCase):
    def test_parses_realistic_response_and_skips_unusable_entries(self):
        with self._patch_request(_FakeResponse(200, _SEARCH_PAYLOAD)):
            response = search("央行 降準")

        self.assertIsInstance(response, SearchResponse)
        self.assertFalse(response.is_empty)
        self.assertEqual(response.query, "央行 降準")
        self.assertEqual(
            [item.url for item in response.results],
            ["https://news.example.com/a",
             "https://blog.example.com/b",
             "https://data.example.com/c"],
        )

        first = response.results[0]
        self.assertEqual(first.title, "央行降準")
        self.assertEqual(first.date, "2026-12-01T08:30:00Z")
        self.assertEqual(first.authority, 4)
        self.assertAlmostEqual(first.rerank_score, 2.75)
        self.assertTrue(first.is_authoritative)
        self.assertTrue(first.is_high_quality)

        # 缺欄位時填中性值，不能爆
        sparse = response.results[1]
        self.assertEqual(sparse.snippet, "")
        self.assertEqual(sparse.summary, "")
        self.assertEqual(sparse.content, "")
        self.assertEqual(sparse.date, "")
        self.assertEqual(sparse.site_name, "")
        self.assertEqual(sparse.authority, -1)
        self.assertEqual(sparse.rerank_score, 0.0)
        self.assertFalse(sparse.is_authoritative)
        self.assertFalse(sparse.is_high_quality)

        # 字串型別的分數要轉成數字
        coerced = response.results[2]
        self.assertEqual(coerced.authority, 3)
        self.assertAlmostEqual(coerced.rerank_score, 1.5)
        self.assertTrue(coerced.is_authoritative)
        self.assertTrue(coerced.is_high_quality)

        self.assertEqual(response.raw["object"], "list")

    def test_to_dict_round_trips_through_json(self):
        with self._patch_request(_FakeResponse(200, _SEARCH_PAYLOAD)):
            result = search("央行").results[0]
        payload = result.to_dict()
        self.assertEqual(json.loads(json.dumps(payload, ensure_ascii=False)), payload)

    def test_query_validation(self):
        with self.assertRaises(ValueError) as ctx:
            search("   ")
        self.assertIn("不能為空", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            search("字" * 129)
        self.assertIn("129", str(ctx.exception))

        # 剛好 128 字元要放行，且真的打到網路
        with self._patch_request(_FakeResponse(200, {"results": []})) as request:
            search("字" * 128)
        self.assertEqual(request.call_count, 1)

    def test_count_clamped_and_flags_passed_through(self):
        with self._patch_request(_FakeResponse(200, {"results": []})) as request:
            search("央行", count=0, need_content=True, ori_question="  為什麼降準  ")
        body = request.call_args.kwargs["json"]
        self.assertEqual(body["count"], 1)
        self.assertIs(body["need_content"], True)
        self.assertEqual(body["ori_question"], "為什麼降準")
        self.assertEqual(body["query"], "央行")

        with self._patch_request(_FakeResponse(200, {"results": []})) as request:
            search("央行", count=999)
        self.assertEqual(request.call_args.kwargs["json"]["count"], 50)

        with self._patch_request(_FakeResponse(200, {"results": []})) as request:
            search("央行")
        body = request.call_args.kwargs["json"]
        self.assertEqual(body["count"], 10)
        self.assertIs(body["need_content"], False)
        self.assertNotIn("ori_question", body)

    def test_null_results_is_treated_as_empty(self):
        with self._patch_request(_FakeResponse(200, {"results": None})):
            response = search("央行")
        self.assertTrue(response.is_empty)
        self.assertEqual(response.results, ())

    def test_empty_result_dataclass(self):
        response = SearchResponse(query="x")
        self.assertTrue(response.is_empty)
        self.assertEqual(response.raw, {})
        self.assertEqual(SearchResult(url="https://a.example.com").to_dict()["site_name"], "")


class ModelTests(_ClientCase):
    def test_env_model_wins_without_network(self):
        os.environ["FA_NEWS_MODEL"] = "deepseek-env"
        with mock.patch("fa.data.deepseek.requests.request",
                        side_effect=AssertionError("不該打網路")):
            self.assertEqual(resolve_model("deepseek-preferred"), "deepseek-env")

    def test_preferred_model_wins_without_network(self):
        with mock.patch("fa.data.deepseek.requests.request",
                        side_effect=AssertionError("不該打網路")):
            self.assertEqual(resolve_model("  deepseek-preferred  "), "deepseek-preferred")

    def test_allow_network_false_returns_default(self):
        with mock.patch("fa.data.deepseek.requests.request",
                        side_effect=AssertionError("不該打網路")):
            self.assertEqual(resolve_model(allow_network=False), "deepseek-flash")

    def test_prefers_flash_when_discovered(self):
        with self._patch_request(_FakeResponse(200, _MODELS_PAYLOAD)) as request:
            self.assertEqual(resolve_model(), "deepseek-flash")
        self.assertEqual(request.call_count, 1)

    def test_first_discovered_model_when_flash_missing(self):
        payload = {"data": [{"id": "zeta"}, {"id": "alpha"}]}
        with self._patch_request(_FakeResponse(200, payload)):
            self.assertEqual(resolve_model(), "alpha")

    def test_model_list_is_cached_across_calls(self):
        with self._patch_request(_FakeResponse(200, _MODELS_PAYLOAD)) as request:
            self.assertEqual(resolve_model(), "deepseek-flash")
            self.assertEqual(resolve_model(), "deepseek-flash")
        # 第二次 resolve_model 走模組層快取，不再打網路
        self.assertEqual(request.call_count, 1)

    def test_list_models_itself_always_hits_network(self):
        with self._patch_request(_FakeResponse(200, _MODELS_PAYLOAD),
                                 _FakeResponse(200, _MODELS_PAYLOAD)) as request:
            list_models()
            list_models()
        self.assertEqual(request.call_count, 2)

    def test_network_failure_falls_back_to_default(self):
        with self._patch_request(*[requests.ConnectionError("斷線")] * 3), \
                mock.patch("fa.data.deepseek._sleep"):
            self.assertEqual(resolve_model(), "deepseek-flash")


class ChatTests(_ClientCase):
    def test_extracts_both_citation_shapes_and_dedupes(self):
        with self._patch_request(_FakeResponse(200, _CHAT_PAYLOAD)) as request:
            result = chat([{"role": "user", "content": "今天市場怎麼了"}],
                          model="deepseek-flash")

        body = request.call_args.kwargs["json"]
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["messages"], [{"role": "user", "content": "今天市場怎麼了"}])
        self.assertEqual(body["temperature"], 0.3)
        self.assertEqual(body["max_tokens"], 2000)
        self.assertNotIn("response_format", body)

        self.assertEqual(result.text, "第一段第二段")
        self.assertEqual(result.model, "deepseek-flash")
        self.assertEqual(result.usage["total_tokens"], 19)

        urls = [item["url"] for item in result.citations]
        self.assertEqual(
            urls,
            ["https://a.example.com/1",
             "https://b.example.com/2",
             "https://c.example.com/3",
             "https://d.example.com/4"],
        )
        self.assertEqual(result.citations[0]["type"], "url_citation")
        self.assertEqual(result.citations[0]["title"], "引用 A")
        self.assertEqual(result.citations[0]["cited_text"], "原文一")
        self.assertEqual(result.citations[1]["type"], "web_search_result_location")
        self.assertNotIn("cited_text", result.citations[1])
        self.assertEqual(result.citations[2]["title"], "巢狀形狀的引用 C")

    def test_response_format_passed_through_unchanged(self):
        response_format = {"type": "json_object"}
        with self._patch_request(_FakeResponse(200, _CHAT_PAYLOAD)) as request:
            chat([{"role": "user", "content": "回傳 JSON"}],
                 model="deepseek-flash", response_format=response_format)
        body = request.call_args.kwargs["json"]
        self.assertIs(body["response_format"], response_format)
        self.assertEqual(body["response_format"], {"type": "json_object"})

    def test_plain_string_content_and_missing_choices(self):
        payload = {"model": "deepseek-flash",
                   "choices": [{"message": {"role": "assistant", "content": "純文字"}}]}
        with self._patch_request(_FakeResponse(200, payload)):
            result = chat([{"role": "user", "content": "hi"}], model="deepseek-flash")
        self.assertEqual(result.text, "純文字")
        self.assertEqual(result.citations, ())

        with self._patch_request(_FakeResponse(200, {"choices": []})):
            empty = chat([{"role": "user", "content": "hi"}], model="deepseek-flash")
        self.assertEqual(empty.text, "")
        self.assertEqual(empty.usage, {})

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            chat([], model="deepseek-flash")
        with self.assertRaises(ValueError):
            chat(["不是 dict"], model="deepseek-flash")
        with self.assertRaises(ValueError):
            chat([{"role": "user", "content": "hi"}], model="   ")


class FetchTests(_ClientCase):
    def test_parses_content_and_keeps_raw_payload(self):
        payload = {
            "url": "https://news.example.com/a",
            "title": "央行降準全文",
            "content": "正文" * 50,
        }
        with self._patch_request(_FakeResponse(200, payload)) as request:
            result = fetch("https://news.example.com/a")
        self.assertEqual(request.call_args.kwargs["json"],
                         {"url": "https://news.example.com/a"})
        self.assertEqual(result.url, "https://news.example.com/a")
        self.assertEqual(result.title, "央行降準全文")
        self.assertEqual(result.content, "正文" * 50)
        self.assertEqual(result.raw["url"], "https://news.example.com/a")

    def test_reads_nested_payload_and_tolerates_missing_fields(self):
        payload = {"data": {"title": "巢狀標題", "content": "巢狀正文"}}
        with self._patch_request(_FakeResponse(200, payload)):
            result = fetch("https://news.example.com/b")
        self.assertEqual(result.title, "巢狀標題")
        self.assertEqual(result.content, "巢狀正文")

        with self._patch_request(_FakeResponse(200, {})):
            bare = fetch("https://news.example.com/c")
        self.assertEqual(bare.title, "")
        self.assertEqual(bare.content, "")
        self.assertEqual(bare.raw, {})

    def test_rejects_non_http_url(self):
        with self.assertRaises(ValueError) as ctx:
            fetch("file:///etc/passwd")
        self.assertIn("http", str(ctx.exception))


try:  # pytest 是可選的：本檔在 unittest discover 下也要能匯入
    import pytest
except ImportError:  # pragma: no cover - 沒有 pytest 時只剩 unittest 版本
    pytest = None


if pytest is not None:
    def test_api_key_never_appears_in_caplog(caplog, monkeypatch):
        """pytest 側的 key 防漏檢查（unittest 側用 assertLogs 做同一件事）。"""
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        monkeypatch.setenv("FA_DEEPSEEK_API_KEY", _SECRET)
        monkeypatch.setenv("FA_DEEPSEEK_BASE_URL", _BASE)
        ds._reset_model_cache()
        caplog.set_level(logging.DEBUG, logger="fa.data.deepseek")

        responses = [
            _FakeResponse(429, {"error": "busy"}),
            _FakeResponse(401, {"error": "invalid key"}),
        ]
        with mock.patch("fa.data.deepseek.requests.request",
                        side_effect=responses), \
                mock.patch("fa.data.deepseek._sleep"):
            with pytest.raises(DeepSeekAuthError):
                list_models()

        assert caplog.records, "重試與認證失敗應該留下除錯日誌"
        for record in caplog.records:
            assert _SECRET not in record.getMessage()
            assert _SECRET not in str(record.args)
