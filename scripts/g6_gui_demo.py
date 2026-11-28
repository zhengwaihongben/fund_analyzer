# -*- coding: utf-8 -*-
"""G6 evidence: export a real research bundle from the GUI and verify it."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from _win_capture import capture_window, wait  # noqa: E402

from fa.application import backtesting as backtesting_service  # noqa: E402
from fa.application import experiments as experiment_service  # noqa: E402
from fa.application import research_reports  # noqa: E402
from fa.application import strategies as strategy_service  # noqa: E402
from fa.backtesting.models import Weighting  # noqa: E402
from fa.data.database.repository import Repository  # noqa: E402
from fa.gui.experiment_window import ExperimentWindow  # noqa: E402
from fa.reporting import research_bundle  # noqa: E402
from tests.fixtures.backtesting import build_store, make_spec  # noqa: E402

TARGET = ROOT / "docs" / "development" / "g_evidence" / "G6"
BUNDLES = ROOT / "output" / "research" / "bundles"


def _build(path: Path) -> str:
    repository = Repository(path)
    try:
        store = build_store(repository, days=200)
        fixed = make_spec(store, sessions=160, drift_threshold=0.0,
                          weighting=Weighting.FIXED,
                          target_weights={"LLY": 0.6, "0700": 0.4})
    finally:
        repository.close()
    version = strategy_service.create_strategy(
        fixed, "G6 demo", repository_path=path).current_version_id
    backtesting_service.run_strategy(fixed, repository_path=path)
    experiment = experiment_service.create_experiment(
        experiment_service.ExperimentDefinition(
            name="G6 bundle sweep", objective="研究包匯出",
            base_version_id=version, evaluation_start=fixed.start,
            evaluation_end=fixed.end,
            parameter_space=(experiment_service.ParameterAxis(
                name="drift_threshold", values=(0.0, 0.05)),),
            selection_metric="sharpe", max_runs=10),
        repository_path=path)
    experiment_service.preflight_experiment(experiment.experiment_id,
                                            repository_path=path)
    experiment_service.run_experiment(experiment.experiment_id,
                                      repository_path=path)
    return experiment.experiment_id


def _show_verification(root: tk.Tk, directory: Path) -> tk.Toplevel:
    manifest = research_bundle.verify_bundle(directory)
    window = tk.Toplevel(root)
    window.title("研究包驗證（示範腳本讀取 verify_bundle 結果）")
    window.geometry("860x420")
    lines = [
        "G6 沒有產品內建的驗證視窗；這個視窗由 scripts/g6_gui_demo.py 直接顯示",
        "verify_bundle() 的回傳值，用來證明 manifest 可獨立驗證。",
        "",
        f"目錄：{directory}",
        f"kind：{manifest.kind}　source_id：{manifest.source_id}",
        f"bundle_version：{manifest.bundle_version}　schema：{manifest.schema_version}",
        f"git_commit：{manifest.git_commit or '（無）'}",
        f"created_at：{manifest.created_at}",
        f"report：{manifest.report.relative_path}　{manifest.report.size} bytes",
        f"sha256：{manifest.report.sha256[:16]}…",
        f"charts：{len(manifest.charts)} 個",
    ]
    for chart in manifest.charts:
        lines.append(f"  - {chart.relative_path}　{chart.size} bytes")
    lines += [f"run_ids：{len(manifest.run_ids)} 筆",
              f"data_fingerprints：{len(manifest.data_fingerprints)} 筆",
              f"warnings：{'；'.join(manifest.warnings) or '（無）'}",
              "", "驗證結果：通過（所有檔案雜湊相符、沒有缺檔或多檔）"]
    text = tk.Text(window, wrap="word", font=("Consolas", 9))
    text.pack(fill="both", expand=True, padx=8, pady=8)
    text.insert("1.0", "\n".join(lines))
    text.configure(state="disabled")
    window.lift()
    return window


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory()
    path = Path(tmp.name) / "g6_demo.db"
    experiment_id = _build(path)

    root = tk.Tk()
    root.withdraw()
    window = ExperimentWindow(root, repository_path=path)
    window.geometry("1280x860")
    window.lift()
    window.list_tree.selection_set(experiment_id)
    window._on_select()
    wait(root, lambda: bool(getattr(window, "_results", ())))
    window.tabs.select(1)
    window.export_bundle()
    if not wait(root, lambda: "已建立研究包" in window.status_var.get(), 120):
        raise SystemExit("bundle export did not finish")
    capture_window(window, TARGET / "bundle_export.png")
    status = window.status_var.get()
    window.close()

    zip_path = Path(status.split("：", 1)[1].strip())
    directory = zip_path.with_suffix("")
    verification = _show_verification(root, directory)
    wait(root, lambda: verification.winfo_exists())
    capture_window(verification, TARGET / "bundle_verify.png")
    verification.destroy()
    root.destroy()

    sample = TARGET / "sample_bundle"
    if sample.exists():
        shutil.rmtree(sample)
    shutil.copytree(directory, sample)
    (TARGET / "bundle_manifest.json").write_text(
        (directory / "manifest.json").read_text(encoding="utf-8"),
        encoding="utf-8", newline="\n")
    manifest = json.loads((sample / "manifest.json").read_text(encoding="utf-8"))
    for leftover in (BUNDLES / zip_path.name, directory):
        if leftover.exists():
            shutil.rmtree(leftover) if leftover.is_dir() else leftover.unlink()
    print(f"status: {status}")
    print(f"charts {len(manifest['charts'])}; runs {len(manifest['run_ids'])}; "
          f"sample {sample.relative_to(ROOT)}")
    tmp.cleanup()


if __name__ == "__main__":
    main()
