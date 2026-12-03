# -*- coding: utf-8 -*-
"""探測 A 股「個股 -> 行業」的 akshare 備援端點（只讀；不改任何生產檔案）。

用法：
    python _probe_sector_ep.py                  # 跑完整矩陣並印出彙總
    python _probe_sector_ep.py --worker <ep> [code]   # 內部單次呼叫（父行程用）

設計：
* 每個 (端點, 代碼) 組合都在「獨立子行程」裡跑，父行程用 subprocess timeout
  硬性截斷（預設 20 秒），因此單一端點卡死不會拖累整支腳本。
* 例外型別／訊息、耗時、回傳型別、可用於取行業的欄位／列都會記錄。
* 只 import akshare / pandas，不安裝任何額外套件。
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

CODES = ["688008", "688981", "688041", "688072", "300604", "600584"]

#: 每個端點的父行程硬逾時（秒）。複合型探測（全市場反查）给多一點。
TIMEOUTS = {
    "info_em": 20,
    "basic_info_xq": 20,
    "profile_cninfo": 40,      # 巨潮單次約 4–10s，併發時會被限流，給足餘裕
    "zyjs_ths": 20,
    "industry_change_cninfo": 40,   # 同上，且要解析多筆分類標準
    "industry_category_cninfo": 25,
    "board_map_em": 240,
    "sina_reverse": 180,
}
DEFAULT_TIMEOUT = 20

#: 判斷「這欄／這列是不是行業」的字樣（與 fa/data/sectors.py 的 _SECTOR_MARKERS 一致）
MARKERS = ("行業", "行业", "產業", "产业", "industry", "sector")


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _s(value, limit: int = 160):
    """把 pandas/numpy 的怪值壓成可 JSON 化的短字串。"""
    if value is None:
        return None
    try:
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
    except Exception:
        pass
    try:
        import pandas as pd

        if value is pd.NaT:
            return None
    except Exception:
        pass
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "null", "nat"}:
        return None
    return text[:limit]


def _is_sector_key(text) -> bool:
    low = str(text or "").strip().lower()
    return any(marker in low for marker in MARKERS)


def _xq_symbol(code: str) -> str:
    """代碼 -> 雪球前綴代碼：滬 SH、深 SZ、北 BJ。"""
    code = str(code).strip().upper()
    if code.startswith(("SH", "SZ", "BJ")):
        return code
    if code.startswith(("6", "9")):
        return "SH" + code
    if code.startswith(("4", "8")):
        return "BJ" + code
    return "SZ" + code


def describe(frame) -> dict:
    """回傳型別 + 結構（欄位、前幾列），供後續照抄解析邏輯。"""
    info: dict = {"type": type(frame).__name__}
    try:
        import pandas as pd

        if isinstance(frame, pd.DataFrame):
            info["shape"] = list(frame.shape)
            info["columns"] = [_s(c) for c in frame.columns]
            head = frame.head(8)
            info["rows"] = [
                [_s(v, 80) for v in row]
                for row in head.itertuples(index=False, name=None)
            ]
            return info
    except Exception:
        pass
    if isinstance(frame, dict):
        info["keys"] = [_s(k) for k in list(frame.keys())[:40]]
        info["values"] = {_s(k): _s(v, 80) for k, v in list(frame.items())[:40]}
        return info
    if isinstance(frame, (list, tuple)):
        info["len"] = len(frame)
        info["preview"] = [_s(v, 120) for v in list(frame)[:8]]
        return info
    info["preview"] = _s(frame, 300)
    return info


def extract(frame) -> list[str]:
    """找出所有「看起來是行業」的欄位／列，回傳 "來源 -> 值" 字串。"""
    hits: list[str] = []
    try:
        import pandas as pd

        if isinstance(frame, pd.DataFrame):
            cols = [str(c) for c in frame.columns]
            # 1) item/value 長表（stock_individual_info_em 的形狀）
            lower_map = {c.lower(): c for c in cols}
            item_col = lower_map.get("item") or next(
                (c for c in cols if c in ("项目", "項目")), None)
            value_col = lower_map.get("value") or next(
                (c for c in cols if c in ("值", "数值")), None)
            if item_col and value_col:
                for item, value in zip(frame[item_col], frame[value_col]):
                    if _is_sector_key(item) and _s(value) is not None:
                        hits.append(f"item[{_s(item)}] -> {_s(value)}")
            # 2) 直接以行業命名的欄位
            for col in cols:
                if not _is_sector_key(col):
                    continue
                values = [_s(v) for v in frame[col].tolist()]
                values = [v for v in values if v is not None]
                if values:
                    hits.append(f"col[{col}] -> {values[:3]}")
            return hits
    except Exception:
        pass
    if isinstance(frame, dict):
        for key, value in frame.items():
            if _is_sector_key(key) and _s(value) is not None:
                hits.append(f"key[{_s(key)}] -> {_s(value)}")
    return hits


# ---------------------------------------------------------------------------
# 各端點呼叫（在子行程內執行）
# ---------------------------------------------------------------------------
def call_endpoint(ep: str, code: str | None):
    import akshare as ak

    if ep == "info_em":
        return ak.stock_individual_info_em(symbol=code, timeout=15)
    if ep == "basic_info_xq":
        return ak.stock_individual_basic_info_xq(symbol=_xq_symbol(code), timeout=15)
    if ep == "profile_cninfo":
        return ak.stock_profile_cninfo(symbol=code)
    if ep == "zyjs_ths":
        return ak.stock_zyjs_ths(symbol=code)
    if ep == "industry_change_cninfo":
        # 預設 end_date='20220713' 會讓 2022 下半年後上市的代碼回空表（KeyError 變更日期），
        # 因此必須明確給日期區間。
        return ak.stock_industry_change_cninfo(
            symbol=code, start_date="20000101",
            end_date=time.strftime("%Y%m%d"))
    if ep == "industry_category_cninfo":
        return ak.stock_industry_category_cninfo(symbol="证监会行业分类标准")
    if ep == "board_map_em":
        return _board_map_em(ak)
    if ep == "sina_reverse":
        return _sina_reverse(ak)
    raise ValueError(f"unknown endpoint {ep}")


def _board_map_em(ak) -> dict:
    """東方財富行業板塊反查：抓全部板塊成分股，建 代碼->板塊 映射（一次 86 呼叫）。"""
    names = ak.stock_board_industry_name_em()
    boards = [_s(v) for v in names["板块名称"].tolist()]
    result: dict = {"board_count": len(boards), "boards": boards[:100], "hits": {}}
    for board in boards:
        try:
            cons = ak.stock_board_industry_cons_em(symbol=board)
        except Exception as exc:
            result.setdefault("errors", []).append(f"{board}: {type(exc).__name__}: {exc}")
            continue
        if cons is None or "代码" not in getattr(cons, "columns", []):
            continue
        codes = {str(c).zfill(6) for c in cons["代码"].tolist()}
        for code in CODES:
            if code in codes:
                result["hits"].setdefault(code, []).append(board)
    return result


def _sina_reverse(ak) -> dict:
    """新浪行業板塊反查：spot 取板塊清單，detail 取成分股。"""
    spot = ak.stock_sector_spot(indicator="新浪行业")
    result: dict = {
        "spot_columns": [str(c) for c in spot.columns],
        "spot_rows": int(len(spot)),
        "spot_head": [[_s(v, 60) for v in row]
                      for row in spot.head(5).itertuples(index=False, name=None)],
    }
    label_col = "label" if "label" in spot.columns else (
        "板块" if "板块" in spot.columns else str(spot.columns[0]))
    labels = [_s(v) for v in spot[label_col].tolist() if _s(v)]
    result["labels_sample"] = labels[:10]
    hits: dict = {}
    errors: list = []
    for label in labels:
        try:
            detail = ak.stock_sector_detail(sector=label)
        except Exception as exc:
            errors.append(f"{label}: {type(exc).__name__}: {exc}")
            continue
        if detail is None or "code" not in getattr(detail, "columns", []):
            continue
        codes = {str(c).zfill(6) for c in detail["code"].tolist()}
        for code in CODES:
            if code in codes:
                hits.setdefault(code, []).append(label)
    result["hits"] = hits
    result["errors"] = errors[:5]
    return result


# ---------------------------------------------------------------------------
# 子行程入口
# ---------------------------------------------------------------------------
def run_worker(ep: str, code: str | None) -> int:
    started = time.time()
    payload: dict = {"endpoint": ep, "code": code}
    try:
        frame = call_endpoint(ep, code)
        payload["status"] = "ok"
        payload["elapsed"] = round(time.time() - started, 2)
        payload["structure"] = describe(frame)
        payload["hits"] = extract(frame) if not isinstance(frame, dict) or ep not in (
            "board_map_em", "sina_reverse") else []
        if ep in ("board_map_em", "sina_reverse") and isinstance(frame, dict):
            payload["reverse"] = frame
            if ep == "board_map_em":
                payload["hits"] = [f"{k}: {v}" for k, v in frame.get("hits", {}).items()]
            else:
                payload["hits"] = [f"{k}: {v}" for k, v in frame.get("hits", {}).items()]
    except Exception as exc:
        payload["status"] = "fail"
        payload["elapsed"] = round(time.time() - started, 2)
        payload["error_type"] = type(exc).__name__
        payload["error"] = str(exc)[:300]
        payload["trace_tail"] = traceback.format_exc().strip().splitlines()[-1][:200]
    sys.stdout.write("@@JSON@@" + json.dumps(payload, ensure_ascii=False) + "\n")
    return 0


# ---------------------------------------------------------------------------
# 父行程：排程 + 彙總
# ---------------------------------------------------------------------------
def run_one(ep: str, code: str | None) -> dict:
    timeout = TIMEOUTS.get(ep, DEFAULT_TIMEOUT)
    cmd = [sys.executable, __file__, "--worker", ep]
    if code:
        cmd.append(code)
    started = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"endpoint": ep, "code": code, "status": "timeout",
                "elapsed": round(time.time() - started, 2),
                "error_type": "Timeout", "error": f">{timeout}s 未回應", "hits": []}
    for line in proc.stdout.splitlines():
        if line.startswith("@@JSON@@"):
            try:
                return json.loads(line[len("@@JSON@@"):])
            except json.JSONDecodeError:
                pass
    return {"endpoint": ep, "code": code, "status": "crash",
            "elapsed": round(time.time() - started, 2),
            "error_type": "NoPayload",
            "error": (proc.stderr or proc.stdout or "")[-300:].strip(),
            "hits": []}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", nargs="+", help="內部用：<endpoint> [code]")
    parser.add_argument("--eps", nargs="*", help="只跑這些端點")
    parser.add_argument("--codes", nargs="*", help="只跑這些代碼")
    parser.add_argument("--timeout", type=float, help="覆寫每個呼叫的父行程逾時（秒）")
    args = parser.parse_args()
    if args.worker:
        ep = args.worker[0]
        code = args.worker[1] if len(args.worker) > 1 else None
        return run_worker(ep, code)

    per_code = ["info_em", "basic_info_xq", "profile_cninfo", "zyjs_ths",
                "industry_change_cninfo"]
    globals_ep = ["industry_category_cninfo", "board_map_em", "sina_reverse"]
    if args.eps:
        per_code = [e for e in per_code if e in args.eps]
        globals_ep = [e for e in globals_ep if e in args.eps]
    codes = args.codes or CODES
    if args.timeout:
        for name in per_code + globals_ep:
            TIMEOUTS[name] = args.timeout

    jobs: list[tuple[str, str | None]] = []
    for ep in per_code:
        for code in codes:
            jobs.append((ep, code))
    for ep in globals_ep:
        jobs.append((ep, None))

    started = time.time()
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(run_one, ep, code) for ep, code in jobs]
        for index, future in enumerate(futures, 1):
            item = future.result()
            results.append(item)
            flag = {"ok": "OK", "fail": "FAIL", "timeout": "TIME", "crash": "CRASH"}.get(
                item.get("status"), "?")
            print(f"[{index:02d}/{len(jobs)}] {item['endpoint']:<26} "
                  f"{str(item.get('code') or '-'):<7} {flag:<5} "
                  f"{item.get('elapsed', 0):>6.2f}s  "
                  f"{(item.get('error_type') or '')} {(item.get('error') or '')[:70]}",
                  flush=True)
    total = time.time() - started

    # ---- 彙總 ----
    print("\n" + "=" * 100)
    print("端點彙總（per-code 端點 = 6 個代碼；global 端點 = 1 次）")
    print("=" * 100)
    order = per_code + globals_ep
    summary = {}
    for ep in order:
        rows = [r for r in results if r["endpoint"] == ep]
        ok = [r for r in rows if r.get("status") == "ok"]
        with_hits = [r for r in ok if r.get("hits")]
        elapsed = [r.get("elapsed", 0) for r in rows]
        summary[ep] = {"rows": rows, "ok": len(ok), "hit": len(with_hits)}
        errs = sorted({f"{r.get('error_type')}: {(r.get('error') or '')[:60]}"
                       for r in rows if r.get("status") != "ok"})
        print(f"\n{ep}")
        print(f"  成功 {len(ok)}/{len(rows)}   取到行業 {len(with_hits)}/{len(rows)}   "
              f"耗時 min/avg/max = {min(elapsed):.2f}/{sum(elapsed)/len(elapsed):.2f}/"
              f"{max(elapsed):.2f}s")
        if errs:
            for err in errs[:4]:
                print(f"  錯誤樣本: {err}")
        for r in rows:
            if r.get("code") is None:
                continue
            hits = r.get("hits") or []
            print(f"    {r['code']}: {r.get('status')} "
                  f"{r.get('elapsed', 0):.2f}s "
                  f"hits={hits[:2] if hits else '[]'}")

    print("\n" + "=" * 100)
    print("回傳結構樣本（每個成功端點取第一筆）")
    print("=" * 100)
    for ep in order:
        rows = [r for r in summary[ep]["rows"] if r.get("status") == "ok"]
        if not rows:
            continue
        sample = rows[0]
        print(f"\n--- {ep} (code={sample.get('code')}) ---")
        print(json.dumps(sample.get("structure"), ensure_ascii=False)[:1500])
        if sample.get("hits"):
            print("HITS:", json.dumps(sample["hits"], ensure_ascii=False)[:500])
        if sample.get("reverse"):
            rev = sample["reverse"]
            print("REVERSE:", json.dumps(
                {k: v for k, v in rev.items() if k != "boards"},
                ensure_ascii=False)[:900])

    print(f"\n總耗時 {total:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
