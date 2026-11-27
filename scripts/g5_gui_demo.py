"""G5 evidence: capture experiment charts, walk-forward and comparison tabs."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import tempfile
import time
import tkinter as tk
from pathlib import Path

from PIL import Image

from fa.application import backtesting as backtesting_service
from fa.application import experiments as experiment_service
from fa.application import reporting as reporting_service
from fa.application import strategies as strategy_service
from fa.application import validation as validation_service
from fa.backtesting.models import Weighting
from fa.data.database.repository import Repository
from fa.gui.experiment_window import ExperimentWindow
from fa.gui.run_comparison_window import RunComparisonWindow
from fa.gui.validation_window import ValidationWindow
from tests.fixtures.backtesting import build_store, make_spec

TARGET = (Path(__file__).resolve().parents[1] / "docs" / "development"
          / "g_evidence" / "G5")


def _capture_window(widget, target: Path) -> None:
    widget.update_idletasks()
    widget.update()
    hwnd = widget.winfo_id()
    parent = ctypes.windll.user32.GetParent(hwnd)

    class RECT(ctypes.Structure):
        _fields_ = [("left", wt.LONG), ("top", wt.LONG),
                    ("right", wt.LONG), ("bottom", wt.LONG)]

    rect = RECT()
    ctypes.windll.user32.GetWindowRect(parent, ctypes.byref(rect))
    w = rect.right - rect.left
    h = rect.bottom - rect.top

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
            ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
            ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0

    screen_dc = ctypes.windll.user32.GetDC(0)
    mem_dc = ctypes.windll.gdi32.CreateCompatibleDC(screen_dc)
    bits = ctypes.c_void_p()
    dib = ctypes.windll.gdi32.CreateDIBSection(
        mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    old = ctypes.windll.gdi32.SelectObject(mem_dc, dib)
    ok = ctypes.windll.user32.PrintWindow(parent, mem_dc, 2)
    raw = ctypes.string_at(bits, w * h * 4) if ok else b""
    ctypes.windll.gdi32.SelectObject(mem_dc, old)
    ctypes.windll.gdi32.DeleteObject(dib)
    ctypes.windll.gdi32.DeleteDC(mem_dc)
    ctypes.windll.user32.ReleaseDC(0, screen_dc)
    if not ok:
        raise RuntimeError("PrintWindow failed")
    Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1).save(target)


def _wait(root: tk.Tk, predicate, timeout: float = 300.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return
        time.sleep(0.05)
    raise SystemExit("timed out waiting for the GUI")


def _build_database(path: Path):
    repository = Repository(path)
    try:
        store = build_store(repository, days=200)
        fixed = make_spec(store, sessions=160, drift_threshold=0.0,
                          weighting=Weighting.FIXED,
                          target_weights={"LLY": 0.6, "0700": 0.4})
        equal = make_spec(store, sessions=160, drift_threshold=0.0,
                          weighting=Weighting.EQUAL)
    finally:
        repository.close()
    return fixed, equal


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory()
    path = Path(tmp.name) / "g5_demo.db"
    fixed, equal = _build_database(path)
    saved = strategy_service.create_strategy(fixed, "G5 demo", repository_path=path)
    version_id = saved.current_version_id
    left = backtesting_service.run_strategy(fixed, repository_path=path).run
    right_run = backtesting_service.run_strategy(equal, repository_path=path).run
    comparison = reporting_service.compare_backtest_runs(
        left.run_id, right_run.run_id, repository_path=path)

    axes = (experiment_service.ParameterAxis(
                name="drift_threshold", values=(0.0, 0.05)),
            experiment_service.ParameterAxis(
                name="rebalance_frequency", values=("weekly",)))
    experiment = experiment_service.create_experiment(
        experiment_service.ExperimentDefinition(
            name="G5 drift sweep", objective="drift 門檻與週頻率",
            base_version_id=version_id, evaluation_start=fixed.start,
            evaluation_end=fixed.end, parameter_space=axes,
            selection_metric="sharpe", max_runs=10),
        repository_path=path)
    experiment_service.preflight_experiment(experiment.experiment_id,
                                            repository_path=path)
    experiment_service.run_experiment(experiment.experiment_id,
                                      repository_path=path)

    study = validation_service.create_validation_study(
        {
            "name": "G5 walk-forward",
            "base_version_id": version_id,
            "start": fixed.start,
            "end": fixed.end,
            "parameter_space": [{"name": "drift_threshold",
                                 "values": [0.0, 0.02]}],
            "config": {"train_sessions": 60, "test_sessions": 20,
                       "step_sessions": 20, "min_train_sessions": 40,
                       "min_test_sessions": 5},
        },
        repository_path=path)
    validation_service.preflight_validation_study(study.study_id,
                                                  repository_path=path)
    validation_service.run_validation_study(study.study_id, repository_path=path)

    root = tk.Tk()
    root.withdraw()

    experiments = ExperimentWindow(root, repository_path=path)
    experiments.geometry("1280x860")
    experiments.lift()
    experiments.list_tree.selection_set(experiments.list_tree.get_children()[0])
    experiments._on_select()
    _wait(root, lambda: bool(getattr(experiments, "_results", ())))
    experiments.tabs.select(1)
    experiments.metric_var.set("sharpe")
    experiments.draw_visualisation()
    _capture_window(experiments, TARGET / "g5_experiment_visualisation.png")
    experiments.tabs.select(2)
    experiments.draw_sensitivity()
    _capture_window(experiments, TARGET / "g5_sensitivity.png")
    experiments.close()

    validation = ValidationWindow(root, repository_path=path)
    validation.geometry("1280x860")
    validation.lift()
    validation_tree = validation.tree
    validation_tree.selection_set(validation_tree.get_children()[0])
    validation._on_select()
    _wait(root, lambda: bool(getattr(validation, "_folds", ())))
    labels = [validation.notebook.tab(index, "text")
              for index in range(validation.notebook.index("end"))]
    validation.notebook.select(labels.index("Walk-Forward"))
    validation.draw_walk_forward()
    _capture_window(validation, TARGET / "g5_walk_forward.png")
    validation.close()

    compare = RunComparisonWindow(root, comparison, repository_path=path)
    compare.geometry("1180x820")
    compare.lift()
    compare.notebook.select(4)
    compare.draw_curves()
    _capture_window(compare, TARGET / "g5_curves.png")
    compare.notebook.select(5)
    _capture_window(compare, TARGET / "g5_risk.png")
    compare.close()
    root.destroy()

    results = experiment_service.experiment_results(experiment.experiment_id,
                                                    repository_path=path)
    folds = validation_service.fold_results(study.study_id, repository_path=path)
    print(f"variants {len(results)}; folds {len(folds)}; "
          f"saved {len(list(TARGET.glob('g5_*.png')))} screenshots")
    tmp.cleanup()


if __name__ == "__main__":
    main()
