"""Headless command-line entry point for Fund Analyzer.

Everything reachable from here runs without Tk: this module never imports
``fa.gui``, so it stays usable on a server, in CI, or from a cron job. Each
subcommand is a thin argument-parsing shell around one application/domain
service; the CLI itself does no analysis, I/O or report rendering beyond
printing what those services return.

Entry points:

* single-fund analysis (default, positional ``fund_code``) →
  :func:`fa.pipeline.analyze_fund`; ``--show`` additionally opens the charts.
* ``batch-nav`` → :func:`fa.data.nav_batch.batch_fetch_nav` (NAV CSV download
  only, no charts or reports).
* ``--freshness-report`` / ``--freshness-output`` →
  :mod:`fa.application.freshness_report` (read-only data freshness report).
* ``--qdii-evaluate`` (with ``--qdii-evaluation-output`` /
  ``--qdii-evaluation-all-runs``) → :mod:`fa.application.reporting`
  (read-only QDII estimate accuracy evaluation).
* ``--qdii-backtest`` → :func:`fa.analysis.estimation_backtest.run_backtest`,
  run after the normal analysis of the given fund.

Dispatch order matters: the freshness report and QDII evaluation short-circuit
before ``analyze_fund``, so the read-only modes never touch the network or the
fund pipeline.
"""

from pathlib import Path
import argparse
import json
import os
import sys

from fa.config import PROJECT_ROOT, merge_config
from fa.pipeline import analyze_fund
from fa.utils.logging_setup import setup_logging
from fa.utils.net import apply_default_timeout

BATCH_NAV_COMMAND = "batch-nav"


def main(argv=None):
    os.chdir(PROJECT_ROOT)

    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == BATCH_NAV_COMMAND:
        return run_batch_nav(args_list[1:])

    parser = argparse.ArgumentParser(
        description="Fund Analyzer — 輸入基金代碼，輸出淨值、持倉、技術指標、風險指標")
    parser.add_argument("fund_code", help="基金代碼（如 017436）")
    parser.add_argument("--output", default="output", help="輸出根目錄（預設 ./output）")
    parser.add_argument("--benchmark", default=".NDX",
                        help="基準指數代碼（預設 .NDX，傳空字串跳過 IR）")
    parser.add_argument("--benchmark-market", default="auto",
                        choices=["auto", "us", "cn", "hk"],
                        help="基準市場（auto=自動判斷，us=美股，cn=A股，hk=港股）")
    parser.add_argument("--risk-free", type=float, default=0.02,
                        help="年化無風險利率（預設 0.02）")
    parser.add_argument("--start-date", default=None,
                        help="起始追蹤日期（YYYY-MM-DD），留空則從成立日開始")
    parser.add_argument("--end-date", default=None,
                        help="結束追蹤日期（YYYY-MM-DD），留空則到資料最後一天；"
                             "晚於最後一天會自動截到該日")
    parser.add_argument("--fund-type", default="auto", choices=["auto", "standard", "qdii"],
                        help="基金類型（auto=依基金資料自動判斷，qdii=強制啟用 QDII 淨值估算）")
    parser.add_argument("--qdii-as-of", default=None,
                        help="QDII 估算的基準時間（YYYY-MM-DD[THH:MM]），用於補算歷史日期")
    parser.add_argument("--qdii-backtest", action="store_true",
                        help="對已保存的 QDII 估算記錄做回測，輸出 MAE/RMSE")
    parser.add_argument("--qdii-evaluate", action="store_true",
                        help="QDII 估算準確度評估（唯讀，輸出 Markdown/CSV/JSON）")
    parser.add_argument("--qdii-evaluation-output", default=None,
                        help="評估產物目錄（未指定時只印到 stdout）")
    parser.add_argument("--qdii-evaluation-all-runs", action="store_true",
                        help="評估時不做去重（同一目標日保留全部估算）")
    parser.add_argument("--qdii-strict-pit", action="store_true",
                        help="嚴格 PIT：只使用已驗證披露日的持倉（預設關閉）")
    parser.add_argument("--freshness-report", action="store_true",
                        help="輸出資料新鮮度報告（唯讀，Markdown 到 stdout）")
    parser.add_argument("--freshness-output", metavar="DIR", default=None,
                        help="新鮮度報告輸出目錄（寫出 freshness_report.md/.json）")
    parser.add_argument("--no-cache", action="store_true",
                        help="忽略持倉快取，強制重新抓取")
    parser.add_argument("--show", action="store_true",
                        help="生成完成後用瀏覽器開啟所有圖表")
    parser.add_argument("-v", "--verbose", action="store_true", help="詳細日誌")
    args = parser.parse_args(args_list)

    setup_logging(args.verbose)
    apply_default_timeout()

    if args.freshness_report or args.freshness_output:
        return _run_freshness_report(args)

    if args.qdii_evaluate:
        return _run_qdii_evaluation(args)

    # AUM 由 fetch_aum() 自動獲取，不再由 CLI 傳入（--aum 從未定義過）
    cfg = {
        "risk_free":  args.risk_free,
        "benchmark":  args.benchmark or None,
        "benchmark_market": args.benchmark_market,
        "start_date": args.start_date,
        "end_date":   args.end_date,
        "fund_type":  args.fund_type,
        "qdii_as_of": args.qdii_as_of,
        "qdii_strict_pit": args.qdii_strict_pit,
    }

    summary = analyze_fund(
        fund_code=args.fund_code,
        base_output=Path(args.output),
        cfg=cfg,
        show=args.show,
        use_cache=not args.no_cache,
    )

    estimate = summary.get("qdii_estimate")
    if estimate:
        _print_qdii_summary(args.fund_code, estimate)

    if args.qdii_backtest:
        from fa.analysis.estimation_backtest import run_backtest
        result = run_backtest(args.fund_code, Path(args.output) / args.fund_code)
        print(json.dumps(result, ensure_ascii=False, indent=2))


def default_workspace_out() -> Path:
    """Default ``--workspace-out`` for ``batch-nav``: the trend-labeling raw dir.

    Resolves ``trend_label_workspace`` from :func:`fa.config.merge_config` and
    appends ``data/non_labelled`` — i.e. the directory the trend-labeling
    workspace reads unlabeled NAV CSVs from, not a general analysis output dir.
    :func:`run_batch_nav` uses it only when ``--workspace-out`` is omitted; it
    is unrelated to ``--out``/``--output``, which is the per-fund analysis
    output root (``<out>/<code>/``).
    """
    workspace = merge_config()["trend_label_workspace"]
    return Path(workspace) / "data" / "non_labelled"


def _parse_codes(raw: str) -> list[str]:
    """Thin CLI-facing wrapper around :func:`normalize_codes`."""
    from fa.data.nav_batch import normalize_codes

    return normalize_codes(raw)


def run_batch_nav(argv) -> int:
    """``batch-nav`` subcommand: download NAV for several funds at once."""
    from fa.data.nav_batch import batch_fetch_nav

    parser = argparse.ArgumentParser(
        prog="fund_analyzer.py batch-nav",
        description="批次抓取淨值：只下載 CSV，不產生圖表或報告")
    parser.add_argument("--codes", required=True,
                        help="逗號分隔的 6 位基金代碼（重複與空白會自動去除）")
    parser.add_argument("--out", type=Path, default=Path("output"),
                        help="分析輸出根目錄（預設 ./output），每檔寫到 <out>/<code>/")
    parser.add_argument("--workspace-out", dest="workspace_out", type=Path,
                        default=None,
                        help="趨勢標注原始資料目錄（默认 <trend_label_workspace>/data/non_labelled）")
    parser.add_argument("--force", action="store_true",
                        help="即使目的檔已存在且行數足夠，也重新抓取並覆寫")
    parser.add_argument("-v", "--verbose", action="store_true", help="詳細日誌")
    args = parser.parse_args(list(argv))

    setup_logging(args.verbose)
    apply_default_timeout()

    codes = _parse_codes(args.codes)
    if not codes:
        print("錯誤：--codes 沒有可用的基金代碼", file=sys.stderr)
        return 2

    workspace_out = args.workspace_out or default_workspace_out()
    results = batch_fetch_nav(
        codes, args.out, workspace_out, force=args.force, progress=print,
    )

    print(_render_batch_summary(results))
    return 1 if any(r.status == "failed" for r in results) else 0


def _render_batch_summary(results) -> str:
    """Three-line summary: 成功 / 失敗 / 跳過."""
    ok = [r.code for r in results if r.status == "ok"]
    failed = [r for r in results if r.status == "failed"]
    skipped = [r for r in results if r.status == "skipped"]

    lines = [f"成功：{', '.join(ok)}"]
    lines.append("失敗：" + ", ".join(
        f"{r.code}（{r.message}）" for r in failed))
    lines.append("跳過：" + ", ".join(
        f"{r.code}（{r.message}）" for r in skipped))
    return "\n".join(lines)


def _run_freshness_report(args) -> int:
    """H6：只讀新鮮度報告，不呼叫 analyze_fund、不連網、不寫資料庫。"""
    from fa.application import freshness_report as service

    try:
        conn = service.open_read_only()
    except Exception as exc:  # 檔案不存在、被鎖住或不是資料庫
        print(f"[FRESHNESS] 資料庫無法開啟：{exc}", file=sys.stderr)
        return 2
    try:
        report = service.build_freshness_report(
            conn, fund_code=args.fund_code or ""
        )
    except Exception as exc:
        print(f"[FRESHNESS] 無法建立新鮮度報告：{exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    print(service.render_freshness_report(report))
    if args.freshness_output:
        artifacts = service.export_freshness_report(report, args.freshness_output)
        for kind, path in artifacts.items():
            print(f"[FRESHNESS] 已寫出 {kind}：{path}")
    return 0


def _run_qdii_evaluation(args) -> int:
    """QDII-D4：只讀評估，不呼叫 analyze_fund、不連網。"""
    if args.qdii_backtest:
        print("[QDII] --qdii-backtest 與 --qdii-evaluate 同時指定，"
              "以 --qdii-evaluate 為準（不做回測）")
    from fa.application import reporting

    dedupe = "none" if args.qdii_evaluation_all_runs else "latest"
    report = reporting.evaluate_qdii(args.fund_code, dedupe=dedupe)
    print(reporting.render_evaluation(report))
    if args.qdii_evaluation_output:
        paths = reporting.export_evaluation(report, args.qdii_evaluation_output)
        for kind, path in paths.items():
            print(f"[QDII] 已寫出 {kind}：{path}")
    return 0


def _print_qdii_summary(fund_code: str, estimate: dict) -> None:
    """Compact QDII block for CLI users (the GUI shows the same numbers)."""
    status = estimate.get("status")
    # 決策 A（23/5）：目標交易日還沒發生 16:00 ET Closing Cross，就沒有收盤價可
    # 用；隔夜價屬信號層，不能冒充「淨值」。這條分支必須獨立於下面的白名單，
    # 否則會掉進百分比／覆蓋率的格式印出 `None` 與 `+0.00%`。
    if status == "awaiting-close":
        print(f"[QDII] {fund_code} 目標交易日尚未收盤"
              "（16:00 ET Closing Cross 未發生），本次不給估算值")
        print(f"[QDII] {fund_code} 尚未定稿：final_at={estimate.get('bar_final_at') or '--'}"
              f"（目標日 {estimate.get('target_nav_date') or '--'}）")
        return
    # 白名單（不是denylist）：只有真正算出估值的狀態才進數字區塊。
    if status not in ("estimated", "partial"):
        print(f"[QDII] {fund_code} 未產生估算：{estimate.get('message') or status}")
        return
    print(f"\n[QDII] {fund_code} 淨值估算")
    print(f"  目標估值日      : {estimate.get('target_nav_date')}"
          f"（基準 {estimate.get('base_nav_date')}，落後 {estimate.get('nav_lag_days')} 個交易日）")
    print(f"  官方淨值 → 估算 : {estimate.get('base_nav')} → {estimate.get('estimated_nav')}")
    print(f"  估算漲跌        : {estimate.get('estimated_return', 0) * 100:+.2f}%")
    print(f"  持倉覆蓋率      : {estimate.get('coverage_ratio', 0) * 100:.1f}%"
          f"（{estimate.get('holdings_included')} 隻採用，"
          f"{estimate.get('holdings_excluded')} 隻排除；"
          f"未覆蓋 {estimate.get('uncovered_weight', 0) * 100:.1f}% 按 0% 計算）")
    print(f"  覆蓋分層        : 已揭露 {estimate.get('holdings_coverage', 0) * 100:.1f}%"
          f"／有效價格 {estimate.get('price_coverage', 0) * 100:.1f}%"
          f"／有效匯率 {estimate.get('fx_coverage', 0) * 100:.1f}%"
          f"／可估值 {estimate.get('valuation_coverage', 0) * 100:.1f}%"
          f"（未覆蓋 {estimate.get('uncovered_weight', 0) * 100:.1f}%）")
    print(f"  貢獻拆解        : 本地 {estimate.get('local_contribution', 0) * 100:+.2f}%"
          f" + 匯率 {estimate.get('fx_contribution', 0) * 100:+.2f}%"
          f" + 交叉項 {estimate.get('interaction_contribution', 0) * 100:+.2f}%")
    disclosure_date = estimate.get("disclosure_date") or "--"
    disclosure_type = estimate.get("disclosure_date_type") or (
        "estimated" if estimate.get("disclosure_date_estimated", True) else "unknown")
    type_text = {"observed": "已驗證", "estimated": "推算",
                 "unknown": "未知"}.get(disclosure_type, disclosure_type)
    print(f"  持倉披露        : {estimate.get('holdings_quarter')}"
          f"（{estimate.get('holdings_date')}，披露日 {disclosure_date}（{type_text}），"
          f"僅用目標日已披露季度）")
    scope = {"top10": "前十大（揭露口徑）",
             "partial": "部分揭露",
             "full_portfolio": "完整組合",
             "unknown_scope": "口徑未知"}.get(
                 estimate.get("holdings_scope"), estimate.get("holdings_scope") or "--")
    quarters = estimate.get("quarters_available") or []
    print(f"  持倉範圍        : {scope}，來源 {estimate.get('holdings_source')}"
          f"，本機季度 {len(quarters)} 個（{'、'.join(quarters) or '--'}）")
    print(f"  PIT 狀態        : {estimate.get('look_ahead_status') or 'unknown'}"
          f"（嚴格模式：{'開' if estimate.get('strict_pit') else '關'}）")
    if estimate.get("warnings"):
        for warning in estimate["warnings"]:
            print(f"  ⚠ {warning}")


if __name__ == "__main__":
    raise SystemExit(main())