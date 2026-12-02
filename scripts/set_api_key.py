# -*- coding: utf-8 -*-
"""設定 DeepSeek API key（不用開 GUI 的入口）。

用法：
    python scripts/set_api_key.py            # 印用法與目前狀態
    python scripts/set_api_key.py --set      # 互動輸入金鑰並存進使用者設定檔
    python scripts/set_api_key.py --show     # 目前金鑰（遮罩）、來源與設定檔路徑
    python scripts/set_api_key.py --test     # 用目前的 key 打 /v1/models 驗證
    python scripts/set_api_key.py --clear    # 清掉設定檔裡的金鑰

金鑰只會寫進使用者設定檔（Windows：``%APPDATA%\\FundAnalyzer\\config.json``，
其他平台：``~/.config/fund_analyzer/config.json``），不進專案目錄。實際生效
的優先序仍是環境變數（``FA_DEEPSEEK_API_KEY`` → ``DEEPSEEK_API_KEY``）
優先於設定檔，所以這裡設定完後若發現「來源」仍是環境變數，代表環境變數蓋掉
了檔案；要讓設定檔生效請先清掉那個環境變數。

這個檔案的輸出永遠不會印出完整金鑰（只印遮罩版）。
"""
from __future__ import annotations

import argparse
import getpass
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fa.config import user_config  # noqa: E402
from fa.data import deepseek  # noqa: E402


def _make_output_safe() -> None:
    """避免非 UTF-8 主控台因為遮罩字元（•）或全形字而直接拋錯。

    只放寬錯誤處理，不改主控台原本的編碼 —— 真的編不出來的字元會變成「?」，
    比整支程式 TypeError 崩掉好。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, OSError, ValueError):  # 被重導或 pytest 捕捉
            continue


def _print_status() -> None:
    """印出設定檔路徑、目前金鑰（遮罩）與來源。"""
    key, source = user_config.resolve_api_key()
    print(f"設定檔: {user_config.config_path()}")
    print(f"目前金鑰: {user_config.masked_key(key)}")
    print(f"來源: {user_config.source_label(source)}")

    hint = user_config.legacy_key_hint()
    if hint:
        print(f"偵測到舊 api_key.txt（已停用）：{hint}")
        print("  如需沿用該金鑰，請用 --set 重新輸入一次（舊檔不會被讀取）。")


def _usage() -> None:
    print("用法: python scripts/set_api_key.py [--set | --show | --test | --clear]")
    print("  --set    互動輸入金鑰並存進使用者設定檔")
    print("  --show   顯示目前金鑰（遮罩）、來源與設定檔路徑")
    print("  --test   用目前的金鑰呼叫 DeepSeek /v1/models 驗證是否可用")
    print("  --clear  清除設定檔裡的金鑰")
    print("")
    print("（不帶參數＝印出這段用法與目前狀態）")


def _ask(prompt: str) -> str:
    """讀一行金鑰。

    有終端機時走 ``getpass``（輸入不回顯）；stdin 被重導（CI、管線測試）時
    改讀一行 —— Windows 的 getpass 在沒有主控台的情況下會卡住等按鍵，這裡
    先擋掉那個情境。
    """
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass(prompt)

    print(prompt, end="", file=sys.stderr)
    line = sys.stdin.readline()
    if line == "":
        raise EOFError
    return line.rstrip("\r\n")


def _do_set() -> int:
    """兩次輸入比對後寫入設定檔；不一致或驗證失敗回 1。"""
    print("請輸入 DeepSeek API key（輸入時不會顯示，貼上後按 Enter）：")
    try:
        first = _ask("API key: ")
        second = _ask("再輸入一次確認: ")
    except (EOFError, KeyboardInterrupt):
        print("\n已取消，未做任何變更。")
        return 1

    if first != second:
        print("兩次輸入不一致，未儲存。")
        return 1

    try:
        path = user_config.set_api_key(first)
    except ValueError as exc:
        print(f"金鑰格式不正確：{exc}")
        return 1

    key, source = user_config.resolve_api_key()
    print(f"已儲存到 {path}（來源：{user_config.source_label('config')}）")
    print(f"目前生效：{user_config.masked_key(key)}（來源：{user_config.source_label(source)}）")
    if source == "env":
        print("注意：環境變數的金鑰優先於設定檔，剛才存的值暫時不會生效。")
    return 0


def _do_show() -> int:
    _print_status()
    return 0


def _do_clear() -> int:
    path = user_config.clear_api_key()
    print(f"已清除設定檔中的金鑰：{path}")

    key, source = user_config.resolve_api_key()
    if key:
        # 清掉設定檔後仍有值，代表環境變數還在。
        print(f"注意：仍偵測到金鑰（{user_config.masked_key(key)}，"
              f"來源：{user_config.source_label(source)}）。")
    else:
        print("目前沒有可用的金鑰。")
    return 0


def _do_test() -> int:
    """用目前生效的 key 打一次 /v1/models。"""
    started = time.perf_counter()
    try:
        models = deepseek.list_models()
    except deepseek.MissingApiKeyError as exc:
        print(f"{exc}")
        print("請先執行 python scripts/set_api_key.py --set 設定金鑰。")
        return 1
    except deepseek.DeepSeekAuthError:
        # 不印上游訊息：裡面可能夾帶使用者貼上的金鑰片段。
        print("金鑰無效或已停用，請確認後重新設定（--set）。")
        return 1
    except deepseek.DeepSeekError as exc:
        print(f"連線測試失敗：{exc}")
        return 1

    elapsed = time.perf_counter() - started
    print(f"連線成功（{elapsed:.2f} 秒），可用模型 {len(models)} 個：")
    for model in models:
        print(f"  - {model}")
    return 0


def main(argv: list[str] | None = None) -> int:
    _make_output_safe()

    parser = argparse.ArgumentParser(
        description="設定 DeepSeek API key（存進使用者設定檔，不進專案目錄）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--set", action="store_true", help="互動輸入金鑰並儲存")
    group.add_argument("--show", action="store_true", help="顯示目前金鑰（遮罩）與來源")
    group.add_argument("--test", action="store_true", help="呼叫 DeepSeek 驗證金鑰")
    group.add_argument("--clear", action="store_true", help="清除設定檔中的金鑰")
    args = parser.parse_args(argv)

    if args.set:
        return _do_set()
    if args.show:
        return _do_show()
    if args.test:
        return _do_test()
    if args.clear:
        return _do_clear()

    _usage()
    print("")
    _print_status()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
