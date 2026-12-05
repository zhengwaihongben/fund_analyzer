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
"""設定對話框「趨勢標注路徑」區塊的純函式測試。

這裡刻意不建立任何 Tk 視窗（這台機器的 Tcl 不穩），只驗證輸入整理、
存在性檢查與「目前生效」文案；Tk 部分留給人工驗收。
"""
from __future__ import annotations

from pathlib import Path

from fa.gui import settings_dialog
from fa.gui.settings_dialog import (
    _clean_path_inputs,
    _is_dir,
    _is_file,
    _paths_status_text,
)


def test_empty_inputs_pass():
    assert _clean_path_inputs("", "") == ("", "", None)


def test_whitespace_is_stripped(tmp_path: Path):
    workspace, python, error = _clean_path_inputs(
        f"  {tmp_path}  ", "   ")
    assert error is None
    assert workspace == str(tmp_path)
    assert python == ""


def test_existing_directory_passes(tmp_path: Path):
    workspace, python, error = _clean_path_inputs(str(tmp_path), "")
    assert (workspace, python, error) == (str(tmp_path), "", None)


def test_missing_directory_is_rejected(tmp_path: Path):
    missing = tmp_path / "no_such_trends_recogniser"
    workspace, _python, error = _clean_path_inputs(str(missing), "")
    assert error is not None
    assert "趨勢標注專案目錄不存在" in error
    assert str(missing) in error
    assert workspace == str(missing)


def test_file_cannot_be_used_as_workspace(tmp_path: Path):
    not_a_dir = tmp_path / "labeler.py"
    not_a_dir.write_text("# placeholder\n", encoding="utf-8")
    _workspace, _python, error = _clean_path_inputs(str(not_a_dir), "")
    assert error is not None
    assert "趨勢標注專案目錄不存在" in error


def test_existing_python_file_passes(tmp_path: Path):
    fake = tmp_path / "python.exe"
    fake.write_text("", encoding="utf-8")
    workspace, python, error = _clean_path_inputs(str(tmp_path), str(fake))
    assert error is None
    assert python == str(fake)


def test_missing_python_file_is_rejected(tmp_path: Path):
    missing = tmp_path / "python.exe"
    _workspace, python, error = _clean_path_inputs("", str(missing))
    assert error is not None
    assert "標注器 Python 不存在" in error
    assert str(missing) in error
    assert python == str(missing)


def test_workspace_error_wins_over_python_error(tmp_path: Path):
    missing_dir = tmp_path / "nope"
    missing_py = tmp_path / "nope.exe"
    _workspace, _python, error = _clean_path_inputs(
        str(missing_dir), str(missing_py))
    assert error is not None
    assert "趨勢標注專案目錄不存在" in error


def test_is_dir_and_is_file_helpers(tmp_path: Path):
    folder = tmp_path / "proj"
    folder.mkdir()
    file_path = tmp_path / "python.exe"
    file_path.write_text("", encoding="utf-8")

    assert _is_dir(str(folder)) is True
    assert _is_dir(str(file_path)) is False
    assert _is_file(str(file_path)) is True
    assert _is_file(str(folder)) is False
    assert _is_dir("") is False
    assert _is_file(None) is False
    assert _is_dir(str(tmp_path / "missing")) is False


def test_status_text_reports_config_source():
    text = _paths_status_text({
        "workspace": r"C:\tools\trends_recogniser",
        "python": r"C:\Python310\python.exe",
        "source": {"workspace": "config", "python": "config"},
    })
    assert "使用者設定" in text
    assert r"C:\tools\trends_recogniser" in text
    assert text.startswith("目前生效：")


def test_status_text_reports_default_source():
    text = _paths_status_text({
        "workspace": r"C:\tools\trends_recogniser",
        "python": "",
        "source": {"workspace": "default", "python": "default"},
    })
    assert "預設值" in text
    assert "使用者設定" not in text


def test_status_text_handles_missing_workspace():
    text = _paths_status_text({"workspace": "", "python": "",
                               "source": {"workspace": "default"}})
    assert "未設定" in text
    assert "預設值" in text


def test_status_text_tolerates_empty_dict():
    assert "目前生效" in _paths_status_text({})


def test_paths_api_is_optional():
    """另一支分支還沒合併時，取 API 應該得到 None 而不是丟例外。"""
    api = settings_dialog._load_paths_api()
    assert api is None or isinstance(api, tuple)
    if api is not None:
        assert len(api) == 3
        assert all(callable(fn) for fn in api)
