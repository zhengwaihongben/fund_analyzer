# -*- coding: utf-8 -*-
"""使用者設定檔（``fa.config.user_config``）測試。

每個測試都把 ``FA_CONFIG_DIR`` 指到自己的臨時目錄，所以不會讀寫使用者機器上
真正的 ``config.json``；``os.environ`` 由 ``setUp``／``tearDown`` 完整還原。
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fa.config import user_config as uc

_ENV_KEYS = (
    "FA_DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY",
    "FA_CONFIG_DIR",
    "FA_DEEPSEEK_API_KEY_FILE",
    "FA_TREND_LABEL_WORKSPACE",
    "FA_TREND_LABEL_PYTHON",
)

_GOOD_KEY = "sk-abcdefghijklmnop1234"


class _ConfigCase(unittest.TestCase):
    """共同的隔離：暫時的設定目錄 + 乾淨的環境變數。"""

    def setUp(self):
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        for name in _ENV_KEYS:
            os.environ.pop(name, None)

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config_dir = Path(self._tmp.name)
        os.environ["FA_CONFIG_DIR"] = str(self.config_dir)

    def tearDown(self):
        # 還原 os.environ（含 FA_CONFIG_DIR 與兩個金鑰變數）。
        self._env.stop()


class ConfigLocationTests(_ConfigCase):
    def test_config_dir_follows_env_override(self):
        self.assertEqual(uc.config_dir(), self.config_dir)

    def test_config_path_is_config_json_in_that_dir(self):
        self.assertEqual(uc.config_path(), self.config_dir / "config.json")

    def test_default_dir_is_outside_the_project(self):
        os.environ.pop("FA_CONFIG_DIR", None)
        default = uc.config_dir()
        self.assertTrue(default.is_absolute())
        self.assertEqual(default.name, "FundAnalyzer" if os.name == "nt"
                         else "fund_analyzer")


class LoadSaveTests(_ConfigCase):
    def test_load_returns_empty_dict_when_file_missing(self):
        self.assertEqual(uc.load(), {})

    def test_load_returns_empty_dict_on_broken_json(self):
        uc.config_path().write_text("{這不是 JSON", encoding="utf-8")
        with self.assertLogs("fa.config.user_config", level="WARNING"):
            self.assertEqual(uc.load(), {})

    def test_load_returns_empty_dict_when_not_a_dict(self):
        uc.config_path().write_text('["a", "b"]', encoding="utf-8")
        with self.assertLogs("fa.config.user_config", level="WARNING"):
            self.assertEqual(uc.load(), {})

    def test_save_creates_missing_directories(self):
        nested = self.config_dir / "a" / "b"
        os.environ["FA_CONFIG_DIR"] = str(nested)
        path = uc.save({"deepseek": {"api_key": _GOOD_KEY}})
        self.assertTrue(path.is_file())
        self.assertEqual(path, nested / "config.json")

    def test_save_load_roundtrip(self):
        cfg = {"deepseek": {"api_key": _GOOD_KEY, "model": "deepseek-v4"},
               "gui": {"theme": "深色"}}
        uc.save(cfg)
        self.assertEqual(uc.load(), cfg)

    def test_saved_file_is_parseable_json_without_escaped_unicode(self):
        uc.save({"gui": {"theme": "深色"}})
        raw = uc.config_path().read_text(encoding="utf-8")
        self.assertEqual(json.loads(raw), {"gui": {"theme": "深色"}})
        self.assertIn("深色", raw)  # ensure_ascii=False
        self.assertNotIn("\\u", raw)

    def test_save_leaves_no_temporary_files(self):
        uc.save({"deepseek": {"api_key": _GOOD_KEY}})
        uc.save({"deepseek": {"api_key": _GOOD_KEY}, "extra": 1})
        leftovers = sorted(p.name for p in self.config_dir.iterdir())
        self.assertEqual(leftovers, ["config.json"])

    def test_save_rejects_non_dict(self):
        with self.assertRaises(TypeError):
            uc.save(["不是", "dict"])


class NormaliseTests(_ConfigCase):
    def test_strips_whitespace_including_newlines_and_full_width_space(self):
        self.assertEqual(uc.normalise_api_key("  \r\n\t" + _GOOD_KEY + "\u3000\n "),
                         _GOOD_KEY)

    def test_strips_matching_quotes(self):
        self.assertEqual(uc.normalise_api_key('"' + _GOOD_KEY + '"'), _GOOD_KEY)
        self.assertEqual(uc.normalise_api_key("'" + _GOOD_KEY + "'"), _GOOD_KEY)

    def test_only_paired_quotes_are_stripped(self):
        self.assertEqual(uc.normalise_api_key('"' + _GOOD_KEY), '"' + _GOOD_KEY)

    def test_removes_zero_width_characters(self):
        dirty = "\u200b" + _GOOD_KEY[:5] + "\u200c" + _GOOD_KEY[5:] + "\ufeff"
        self.assertEqual(uc.normalise_api_key(dirty), _GOOD_KEY)

    def test_empty_input_stays_empty(self):
        self.assertEqual(uc.normalise_api_key("   "), "")
        self.assertEqual(uc.normalise_api_key("''"), "")


class ValidateTests(_ConfigCase):
    def test_valid_key_returns_none(self):
        self.assertIsNone(uc.validate_api_key(_GOOD_KEY))

    def test_valid_key_after_normalisation_is_accepted(self):
        self.assertIsNone(uc.validate_api_key(f'  "{_GOOD_KEY}"  '))

    def test_missing_prefix_is_rejected(self):
        message = uc.validate_api_key("abcdefghijklmnop1234")
        self.assertIsInstance(message, str)
        self.assertIn("sk-", message)

    def test_too_short_is_rejected(self):
        message = uc.validate_api_key("sk-short")
        self.assertIsInstance(message, str)
        self.assertIn("20", message)

    def test_too_long_is_rejected(self):
        message = uc.validate_api_key("sk-" + "x" * 260)
        self.assertIsInstance(message, str)
        self.assertIn("200", message)

    def test_internal_whitespace_is_rejected(self):
        message = uc.validate_api_key("sk-abcdefgh ijklmnop1234")
        self.assertIsInstance(message, str)
        self.assertIn("空白", message)

    def test_messages_are_traditional_chinese(self):
        for bad in ("nope", "sk-1", "sk-" + "x" * 300):
            message = uc.validate_api_key(bad)
            self.assertIsInstance(message, str)
            self.assertIn("金鑰", message)
            self.assertNotIn(bad, message)  # 不把使用者輸入原樣回吐


class ConfigKeyTests(_ConfigCase):
    def test_get_api_key_is_none_without_config(self):
        self.assertIsNone(uc.get_api_key())

    def test_get_api_key_returns_none_for_blank_value(self):
        uc.save({"deepseek": {"api_key": "   "}})
        self.assertIsNone(uc.get_api_key())

    def test_set_then_get_returns_normalised_key(self):
        uc.set_api_key(f'  "{_GOOD_KEY}"  ')
        self.assertEqual(uc.get_api_key(), _GOOD_KEY)

    def test_set_rejects_invalid_key_without_writing(self):
        with self.assertRaises(ValueError):
            uc.set_api_key("not-a-key")
        self.assertFalse(uc.config_path().exists())

    def test_set_keeps_other_keys(self):
        uc.save({"deepseek": {"model": "deepseek-v4"}, "gui": {"theme": "深色"}})
        uc.set_api_key(_GOOD_KEY)
        saved = uc.load()
        self.assertEqual(saved["deepseek"]["api_key"], _GOOD_KEY)
        self.assertEqual(saved["deepseek"]["model"], "deepseek-v4")
        self.assertEqual(saved["gui"], {"theme": "深色"})

    def test_clear_removes_only_the_key(self):
        uc.save({"deepseek": {"api_key": _GOOD_KEY, "model": "deepseek-v4"},
                 "gui": {"theme": "深色"}})
        uc.clear_api_key()
        saved = uc.load()
        self.assertNotIn("api_key", saved["deepseek"])
        self.assertEqual(saved["deepseek"]["model"], "deepseek-v4")
        self.assertEqual(saved["gui"], {"theme": "深色"})

    def test_clear_when_absent_is_harmless(self):
        uc.clear_api_key()
        self.assertEqual(uc.load(), {})


class ResolveTests(_ConfigCase):
    def test_nothing_configured_returns_none_source(self):
        self.assertEqual(uc.resolve_api_key(), (None, "none"))

    def test_config_file_is_used_when_env_missing(self):
        uc.set_api_key(_GOOD_KEY)
        self.assertEqual(uc.resolve_api_key(), (_GOOD_KEY, "config"))

    def test_prefixed_env_wins_over_config(self):
        uc.set_api_key(_GOOD_KEY)
        os.environ["FA_DEEPSEEK_API_KEY"] = "sk-from-env-1234567890"
        self.assertEqual(uc.resolve_api_key(), ("sk-from-env-1234567890", "env"))

    def test_compat_env_alone_is_enough(self):
        os.environ["DEEPSEEK_API_KEY"] = "  sk-from-compat-env-123  "
        self.assertEqual(uc.resolve_api_key(), ("sk-from-compat-env-123", "env"))

    def test_prefixed_env_beats_compat_env(self):
        os.environ["DEEPSEEK_API_KEY"] = "sk-from-compat-env-123"
        os.environ["FA_DEEPSEEK_API_KEY"] = "sk-from-main-env-456"
        self.assertEqual(uc.resolve_api_key()[0], "sk-from-main-env-456")

    def test_blank_env_is_ignored(self):
        uc.set_api_key(_GOOD_KEY)
        os.environ["FA_DEEPSEEK_API_KEY"] = "   "
        self.assertEqual(uc.resolve_api_key(), (_GOOD_KEY, "config"))


class MaskedKeyTests(_ConfigCase):
    def test_none_and_empty_show_unset_label(self):
        self.assertEqual(uc.masked_key(None), "（未設定）")
        self.assertEqual(uc.masked_key(""), "（未設定）")

    def test_mask_keeps_three_leading_and_four_trailing_chars(self):
        self.assertEqual(uc.masked_key(_GOOD_KEY), "sk-" + "••••••" + "1234")

    def test_mask_never_contains_the_middle_of_the_key(self):
        self.assertNotIn("defghijklmnop", uc.masked_key(_GOOD_KEY))

    def test_source_labels(self):
        self.assertEqual(uc.source_label("env"), "環境變數（FA_DEEPSEEK_API_KEY）")
        self.assertEqual(uc.source_label("config"), "使用者設定檔")
        self.assertEqual(uc.source_label("none"), "未設定")


class LegacyHintTests(_ConfigCase):
    def test_hint_is_none_when_legacy_file_absent(self):
        with mock.patch.object(uc, "PROJECT_ROOT", self.config_dir):
            self.assertIsNone(uc.legacy_key_hint())

    def test_hint_returns_absolute_path_when_file_exists(self):
        legacy = self.config_dir / "api_key.txt"
        legacy.write_text("sk-legacy-NEVER-READ-123456\n", encoding="utf-8")
        with mock.patch.object(uc, "PROJECT_ROOT", self.config_dir):
            hint = uc.legacy_key_hint()
        self.assertEqual(hint, str(legacy))
        self.assertTrue(Path(hint).is_absolute())

    def test_hint_never_reads_the_file_content(self):
        legacy = self.config_dir / "api_key.txt"
        # 內容不是合法 UTF-8：真去讀（decode）就會炸，只回路徑則不受影響。
        legacy.write_bytes(b"\xff\xfe not a key \x80")
        with mock.patch.object(uc, "PROJECT_ROOT", self.config_dir):
            self.assertEqual(uc.legacy_key_hint(), str(legacy))


class TrendLabelPathTests(_ConfigCase):
    """``trend_label`` 段：使用者設定檔的 workspace / python。"""

    _WORKSPACE = "C:/a/trends_recogniser"
    _PYTHON = r"C:\a\envs\ml\python.exe"

    def _merge_defaults(self):
        from fa.config import merge_config

        return merge_config()

    def test_set_then_get_roundtrip_keeps_api_key(self):
        uc.set_api_key(_GOOD_KEY)
        path = uc.set_trend_label_paths(self._WORKSPACE, self._PYTHON)

        self.assertEqual(path, uc.config_path())
        self.assertEqual(uc.get_trend_label_paths(),
                         {"workspace": self._WORKSPACE, "python": self._PYTHON})
        saved = uc.load()
        self.assertEqual(saved["trend_label"]["workspace"], self._WORKSPACE)
        self.assertEqual(saved["trend_label"]["python"], self._PYTHON)
        self.assertEqual(saved["deepseek"]["api_key"], _GOOD_KEY)

    def test_values_are_stripped(self):
        uc.set_trend_label_paths(f"  {self._WORKSPACE}  ", f"\t{self._PYTHON}\n")
        self.assertEqual(uc.get_trend_label_paths(),
                         {"workspace": self._WORKSPACE, "python": self._PYTHON})

    def test_set_keeps_other_top_level_keys(self):
        uc.save({"gui": {"theme": "深色"}})
        uc.set_trend_label_paths(self._WORKSPACE, "")
        saved = uc.load()
        self.assertEqual(saved["gui"], {"theme": "深色"})
        self.assertNotIn("python", saved["trend_label"])

    def test_clearing_both_removes_section_but_keeps_deepseek(self):
        uc.set_api_key(_GOOD_KEY)
        uc.set_trend_label_paths(self._WORKSPACE, self._PYTHON)

        uc.set_trend_label_paths("", "")

        self.assertEqual(uc.get_trend_label_paths(),
                         {"workspace": "", "python": ""})
        self.assertNotIn("trend_label", uc.load())
        self.assertEqual(uc.load()["deepseek"]["api_key"], _GOOD_KEY)

    def test_clearing_one_key_keeps_the_other(self):
        uc.set_trend_label_paths(self._WORKSPACE, self._PYTHON)
        uc.set_trend_label_paths("", self._PYTHON)
        self.assertEqual(uc.get_trend_label_paths(),
                         {"workspace": "", "python": self._PYTHON})

    def test_get_without_config_returns_empty_strings(self):
        self.assertEqual(uc.get_trend_label_paths(),
                         {"workspace": "", "python": ""})

    def test_resolve_without_user_config_uses_defaults(self):
        defaults = self._merge_defaults()
        resolved = uc.resolve_trend_label_paths()

        self.assertEqual(resolved["workspace"], defaults["trend_label_workspace"])
        self.assertEqual(resolved["python"], defaults["trend_label_python"])
        self.assertEqual(resolved["source"],
                         {"workspace": "default", "python": "default"})
        self.assertIsInstance(resolved["workspace"], str)
        self.assertIsInstance(resolved["python"], str)

    def test_resolve_prefers_user_config_per_field(self):
        uc.set_trend_label_paths(self._WORKSPACE, "")
        defaults = self._merge_defaults()
        resolved = uc.resolve_trend_label_paths()

        self.assertEqual(resolved["workspace"], self._WORKSPACE)
        self.assertEqual(resolved["source"]["workspace"], "config")
        self.assertEqual(resolved["python"], defaults["trend_label_python"])
        self.assertEqual(resolved["source"]["python"], "default")

    def test_resolve_reports_config_for_both_when_set(self):
        uc.set_trend_label_paths(self._WORKSPACE, self._PYTHON)
        resolved = uc.resolve_trend_label_paths()
        self.assertEqual(resolved["workspace"], self._WORKSPACE)
        self.assertEqual(resolved["python"], self._PYTHON)
        self.assertEqual(resolved["source"],
                         {"workspace": "config", "python": "config"})

    def test_broken_json_is_tolerated(self):
        uc.config_path().write_text("{這不是 JSON", encoding="utf-8")
        with self.assertLogs("fa.config.user_config", level="WARNING"):
            self.assertEqual(uc.get_trend_label_paths(),
                             {"workspace": "", "python": ""})

    def test_non_object_root_is_tolerated(self):
        uc.config_path().write_text('["a"]', encoding="utf-8")
        with self.assertLogs("fa.config.user_config", level="WARNING"):
            self.assertEqual(uc.get_trend_label_paths(),
                             {"workspace": "", "python": ""})

    def test_non_object_section_is_tolerated(self):
        uc.save({"trend_label": "C:/not-a-section"})
        self.assertEqual(uc.get_trend_label_paths(),
                         {"workspace": "", "python": ""})

    def test_non_string_values_do_not_raise(self):
        uc.save({"trend_label": {"workspace": 123, "python": None}})
        self.assertEqual(uc.get_trend_label_paths(),
                         {"workspace": "123", "python": ""})

    def test_set_overwrites_bad_section_type(self):
        uc.save({"trend_label": "壞掉的段落", "deepseek": {"api_key": _GOOD_KEY}})
        uc.set_trend_label_paths(self._WORKSPACE, "")
        saved = uc.load()
        self.assertEqual(saved["trend_label"], {"workspace": self._WORKSPACE})
        self.assertEqual(saved["deepseek"]["api_key"], _GOOD_KEY)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
