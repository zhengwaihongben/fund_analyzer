"""Plotly chart builders."""

from html import escape
from pathlib import Path

from plotly.subplots import make_subplots
import pandas as pd
import plotly.graph_objects as go

from fa.config import COLOR_MAP
from fa.data.benchmark import fetch_benchmark
from fa.data.holdings import _clean_holdings, top_holdings
from fa.utils.dates import latest_quarter_label
from fa.utils.logging_setup import get_logger
from fa.utils.zh import to_traditional
from fa.viz.master import _report_label


log = get_logger(__name__)


def _title_label(fund_code: str, fund_name: str | None) -> str:
    """圖表標題用的「代碼 名稱」，已做 HTML 轉義（Plotly 標題會當 HTML 渲染）。"""
    return escape(_report_label(fund_code, fund_name))


def plot_trend(df: pd.DataFrame, fund_code: str, save_dir: Path,
               fund_name: str | None = None) -> Path:
    log.info(f"[{fund_code}] 生成淨值趨勢圖 ...")
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df["Date"], y=df["NAV"],
        mode="lines", name="Unit NAV",
        line=dict(color="#1f77b4", width=1.8),
        hovertemplate="<b>%{x|%Y-%m-%d}</b><br>NAV: %{y:.4f}<extra></extra>",
    ))
    fig.update_layout(
        title=dict(
            text=_title_label(fund_code, fund_name),
            font=dict(size=18),
        ),
        xaxis=dict(
            title="Date",
            rangeslider=dict(visible=True),
            type="date",
        ),
        yaxis=dict(
            title="Unit NAV (CNY)",
            autorange=True,
            fixedrange=False,
        ),
        hovermode="x unified",
        template="plotly_white",
        height=600,
        margin=dict(l=60, r=40, t=80, b=60),
    )
    out = save_dir / f"{fund_code}_trend.html"
    fig.write_html(out, include_plotlyjs="cdn")
    log.info(f"[{fund_code}] 趨勢圖 → {out.name}")
    return out


def _pie_label(name, code) -> str:
    """餅圖標籤：名稱 (代碼)。名稱過長截斷，代碼永遠保留。"""
    name = str(name).strip()
    code = str(code).strip()
    if not code:
        return name
    if len(name) > 8:
        name = name[:8] + "…"
    return "{0} ({1})".format(name, code)


def plot_holdings(holdings: pd.DataFrame, fund_code: str, save_dir: Path,
                  fund_name: str | None = None):
    """最新季度持倉佔比餅圖（只輸出最新一季，不保留歷史持倉）。"""
    if holdings.empty:
        return None
    log.info(f"[{fund_code}] 生成最新季度持倉餅圖 ...")

    holdings = _clean_holdings(holdings)
    if "Weight" not in holdings.columns or "QuarterLabel" not in holdings.columns:
        log.warning(f"[{fund_code}] 持倉資料欄位不足，跳過繪圖")
        return None

    latest_q = latest_quarter_label(holdings)
    latest = top_holdings(holdings, 10)[["StockCode", "Stock", "Weight"]]
    if latest.empty:
        log.warning(f"[{fund_code}] 無最新季度持倉，跳過繪圖")
        return None

    # 只保留最新季度：下游（盤後估算、報告）不再看到歷史季度
    latest_rows = holdings[holdings["QuarterLabel"].astype(str) == str(latest_q)].copy()
    clean_path = save_dir / f"{fund_code}_holdings_clean.csv"
    latest_rows.to_csv(clean_path, index=False, encoding="utf-8-sig")

    log.info(f"[{fund_code}] 最新季度 {latest_q} 前十大重倉股:")
    for i, (_, row) in enumerate(latest.iterrows(), start=1):
        log.info(f"  {i:>2}. {row['StockCode']:<10}{row['Stock']:<26}{row['Weight']:>8.2f}%")
    total = float(latest["Weight"].sum())
    rest = max(0.0, 100.0 - total)
    log.info(f"      Top 10 Total: {total:.2f}%    其他（未披露）: {rest:.2f}%")

    labels = [_pie_label(to_traditional(name), code)
              for name, code in zip(latest["Stock"], latest["StockCode"])]
    values = [float(w) for w in latest["Weight"]]
    codes = [str(code) for code in latest["StockCode"]]
    if rest > 0.01:
        labels.append("其他（未披露）")
        values.append(round(rest, 2))
        codes.append("")

    fig = go.Figure(
        go.Pie(
            labels=labels,
            values=values,
            customdata=codes,
            hole=0.45,
            sort=False,
            direction="clockwise",
            texttemplate="%{label}<br>%{value:.2f}%",
            textposition="auto",
            insidetextorientation="horizontal",
            textfont=dict(size=11),
            automargin=True,
            hovertemplate="%{label}<br>佔淨值 %{value:.2f}%<extra></extra>",
        )
    )
    fig.update_layout(
        title=(
            f"{_title_label(fund_code, fund_name)} · 最新季度持倉（{latest_q}）"
            f"<br><sup>前十大合計 {total:.2f}%，其餘 {rest:.2f}% 為未披露持倉/其他資產</sup>"
        ),
        template="plotly_white", height=620, showlegend=False,
        margin=dict(l=40, r=40, t=110, b=40),
    )
    out = save_dir / f"{fund_code}_holdings_pie.html"
    fig.write_html(out, include_plotlyjs="cdn")
    log.info(f"[{fund_code}] 持倉餅圖 → {out.name}")
    return out


def _technical_figure(df: pd.DataFrame, cfg: dict, fund_code: str,
                      fund_name: str | None = None) -> go.Figure:
    """組出 5 列技術指標圖（只回傳 Figure，寫檔由 plot_technical 負責）。"""
    windows = cfg["sma_windows"]

    # 建立 5 個子圖
    # vertical_spacing 放大到 0.055：每一列都要有自己的日期刻度列，
    # 間距若維持 0.03（約 33px）日期標籤會和下一列的 subplot 標題黏在一起。
    fig = make_subplots(
        rows=5, cols=1, 
        shared_xaxes=True, 
        vertical_spacing=0.055,
        row_heights=[0.4, 0.15, 0.15, 0.15, 0.15], # 主圖 40%，其他各 15%
        subplot_titles=(
            f"{_title_label(fund_code, fund_name)} · NAV / SMA / BOLL",
            "MACD (12, 26, 9)",
            "RSI (14) & KDJ (9,3,3, NAV proxy)",
            "NAV 方向強度 (proxy: 非標準 ADX)",
            "NAV 波動度 (proxy: 非標準 ATR)"
        )
    )

    # ================= 行 1: 主圖 =================
    fig.add_trace(go.Scatter(x=df["Date"], y=df["NAV"], mode="lines", name="NAV",
        line=dict(color=COLOR_MAP["NAV"], width=1.2),
        hovertemplate="%{x|%Y-%m-%d}<br>NAV: %{y:.4f}<extra></extra>"), row=1, col=1)

    idx_sma = []
    for w in windows:
        idx_sma.append(len(fig.data))
        key = f"SMA{w}"
        fig.add_trace(go.Scatter(x=df["Date"], y=df[key], mode="lines", name=f"SMA {w}",
            line=dict(color=COLOR_MAP[key], width=1.6),
            hovertemplate=f"%{{x|%Y-%m-%d}}<br>SMA {w}: %{{y:.4f}}<extra></extra>"), row=1, col=1)

    idx_boll_upper = len(fig.data)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["BOLL_Upper"], mode="lines", name="BOLL Upper", line=dict(color="rgba(214,39,40,0.9)", width=1.4), visible=False), row=1, col=1)
    idx_boll_lower = len(fig.data)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["BOLL_Lower"], mode="lines", name="BOLL Lower", line=dict(color="rgba(214,39,40,0.9)", width=1.4), fill="tonexty", fillcolor="rgba(214,39,40,0.10)", visible=False), row=1, col=1)
    idx_boll_mid = len(fig.data)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["BOLL_Mid"], mode="lines", name="BOLL Mid", line=dict(color="#1f77b4", width=1.8, dash="dash"), visible=False), row=1, col=1)

    # ================= 行 2: MACD =================
    colors = ['#ef5350' if val > 0 else '#26a69a' for val in df["MACD_Hist"]]
    fig.add_trace(go.Bar(x=df["Date"], y=df["MACD_Hist"], name="MACD Hist", marker_color=colors, opacity=0.7, legend="legend2"), row=2, col=1)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["MACD_DIF"], mode="lines", name="DIF", line=dict(color="#1f77b4", width=1.2), legend="legend2"), row=2, col=1)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["MACD_DEA"], mode="lines", name="DEA", line=dict(color="#ff9800", width=1.2), legend="legend2"), row=2, col=1)

    # ================= 行 3: RSI & KDJ (NAV proxy) =================
    fig.add_trace(go.Scatter(x=df["Date"], y=df["RSI"], mode="lines", name="RSI", line=dict(color="#8e44ad", width=1.4), legend="legend3"), row=3, col=1)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["KDJ_K"], mode="lines", name="KDJ K (NAV proxy)", line=dict(color="#ff9800", width=1.2), legend="legend3"), row=3, col=1)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["KDJ_D"], mode="lines", name="KDJ D (NAV proxy)", line=dict(color="#1f77b4", width=1.2), legend="legend3"), row=3, col=1)
    fig.add_hline(y=70, line_dash="dash", line_color="red", opacity=0.3, row=3, col=1)
    fig.add_hline(y=30, line_dash="dash", line_color="green", opacity=0.3, row=3, col=1)

    # ================= 行 4: NAV 方向強度 (proxy) =================
    fig.add_trace(go.Scatter(x=df["Date"], y=df["NAV_DX"], mode="lines", name="NAV_DX (proxy)", line=dict(color="#000000", width=1.5), legend="legend4"), row=4, col=1)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["NAV_DI_Plus"], mode="lines", name="+DI (proxy)", line=dict(color="#26a69a", width=1, dash="dot"), legend="legend4"), row=4, col=1)
    fig.add_trace(go.Scatter(x=df["Date"], y=df["NAV_DI_Minus"], mode="lines", name="-DI (proxy)", line=dict(color="#ef5350", width=1, dash="dot"), legend="legend4"), row=4, col=1)
    fig.add_hline(y=25, line_dash="dash", line_color="gray", opacity=0.5, row=4, col=1)

    # ================= 行 5: NAV 波動度 (proxy) =================
    fig.add_trace(go.Scatter(x=df["Date"], y=df["NAV_VOL"], mode="lines", name="NAV_VOL (proxy)", line=dict(color="#17becf", width=1.5), fill="tozeroy", fillcolor="rgba(23,190,207,0.1)", legend="legend5"), row=5, col=1)

    # ================= 按鈕顯隱邏輯 =================
    total_traces = len(fig.data)
    visible_sma = [True] * total_traces
    visible_sma[idx_boll_upper] = False
    visible_sma[idx_boll_lower] = False
    visible_sma[idx_boll_mid] = False

    visible_boll = [True] * total_traces
    for idx in idx_sma:
        visible_boll[idx] = False

    fig.update_layout(
        updatemenus=[dict(
            type="buttons", direction="right", x=0.0, y=1.06, xanchor="left", yanchor="top",
            showactive=True, active=0, bgcolor="#f0f0f0", bordercolor="#cccccc", font=dict(size=13),
            buttons=[
                dict(label="SMA", method="update", args=[{"visible": visible_sma}]),
                dict(label="BOLL", method="update", args=[{"visible": visible_boll}]),
            ],
        )],
        title=dict(text=f"{_title_label(fund_code, fund_name)} · 綜合技術指標", font=dict(size=17)),
        height=1420, # 5 列各自帶日期刻度列，高度比原本 1300 再放寬一點
        hovermode="x unified",
        template="plotly_white",
        margin=dict(l=76, r=40, t=130, b=64),
    )

    # 每個子圖各自一個右上角 legend（原本的全域水平 legend 已移除，
    # 它會和 updatemenus 的 SMA/BOLL 按鈕在圖頂爭同一條空間）。
    # 垂直位置由該列 y 軸 domain 的上緣推導，避免硬編碼數字隨高度/邊距走位。
    _legend_style = dict(
        x=1.0, xanchor="right", yanchor="top", orientation="h",
        bgcolor="rgba(255,255,255,0.85)", bordercolor="#cccccc", borderwidth=1,
        font=dict(size=10),
    )
    for _n in range(1, 6):
        _axis = "yaxis" if _n == 1 else "yaxis%d" % _n
        _key = "legend" if _n == 1 else "legend%d" % _n
        _top = fig.layout[_axis].domain[1]
        fig.update_layout({_key: dict(_legend_style, y=round(_top - 0.004, 4))})

    
    # 配置 X 軸
    # 根因：make_subplots(shared_xaxes=True) 會把 rows 1-4 的 x 軸
    # showticklabels 預設成 False（只留最底列），看起來就像「只有最後一列有日期」。
    # 縮放連動要保留，所以 shared_xaxes 不動，改成逐列把刻度標籤打開。
    _compact_tick_stops = [
        dict(dtickrange=[None, 604800000], value="%m-%d"),
        dict(dtickrange=[604800000, "M1"], value="%m-%d"),
        dict(dtickrange=["M1", "M12"],     value="%Y-%m"),
        dict(dtickrange=["M12", None],     value="%Y"),
    ]
    for i in range(1, 5):
        # 上方四列高度有限：短格式 + 限制刻度數，避免標籤互相重疊。
        fig.update_xaxes(
            rangeslider=dict(visible=False), type="date", row=i, col=1,
            showticklabels=True, nticks=6, tickfont=dict(size=10),
            tickformatstops=_compact_tick_stops, hoverformat="%Y-%m-%d",
        )
    
    fig.update_xaxes(
        rangeslider=dict(visible=True, thickness=0.05), type="date", row=5, col=1,
        showticklabels=True, tickfont=dict(size=10),
        tickformatstops=[
            dict(dtickrange=[None, 604800000], value="%Y-%m-%d"),
            dict(dtickrange=[604800000, "M1"], value="%Y-%m-%d"),
            dict(dtickrange=["M1", "M12"],     value="%Y-%m"),
            dict(dtickrange=["M12", None],     value="%Y"),
        ],
        hoverformat="%Y-%m-%d"
    )
    
    # 配置 Y 軸標題（標題需短，否則在窄欄寬下會超出該列高度並與鄰列重疊）
    fig.update_yaxes(title_text="Unit NAV", row=1, col=1)
    fig.update_yaxes(title_text="MACD", row=2, col=1)
    fig.update_yaxes(title_text="RSI / KDJ", range=[-20, 120], row=3, col=1)
    fig.update_yaxes(title_text="方向強度", range=[0, 100], row=4, col=1)
    fig.update_yaxes(title_text="波動度", row=5, col=1)

    return fig


def plot_technical(df: pd.DataFrame, cfg: dict,
                   fund_code: str, save_dir: Path,
                   fund_name: str | None = None) -> Path:
    log.info(f"[{fund_code}] 生成 SMA/BOLL/RSI/MACD/KDJ(proxy)/NAV_VOL/NAV_DX 交互图 ...")
    fig = _technical_figure(df, cfg, fund_code, fund_name)
    out = save_dir / f"{fund_code}_nav_sma_boll.html"
    fig.write_html(out, include_plotlyjs="cdn")
    log.info(f"[{fund_code}] 綜合技術指標圖 → {out.name}")
    return out


def plot_risk_metrics(df: pd.DataFrame, metrics: dict,
                      fund_code: str, save_dir: Path,
                      aum: float = None, aum_date: str = None,
                      fund_name: str | None = None) -> Path:
    log.info(f"[{fund_code}] 生成風險指標圖 ...")
    df = df.copy()
    nav = df["NAV"]
    dd = ((nav - nav.cummax()) / nav.cummax()) * 100

    fig = make_subplots(
        rows=2, cols=1,
        row_heights=[0.65, 0.35],
        vertical_spacing=0.08,
        subplot_titles=("NAV & Drawdown", "Drawdown Profile"),
    )
    fig.add_trace(go.Scatter(
        x=df["Date"], y=nav,
        mode="lines", name="NAV",
        line=dict(color="#2b2b2b", width=1.4),
    ), row=1, col=1)

    fig.add_trace(go.Scatter(
        x=df["Date"], y=dd,
        mode="lines", name="Drawdown (%)",
        line=dict(color="rgba(200,120,120,0.8)", width=1),
        fill="tozeroy", fillcolor="rgba(200,120,120,0.12)",
    ), row=2, col=1)

    # 指標卡片
    sh = metrics.get("sharpe")
    so = metrics.get("sortino")
    ca = metrics.get("calmar")
    ir = metrics.get("info_ratio")
    metric_text = (
        f"Sharpe: {sh}   |   Sortino: {so}   |   "
        f"Calmar: {ca}   |   IR: {ir}"
    )
    fig.add_annotation(
        xref="paper", yref="paper",
        x=0.5, y=1.10,
        text=metric_text,
        showarrow=False,
        font=dict(size=13, color="#333333"),
        bgcolor="rgba(245,245,245,0.9)",
        bordercolor="#cccccc", borderwidth=1,
    )

    # 副標題帶 AUM（可選）
    if aum is not None:
        sub = f"Risk-Adjusted Performance Metrics | AUM: {aum} 億元"
        if aum_date:
            sub += f" ({aum_date})"
    else:
        sub = "Risk-Adjusted Performance Metrics"

    fig.update_layout(
        title=dict(
            text=f"{_title_label(fund_code, fund_name)}<br><sup>{sub}</sup>",
            font=dict(size=17),
        ),
        height=700,
        template="plotly_white",
        hovermode="x unified",
        showlegend=False,
        margin=dict(l=60, r=40, t=140, b=50),
    )
    fig.update_xaxes(title_text="Date", row=2, col=1)
    fig.update_yaxes(title_text="NAV (CNY)", row=1, col=1)
    fig.update_yaxes(title_text="Drawdown (%)", row=2, col=1)

    out = save_dir / f"{fund_code}_risk_metrics.html"
    fig.write_html(out, include_plotlyjs="cdn")
    log.info(f"[{fund_code}] 風險指標圖 → {out.name}")
    return out


def plot_excess_return(df: pd.DataFrame, fund_code: str, save_dir: Path,
                       benchmark: str, benchmark_market: str = "auto",
                       fund_name: str | None = None) -> Path:
    """
    繪製基金相對基準的累計超額收益曲線。

    計算方法（幾何累加）：
        基金累計淨值   = (1 + 基金日收益).cumprod()
        基準累計淨值   = (1 + 基准日收益).cumprod()
        累計超額收益   = 基金累計淨值 / 基準累計淨值 - 1
    """
    log.info(f"[{fund_code}] 生成累計超額收益曲線 (基準: {benchmark}) ...")

    bench = fetch_benchmark(benchmark, market=benchmark_market)
    if bench.empty:
        log.warning(f"[{fund_code}] 基準資料取得失敗，跳過超額收益圖")
        return None

    # 對齊日期：先取共同交易日的「價格」，再各自算收益率。
    # 【修正】原做法兩邊各自 pct_change 後才內連接，任一方休市就會錯配基準日。
    merged = df[["Date", "NAV"]].merge(
        bench[["Date", "BenchClose"]], on="Date", how="inner"
    ).sort_values("Date").dropna().reset_index(drop=True)
    if len(merged) < 31:
        log.warning(f"[{fund_code}] 基金與基準重疊日期不足 31 天，跳過超額收益圖")
        return None

    merged["DailyRet"] = merged["NAV"].pct_change()
    merged["BenchRet"] = merged["BenchClose"].pct_change()
    merged = merged.dropna().reset_index(drop=True)
    merged["FundCum"]  = (1 + merged["DailyRet"]).cumprod()
    merged["BenchCum"] = (1 + merged["BenchRet"]).cumprod()
    merged["Excess"]   = (merged["FundCum"] / merged["BenchCum"] - 1) * 100

    # 統計
    final_excess = merged["Excess"].iloc[-1]
    max_excess   = merged["Excess"].max()
    min_excess   = merged["Excess"].min()
    log.info(f"[{fund_code}] 累計超額收益: 期末 {final_excess:+.2f}%  "
             f"最高 {max_excess:+.2f}%  最低 {min_excess:+.2f}%")

    # 繪圖
    fig = go.Figure()

    # 主線
    fig.add_trace(go.Scatter(
        x=merged["Date"], y=merged["Excess"],
        mode="lines",
        name=f"Excess vs {benchmark}",
        line=dict(color="#d62728", width=1.8),
        fill="tozeroy", fillcolor="rgba(214,39,40,0.10)",
        hovertemplate="%{x|%Y-%m-%d}<br>Excess: %{y:+.2f}%<extra></extra>",
    ))

    # 零線
    fig.add_hline(y=0, line=dict(color="#666666", width=1, dash="dash"))

    # 最高點 / 最低點標註
    if max_excess > 0:
        idx_max = merged["Excess"].idxmax()
        fig.add_annotation(
            x=merged.loc[idx_max, "Date"],
            y=merged.loc[idx_max, "Excess"],
            text=f"Peak: {max_excess:+.2f}%",
            showarrow=True, arrowhead=2, ax=0, ay=-30,
            font=dict(size=10, color="#2ca02c"),
            bgcolor="rgba(255,255,255,0.85)",
        )
    if min_excess < 0:
        idx_min = merged["Excess"].idxmin()
        fig.add_annotation(
            x=merged.loc[idx_min, "Date"],
            y=merged.loc[idx_min, "Excess"],
            text=f"Trough: {min_excess:+.2f}%",
            showarrow=True, arrowhead=2, ax=0, ay=30,
            font=dict(size=10, color="#d62728"),
            bgcolor="rgba(255,255,255,0.85)",
        )

    # 頂部資訊卡
    stat_text = (
        f"Final: {final_excess:+.2f}%   |   "
        f"Peak: {max_excess:+.2f}%   |   "
        f"Trough: {min_excess:+.2f}%"
    )
    fig.add_annotation(
        xref="paper", yref="paper",
        x=0.5, y=1.10,
        text=stat_text,
        showarrow=False,
        font=dict(size=13, color="#333333"),
        bgcolor="rgba(245,245,245,0.9)",
        bordercolor="#cccccc", borderwidth=1,
    )

    fig.update_layout(
        title=dict(
            text=(
                f"{_title_label(fund_code, fund_name)}"
                f"<br><sup>Cumulative Excess Return vs {benchmark}</sup>"
            ),
            font=dict(size=17),
        ),
        xaxis=dict(
            title="Date",
            rangeslider=dict(visible=True),
            type="date",
            tickformatstops=[
                dict(dtickrange=[None, 604800000], value="%Y-%m-%d"),
                dict(dtickrange=[604800000, "M1"], value="%Y-%m-%d"),
                dict(dtickrange=["M1", "M12"],     value="%Y-%m"),
                dict(dtickrange=["M12", None],     value="%Y"),
            ],
            hoverformat="%Y-%m-%d",
        ),
        yaxis=dict(title="Cumulative Excess Return (%)", zeroline=True),
        hovermode="x unified",
        template="plotly_white",
        height=600,
        margin=dict(l=76, r=40, t=130, b=60),
        showlegend=False,
    )

    out = save_dir / f"{fund_code}_excess_return.html"
    fig.write_html(out, include_plotlyjs="cdn")
    log.info(f"[{fund_code}] 超額收益圖 → {out.name}")
    return out


