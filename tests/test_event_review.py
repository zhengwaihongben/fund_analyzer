# -*- coding: utf-8 -*-
"""事件偵測的單元測試：全部用合成的日報酬，不讀真實 NAV、不連網。"""

from __future__ import annotations

import math
from datetime import date, timedelta

import pytest

from fa.analysis.event_review import detect_episodes, load_nav_series


def _dates(count: int) -> list[date]:
    start = date(2024, 1, 1)
    return [start + timedelta(days=index) for index in range(count)]


def _flat(count: int, amplitude: float = 0.1) -> list[float]:
    """交替 ±amplitude，母體標準差剛好是 amplitude。"""
    return [
        amplitude if index % 2 == 0 else -amplitude
        for index in range(count)
    ]


def test_same_direction_triggers_merge_into_one_episode():
    returns = _flat(40) + [3.0] + _flat(3) + [3.0] + _flat(10)
    dates = _dates(len(returns))

    episodes = detect_episodes(dates, returns)

    assert len(episodes) == 1
    episode = episodes[0]
    assert episode.direction == 1
    assert episode.start == dates[40]
    assert episode.end == dates[44]
    assert episode.days == 5
    assert episode.cum_return > 6.0
    assert len(episode.triggers) == 2


def test_opposite_direction_splits_into_two_episodes():
    returns = _flat(40) + [-3.0] + [3.0] + _flat(10)
    dates = _dates(len(returns))

    episodes = detect_episodes(dates, returns)

    assert len(episodes) == 2
    assert [episode.direction for episode in episodes] == [-1, 1]
    assert episodes[0].start == dates[40]
    assert episodes[0].end == dates[40]
    assert episodes[1].start == dates[41]
    assert episodes[0].max_single < 0
    assert episodes[1].max_single > 0


def test_triggers_farther_than_gap_sessions_do_not_merge():
    returns = _flat(40) + [3.0] + _flat(7) + [3.0] + _flat(5)
    dates = _dates(len(returns))

    episodes = detect_episodes(dates, returns)

    assert len(episodes) == 2
    assert episodes[0].start == dates[40]
    assert episodes[1].start == dates[48]


def test_min_cum_return_filters_small_events():
    returns = _flat(40) + [1.0] + _flat(10)
    dates = _dates(len(returns))

    assert detect_episodes(dates, returns, min_cum_return=2.0) == []
    small = detect_episodes(dates, returns, min_cum_return=0.5)
    assert len(small) == 1
    assert small[0].cum_return == pytest.approx(1.0)


def test_per_year_and_total_caps():
    returns = _flat(40) + [2.0] + _flat(10) + [3.0] + _flat(10)
    dates = _dates(len(returns))

    per_year = detect_episodes(dates, returns, per_year=1, total_cap=8)
    assert len(per_year) == 1
    assert per_year[0].cum_return == pytest.approx(3.0)
    assert per_year[0].start == dates[51]

    total = detect_episodes(dates, returns, per_year=8, total_cap=1)
    assert len(total) == 1
    assert total[0].cum_return == pytest.approx(3.0)


def test_invalid_inputs_return_empty_list():
    returns = _flat(10)
    dates = _dates(10)
    assert detect_episodes(dates, returns) == []

    nan_returns = _flat(40) + [float("nan")] + _flat(5)
    assert detect_episodes(_dates(len(nan_returns)), nan_returns) == []

    assert detect_episodes(_dates(30), _flat(31)) == []


def test_severity_formula_and_direction():
    returns = _flat(40) + [1.0] + _flat(10)
    dates = _dates(len(returns))

    episode = detect_episodes(dates, returns, min_cum_return=0.5)[0]

    assert episode.days == 1
    assert episode.cum_return == pytest.approx(1.0)
    # 單日事件的區間標準差為 0，因子取下限 0.5。
    expected = abs(episode.cum_return) * math.log(2) * 0.5
    assert episode.severity == pytest.approx(expected)
    assert episode.severity > 0
    assert episode.max_single == pytest.approx(1.0)

    down_returns = _flat(40) + [-1.0] + _flat(10)
    down = detect_episodes(dates, down_returns, min_cum_return=0.5)[0]
    assert down.direction == -1
    assert down.max_single == pytest.approx(-1.0)
    assert down.severity == pytest.approx(
        abs(down.cum_return) * math.log(2) * 0.5
    )


def test_max_drawdown_uses_nav_curve_when_given():
    returns = _flat(40) + [-3.0, -2.0] + _flat(10)
    dates = _dates(len(returns))
    navs = [100.0] * 40 + [100.0, 90.0] + [95.0] * 10

    episode = detect_episodes(dates, returns, navs=navs)[0]

    assert episode.days == 2
    assert episode.max_drawdown == pytest.approx(-10.0)
    assert episode.max_drawdown <= 0

    without_nav = detect_episodes(dates, returns)[0]
    assert without_nav.max_drawdown <= 0


def test_load_nav_series_reads_csv(tmp_path):
    folder = tmp_path / "012553"
    folder.mkdir()
    (folder / "012553_daily_nav.csv").write_text(
        "Date,NAV,DailyReturn\n"
        "2024-06-17,0.5951,2.18\n"
        "2024-06-18,0.5949,-0.03\n"
        "2024-06-19,0.5944,-0.08\n",
        encoding="utf-8",
    )

    loaded = load_nav_series(tmp_path, "012553")

    assert loaded is not None
    dates, navs, returns = loaded
    assert dates == [date(2024, 6, 17), date(2024, 6, 18), date(2024, 6, 19)]
    assert navs == pytest.approx([0.5951, 0.5949, 0.5944])
    assert returns == pytest.approx([2.18, -0.03, -0.08])


def test_load_nav_series_returns_none_for_bad_input(tmp_path):
    assert load_nav_series(tmp_path, "999999") is None

    folder = tmp_path / "012553"
    folder.mkdir()
    bad_header = folder / "012553_daily_nav.csv"
    bad_header.write_text("Date,NAV\n2024-06-17,0.5951\n", encoding="utf-8")
    assert load_nav_series(tmp_path, "012553") is None

    bad_header.write_text(
        "Date,NAV,DailyReturn\n2024-06-17,not-a-number,1.0\n",
        encoding="utf-8",
    )
    assert load_nav_series(tmp_path, "012553") is None


def test_load_nav_series_accepts_code_directory(tmp_path):
    folder = tmp_path / "025687"
    folder.mkdir()
    (folder / "025687_daily_nav.csv").write_text(
        "Date,NAV,DailyReturn\n2025-10-14,1.0,0.0\n2025-10-17,0.9793,0.0\n",
        encoding="utf-8",
    )

    loaded = load_nav_series(folder, "025687")

    assert loaded is not None
    dates, navs, _ = loaded
    assert dates == [date(2025, 10, 14), date(2025, 10, 17)]
    assert navs == pytest.approx([1.0, 0.9793])
