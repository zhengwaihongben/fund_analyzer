# -*- coding: utf-8 -*-
"""基金淨值的「大事回顧」事件偵測（純函式，不碰網路與檔案以外的 I/O）。

一個 *事件* 是連續的異常報酬區間：先以滾動標準差找出單日異常（``z`` 分數）
與三日累積異常（補「陰跌」），再把同方向、間隔不超過 ``gap_sessions`` 個
交易日的觸發日合併成一個 :class:`EventEpisode`。方向相反的觸發一律切成兩個
事件——大跌後立刻大漲是兩件事，不該被平均成「沒事」。

對外只有兩個入口：

* :func:`detect_episodes` —— 吃日期與日報酬（%），回傳事件清單；
* :func:`load_nav_series` —— 讀 ``output/<code>/<code>_daily_nav.csv``。

兩者都不會因為壞資料拋錯：資料不足、含 NaN、長度不符都回空結果。
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

from fa.utils.logging_setup import get_logger

log = get_logger(__name__)

__all__ = ["EventEpisode", "detect_episodes", "load_nav_series"]


@dataclass(frozen=True)
class EventEpisode:
    """一段被判定為「大事」的淨值區間。

    ``cum_return`` 是區間內所有交易日複合後的報酬（%），不只是觸發日；
    ``max_single`` 取方向極值（下跌事件為最負的那天）；``max_drawdown``
    是區間內累積曲線的最大回撤（%，<= 0）；``triggers`` 是實際觸發的日期。
    """

    start: date
    end: date
    direction: int        # +1 上漲, -1 下跌
    cum_return: float     # 區間累積報酬（%）
    max_single: float     # 區間內最極端的單日報酬（%），下跌事件取最負
    max_drawdown: float   # 區間內最大回撤（%），<= 0
    days: int             # 區間內交易日數
    severity: float
    triggers: tuple[date, ...]


# ---------------------------------------------------------------------------
# 統計小工具
# ---------------------------------------------------------------------------
def _std(values: Sequence[float]) -> float:
    """母體標準差（``ddof=0``）；樣本為空時回 0.0。"""
    count = len(values)
    if count <= 0:
        return 0.0
    mean = sum(values) / count
    variance = sum((value - mean) ** 2 for value in values) / count
    return math.sqrt(max(variance, 0.0))


def _compound(returns: Sequence[float]) -> float:
    """把日報酬（%）複合成區間報酬（%）。"""
    level = 1.0
    for value in returns:
        level *= 1.0 + value / 100.0
    return (level - 1.0) * 100.0


def _cumulative_curve(returns: Sequence[float]) -> list[float]:
    """由日報酬產生以 100 起算的累積曲線（沒有 NAV 時的替代）。"""
    level = 100.0
    curve: list[float] = []
    for value in returns:
        level *= 1.0 + value / 100.0
        curve.append(level)
    return curve


def _max_drawdown(curve: Sequence[float]) -> float:
    """累積曲線的最大回撤（%），必定 <= 0；曲線為空或全非正時回 0.0。"""
    peak: float | None = None
    worst = 0.0
    for value in curve:
        if not math.isfinite(value) or value <= 0:
            continue
        if peak is None or value > peak:
            peak = value
        drawdown = (value / peak - 1.0) * 100.0
        if drawdown < worst:
            worst = drawdown
    return min(0.0, worst)


def _clean_navs(navs: Sequence[float] | None, size: int) -> list[float] | None:
    """NAV 序列要能對上日報酬、全是有限正數才採用；否則回 ``None``。"""
    if navs is None:
        return None
    try:
        values = [float(value) for value in navs]
    except (TypeError, ValueError):
        return None
    if len(values) != size:
        return None
    if not all(math.isfinite(value) and value > 0 for value in values):
        return None
    return values


# ---------------------------------------------------------------------------
# 事件偵測
# ---------------------------------------------------------------------------
def detect_episodes(
    dates: Sequence[date],
    returns: Sequence[float],
    *,
    vol_window: int = 30,
    min_vol_window: int = 20,
    z_threshold: float = 2.2,
    three_day_threshold: float = 2.2,
    gap_sessions: int = 4,
    per_year: int = 20,
    total_cap: int = 30,
    min_cum_return: float = 1.5,
    navs: Sequence[float] | None = None,
) -> list[EventEpisode]:
    """找出顯著的上漲／下跌區間，依時間由舊到新回傳。

    參數
    ----
    dates, returns
        交易日與日報酬（%），長度必須一致。
    navs
        選填的 NAV 序列；給了且合法就用它算 ``max_drawdown``，否則用累積
        報酬曲線。

    回傳值已套用 ``min_cum_return`` 過濾與「每年 ``per_year`` 個、總數
    ``total_cap`` 個」的上限，並依 ``start`` 排序。資料不合法時回 ``[]``，
    不拋例外。
    """
    size = len(dates)
    if size != len(returns) or size < min_vol_window + 1:
        return []

    try:
        rets = [float(value) for value in returns]
    except (TypeError, ValueError):
        return []
    if not all(math.isfinite(value) for value in rets):
        return []

    nav_series = _clean_navs(navs, size)
    global_std = _std(rets)

    # 每個交易日的滾動 sigma；None 代表「樣本不足或 sigma<=0，不判定」。
    #
    # 視窗刻意取 ``[index - vol_window:index]``——只含之前、**排除當日**。這是
    # 刻意的設計，不是 off-by-one：sigma 是要拿來判斷「當天是否異常」的基準，
    # 若把當天算進去，異常值會自己抬高基準、把 z 分數壓小（look-ahead），
    # 越極端的日子反而越難觸發。請勿「順手修成」包含當日。
    sigmas: list[float | None] = [None] * size
    for index in range(size):
        window = rets[max(0, index - vol_window):index]
        if len(window) < min_vol_window:
            continue
        sigma = _std(window)
        if sigma > 0:
            sigmas[index] = sigma

    # 單日觸發方向（0 表示沒觸發）。
    single: list[int] = [0] * size
    for index in range(size):
        sigma = sigmas[index]
        if sigma is None:
            continue
        if abs(rets[index] / sigma) >= z_threshold and rets[index] != 0:
            single[index] = 1 if rets[index] > 0 else -1

    # 三日觸發：最近三個交易日都沒有單日觸發時，才用三日合計補陰跌。
    #
    # 兩條規則是互補的，各有目的：
    # * 已有單日觸發的區間（``single[index-2:index+1]`` 任一天非 0）直接跳過
    #   三日判定——同一段行情不重複記一次，也避免一個單日大跌被稀釋成「三日
    #   合計」後又觸發一次，讓同一個事件被計數兩次。
    # * ``total != 0`` 用來補「陰跌」：連續三天各跌一點點、每天都不到 2.2σ，
    #   合計卻很可觀的慢性下跌。排除 total 為 0 是為了不吃下「-1%、0、+1%」
    #   這種來回震盪但淨變動為零的組合——那不是趨勢。
    triggers: list[tuple[int, int]] = []
    for index in range(size):
        sigma = sigmas[index]
        if sigma is None:
            continue
        if single[index] != 0:
            triggers.append((index, single[index]))
            continue
        if index < 2 or any(single[index - 2:index + 1]):
            continue
        total = rets[index - 2] + rets[index - 1] + rets[index]
        if total != 0 and abs(total) >= three_day_threshold * sigma:
            triggers.append((index, 1 if total > 0 else -1))

    if not triggers:
        return []

    # 合併：同方向且與「當前事件最後一個觸發日」相隔 <= gap_sessions 才併入。
    groups: list[list[tuple[int, int]]] = []
    for index, direction in triggers:
        if groups:
            last_index, last_direction = groups[-1][-1]
            if last_direction == direction and index - last_index <= gap_sessions:
                groups[-1].append((index, direction))
                continue
        groups.append([(index, direction)])

    episodes: list[EventEpisode] = []
    for group in groups:
        first_index = group[0][0]
        last_index = group[-1][0]
        direction = group[0][1]
        segment = rets[first_index:last_index + 1]
        cum_return = _compound(segment)
        max_single = max(segment) if direction > 0 else min(segment)
        if nav_series is not None:
            curve = nav_series[first_index:last_index + 1]
        else:
            curve = _cumulative_curve(segment)
        drawdown = _max_drawdown(curve)
        days = last_index - first_index + 1
        # severity 是**純啟發式分數**，不是統計顯著性：
        #   |區間累積報酬| × log(1 + 交易日數) × max(0.5, 區間σ / 全期σ)
        # 三項分別代表「幅度」「持續時間」（取對數，避免長區間獨大）與「相對
        # 波動」（下限 0.5，避免太安靜的區間被過度懲罰）。它只服務於事件排序與
        # 每年／總數配額（下方 ``per_year``、``total_cap``），也會原樣寫進報告
        # 給前端當「嚴重度」欄位排序；不要拿它做顯著性檢定、換算 p 值，或跨資料
        # 集比較——換一組資料或窗口，數值就不可比。
        segment_std = _std(segment)
        if global_std > 0:
            factor = max(0.5, segment_std / global_std)
        else:
            factor = 0.5
        severity = abs(cum_return) * math.log(1 + days) * factor
        episodes.append(
            EventEpisode(
                start=dates[first_index],
                end=dates[last_index],
                direction=direction,
                cum_return=cum_return,
                max_single=max_single,
                max_drawdown=drawdown,
                days=days,
                severity=severity,
                triggers=tuple(dates[index] for index, _ in group),
            )
        )

    episodes = [
        episode for episode in episodes
        if abs(episode.cum_return) >= min_cum_return
    ]

    # 先按起始年份各留 per_year 個，再從全部保留者取 total_cap 個。
    by_year: dict[int, list[EventEpisode]] = {}
    for episode in episodes:
        by_year.setdefault(episode.start.year, []).append(episode)

    kept: list[EventEpisode] = []
    for year in sorted(by_year):
        ranked = sorted(
            by_year[year], key=lambda item: (-item.severity, item.start)
        )
        kept.extend(ranked[:max(0, per_year)])

    kept.sort(key=lambda item: (-item.severity, item.start))
    kept = kept[:max(0, total_cap)]
    kept.sort(key=lambda item: (item.start, item.end))
    return kept


# ---------------------------------------------------------------------------
# NAV 讀取
# ---------------------------------------------------------------------------
def load_nav_series(
    out_dir: Path,
    fund_code: str,
) -> tuple[list[date], list[float], list[float]] | None:
    """讀 ``<out_dir>/<code>/<code>_daily_nav.csv``。

    ``out_dir`` 可以是輸出根目錄，也可以是已經指向該檔案的代碼目錄
    （``output/<code>``）——GUI 與 smoke 腳本兩邊的慣例不同，這裡兩種都接受。

    回傳 ``(日期, NAV, 日報酬%)``；缺檔、缺欄位或任一列格式錯誤都回 ``None``。
    """
    code = str(fund_code or "").strip()
    if not code:
        return None
    base = Path(out_dir)
    name = f"{code}_daily_nav.csv"
    path = next(
        (folder / name for folder in (base / code, base) if (folder / name).is_file()),
        None,
    )
    if path is None:
        return None
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames or []
            required = ("Date", "NAV", "DailyReturn")
            if any(name not in fieldnames for name in required):
                return None

            dates: list[date] = []
            navs: list[float] = []
            returns: list[float] = []
            for row in reader:
                raw_date = str(row.get("Date") or "").strip()
                if not raw_date:
                    continue
                try:
                    parsed = date.fromisoformat(raw_date[:10])
                    nav = float(str(row.get("NAV") or "").strip())
                    daily = float(str(row.get("DailyReturn") or "").strip())
                except (TypeError, ValueError):
                    return None
                if not (math.isfinite(nav) and math.isfinite(daily)):
                    return None
                dates.append(parsed)
                navs.append(nav)
                returns.append(daily)
    except (OSError, csv.Error):
        return None

    if not dates:
        return None
    return dates, navs, returns

