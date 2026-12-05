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
"""趨勢標注背景任務：用假的 workspace 與 mock 的 subprocess 驗流程。

不開 Tk 視窗、不連網：``fetch_nav`` 與 ``subprocess.run`` 都在這裡被替換。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pandas as pd
import pytest

from fa.data import nav as nav_module
from fa.gui import trend_label as trend_label_module


class Reporter:
    """收集 job 的進度訊息（WorkerBridge 的 ProgressReporter 同型別）。"""

    def __init__(self):
        self.messages: list[str] = []

    def report(self, message):
        self.messages.append(str(message))


class FakeRun:
    """假的 subprocess.run：記錄 argv 與 kwargs，按腳本名回傳指定 rc。"""

    def __init__(self):
        self.calls: list[dict] = []
        self.returncodes: dict[str, int] = {}

    def __call__(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append({"argv": argv, "kwargs": kwargs})
        script = Path(argv[3]).name if len(argv) > 3 else ""
        rc = self.returncodes.get(script, 0)
        stdout = ("OK  data/labelled/000001.csv [000001]: 12 段, 0 error, 2 warn\n"
                  "合計 1 檔：0 error, 2 warn\n")
        stderr = "" if rc == 0 else f"{script} boom"
        return subprocess.CompletedProcess(argv, rc, stdout=stdout, stderr=stderr)

    @property
    def scripts(self) -> list[str]:
        return [Path(c["argv"][3]).name for c in self.calls]


def _make_workspace(tmp_path):
    """假 trends_recogniser：資料目錄、標注器與兩支腳本都是空檔。"""
    workspace = tmp_path / "trends_recogniser"
    for rel in ("data/non_labelled", "data/candidates", "data/labelled",
                "scripts", "tools"):
        (workspace / rel).mkdir(parents=True, exist_ok=True)
    (workspace / "tools" / "labeler.py").write_text("", encoding="utf-8")
    (workspace / "scripts" / "make_candidates.py").write_text("", encoding="utf-8")
    (workspace / "scripts" / "validate_labels.py").write_text("", encoding="utf-8")
    python = tmp_path / "fake_python.exe"
    python.write_bytes(b"")
    return workspace, python


def _settings(workspace, python) -> dict:
    return {
        "trend_label_workspace": str(workspace),
        "trend_label_python": str(python),
    }


@pytest.fixture()
def fake_nav(monkeypatch):
    """fetch_nav 換成寫出小 CSV 的假函式（job 之後要複製這個檔案）。"""

    def _fetch(fund_code, save_dir, start_date=None):
        save_dir = Path(save_dir)
        save_dir.mkdir(parents=True, exist_ok=True)
        frame = pd.DataFrame({
            "Date": ["2024-01-02", "2024-01-03"],
            "NAV": [1.0, 1.0123],
        })
        frame.to_csv(save_dir / f"{fund_code}_daily_nav.csv", index=False)
        return frame

    monkeypatch.setattr(nav_module, "fetch_nav", _fetch)
    return _fetch


@pytest.fixture()
def fake_run(monkeypatch):
    runner = FakeRun()
    monkeypatch.setattr(trend_label_module.subprocess, "run", runner)
    return runner


def test_happy_path(tmp_path, fake_nav, fake_run):
    workspace, python = _make_workspace(tmp_path)
    out_dir = tmp_path / "output"
    reporter = Reporter()

    result = trend_label_module.trend_label_job(
        reporter, "000001", out_dir, tmp_path / "fund_analyzer.db",
        _settings(workspace, python),
    )

    assert result["ok"] is True
    assert result["stage"] == "done"
    assert result["validate_rc"] == 0
    assert result["expanded_dir"] == str(workspace / "data" / "labelled")
    assert isinstance(result["elapsed"], float)

    copied = workspace / "data" / "non_labelled" / "000001_daily_nav.csv"
    assert copied.is_file()
    assert "2024-01-02" in copied.read_text(encoding="utf-8")


def test_argv_and_cwd(tmp_path, fake_nav, fake_run):
    workspace, python = _make_workspace(tmp_path)
    trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        _settings(workspace, python),
    )

    assert fake_run.scripts == [
        "make_candidates.py", "labeler.py", "validate_labels.py"]

    for call in fake_run.calls:
        argv = call["argv"]
        kwargs = call["kwargs"]
        assert argv[0] == str(python)
        assert argv[1:3] == ["-X", "utf8"]
        assert kwargs["cwd"] == str(workspace)
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        assert kwargs["text"] is True
        assert kwargs["capture_output"] is True

    candidates_kwargs = fake_run.calls[0]["kwargs"]
    assert candidates_kwargs["timeout"] == 300
    assert fake_run.calls[1]["kwargs"].get("timeout") is None
    assert fake_run.calls[1]["argv"][3:] == ["tools/labeler.py", "--fund",
                                            "000001"]


def test_workspace_missing(tmp_path, fake_nav, fake_run):
    missing = tmp_path / "no_such_workspace"
    result = trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        {"trend_label_workspace": str(missing),
         "trend_label_python": str(tmp_path / "fake.exe")},
    )

    assert result["ok"] is False
    assert result["stage"] == "workspace_missing"
    assert str(missing) in result["message"]
    assert "trend_label_workspace" in result["message"]
    assert fake_run.calls == []


def test_python_missing(tmp_path, fake_nav, fake_run):
    workspace, _python = _make_workspace(tmp_path)
    result = trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        {"trend_label_workspace": str(workspace),
         "trend_label_python": str(tmp_path / "missing.exe")},
    )

    assert result["stage"] == "python_missing"
    assert "trend_label_python" in result["message"]
    assert fake_run.calls == []


def test_no_nav(tmp_path, fake_run, monkeypatch):
    workspace, python = _make_workspace(tmp_path)
    monkeypatch.setattr(nav_module, "fetch_nav",
                        lambda fund_code, save_dir, start_date=None:
                        pd.DataFrame())

    result = trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        _settings(workspace, python),
    )

    assert result["ok"] is False
    assert result["stage"] == "no_nav"
    assert fake_run.calls == []


def test_candidates_failed_can_open(tmp_path, fake_nav, fake_run):
    workspace, python = _make_workspace(tmp_path)
    fake_run.returncodes["make_candidates.py"] = 1

    result = trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        _settings(workspace, python),
    )

    assert result["ok"] is False
    assert result["stage"] == "candidates_failed"
    assert result["can_open"] is True
    assert "boom" in result["stderr_tail"]
    assert fake_run.scripts == ["make_candidates.py"]


def test_labeler_failed_cannot_open(tmp_path, fake_nav, fake_run):
    workspace, python = _make_workspace(tmp_path)
    fake_run.returncodes["labeler.py"] = 1

    result = trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        _settings(workspace, python),
    )

    assert result["ok"] is False
    assert result["stage"] == "labeler_failed"
    assert result["can_open"] is False
    assert "boom" in result["stderr_tail"]
    assert fake_run.scripts == ["make_candidates.py", "labeler.py"]


def test_skip_candidates(tmp_path, fake_nav, fake_run):
    workspace, python = _make_workspace(tmp_path)

    result = trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        _settings(workspace, python), skip_candidates=True,
    )

    assert result["stage"] == "done"
    assert fake_run.scripts == ["labeler.py", "validate_labels.py"]


def test_existing_candidate_skips_generation(tmp_path, fake_nav, fake_run):
    workspace, python = _make_workspace(tmp_path)
    (workspace / "data" / "candidates" / "000001.csv").write_text(
        "Date,Direction\n", encoding="utf-8")

    result = trend_label_module.trend_label_job(
        Reporter(), "000001", tmp_path / "output", tmp_path / "db.sqlite",
        _settings(workspace, python),
    )

    assert result["stage"] == "done"
    assert fake_run.scripts == ["labeler.py", "validate_labels.py"]


def test_summarize_validate_parses_counts():
    stdout = (
        "OK  data/labelled/000001.csv [000001]: 12 段, 0 error, 2 warn\n"
        "合計 1 檔：0 error, 2 warn\n"
    )
    summary = trend_label_module.summarize_validate(stdout)

    assert summary["segments"] == 12
    assert summary["errors"] == 0
    assert summary["warnings"] == 2
    assert summary["ok"] is True
    assert summary["raw"] == stdout


def test_summarize_validate_flags_failure():
    summary = trend_label_module.summarize_validate(
        "FAIL data/labelled/000001.csv [000001]: 3 段, 2 error, 1 warn\n"
        "合計 1 檔：2 error, 1 warn\n")

    assert summary["segments"] == 3
    assert summary["errors"] == 2
    assert summary["warnings"] == 1
    assert summary["ok"] is False


def test_summarize_validate_empty_is_zero():
    summary = trend_label_module.summarize_validate("")
    assert summary == {"segments": 0, "errors": 0, "warnings": 0,
                       "ok": None, "raw": ""}
