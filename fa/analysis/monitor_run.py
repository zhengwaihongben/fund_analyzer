"""一次「盤後監控執行」的記錄（RunRecorder，P9）。

23/5 之後使用者會想知道「這筆估算是在哪個 session、用哪個基準算出來的」。
本模組把一次 run 的**執行事實**（run_id、狀態、起訖時刻、session、成交價基準
分布、provider）寫進 monitor 既有的 snapshot 記錄，讓重啟之後仍然讀得回來。

刻意不用新表：`monitor_snapshots` 已經有 `payload` 欄位，`save_snapshot()` 也會
把整個記錄做 canonical JSON 存起來；所以 run 只是同一筆記錄裡的一個 `run`
子物件（`payload["run"]`）。這樣既沒有 migration，也不會出現「snapshot 有了
但 run 沒寫進去」的半套狀態。

注意：本模組**不**自行取 clock 以外的東西、不合成資料；沒有 `as_of` 的 payload
一律拒絕儲存（與 `save_snapshot()` 的規則一致）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from fa.analysis.monitor_snapshot import (
    SnapshotContractError,
    digest_of,
    snapshot_from_payload,
)

RUN_KIND = "post-market-monitor"
RUN_CONTRACT_VERSION = "P9"

#: 一次 run 在 payload 裡的鍵名。
RUN_KEY = "run"


@dataclass(frozen=True)
class RunResult:
    """``save_run()`` 的判決（永不因壞記錄而丟例外）。"""

    saved: bool
    snapshot_id: str = ""
    is_valid: bool | None = None
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "saved": bool(self.saved),
            "snapshot_id": self.snapshot_id,
            "is_valid": self.is_valid,
            "reason": self.reason,
        }


def _default_saver(record: dict) -> Any:
    """預設寫入路徑：monitor 既有的 snapshot 儲存（保持單一寫入點）。"""
    from fa.data import quote_repository

    return quote_repository.save_snapshot(record)


def run_id_for(fund_code: str, started_at: datetime) -> str:
    """run 的穩定識別碼（同一筆 snapshot 只有一個 run）。"""
    stamp = started_at.astimezone(timezone.utc).isoformat()
    return "{}:{}:{}".format(RUN_KIND, fund_code, stamp)


def _basis_counts(payload: Mapping) -> dict:
    counts: dict[str, int] = {}
    for holding in payload.get("holdings") or ():
        if not isinstance(holding, Mapping):
            continue
        kind = str(holding.get("quote_basis") or "unavailable")
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def build_run_meta(
    payload: Mapping,
    *,
    started_at: datetime,
    completed_at: datetime | None = None,
) -> dict:
    """把一次 run 的可稽核事實整理成 ``payload["run"]``。"""
    if not isinstance(payload, Mapping):
        raise SnapshotContractError("run payload 必須是 mapping")
    fund_code = str(payload.get("fund_code") or "").strip()
    if not fund_code:
        raise SnapshotContractError("run payload 缺少 fund_code，無法記錄")
    if started_at is None:
        raise SnapshotContractError("run 缺少 started_at，不得臆造起跑時刻")
    finished = completed_at or datetime.now(timezone.utc)
    if finished < started_at:
        raise SnapshotContractError("run 的 completed_at 早於 started_at")
    session = payload.get("session") or {}
    provider = payload.get("provider") or {}
    meta = {
        "run_id": run_id_for(fund_code, started_at),
        "kind": RUN_KIND,
        "contract_version": RUN_CONTRACT_VERSION,
        "status": str(payload.get("status") or "unknown"),
        "started_at": started_at.astimezone(timezone.utc).isoformat(),
        "completed_at": finished.astimezone(timezone.utc).isoformat(),
        "as_of": payload.get("as_of"),
        "session_state": str(session.get("session_state") or "UNKNOWN"),
        "trade_date": session.get("trade_date"),
        "provider": str(provider.get("provider") or ""),
        "session_quotes_supported": payload.get("session_quotes_supported"),
        "holdings_count": len(payload.get("holdings") or ()),
        "quote_basis_counts": _basis_counts(payload),
    }
    return meta


class RunRecorder:
    """把一次 run 併入 monitor 的 snapshot 記錄（可注入 saver 供測試）。"""

    def __init__(self, saver: Callable[[dict], Any] | None = None) -> None:
        self._saver = saver or _default_saver

    def save_run(
        self,
        payload: Mapping,
        *,
        started_at: datetime,
        completed_at: datetime | None = None,
        path: Any = None,
    ) -> RunResult:
        """寫入（或更新）同一筆 snapshot，並附帶 ``run`` 事實。

        回傳的 ``RunResult`` 在失敗時也是安全的：呼叫端可以只看 ``saved``，
        monitor 不會因為記錄失敗而中止。
        """
        if not isinstance(payload, Mapping):
            return RunResult(saved=False, reason="payload is not a mapping")
        try:
            record = snapshot_from_payload(
                payload, snapshot_at=payload.get("as_of"))
        except SnapshotContractError as exc:
            return RunResult(saved=False, reason=str(exc))
        snapshot_id = str(record.get("snapshot_id") or "")
        try:
            record[RUN_KEY] = build_run_meta(
                payload, started_at=started_at, completed_at=completed_at)
        except SnapshotContractError as exc:
            return RunResult(saved=False, snapshot_id=snapshot_id,
                             reason=str(exc))
        record["run_digest"] = digest_of(record[RUN_KEY])
        try:
            result = self._saver(record) if path is None else None
        except Exception as exc:  # noqa: BLE001 - 記錄失敗不得中斷監控
            return RunResult(saved=False, snapshot_id=snapshot_id,
                             reason="store error: {}".format(exc))
        if result is None and path is not None:
            from fa.data import quote_repository

            result = quote_repository.save_snapshot(record, path)
        if result is None:
            return RunResult(saved=False, snapshot_id=snapshot_id,
                             reason="saver returned nothing")
        return RunResult(
            saved=bool(getattr(result, "saved", False)),
            snapshot_id=str(getattr(result, "snapshot_id", snapshot_id) or snapshot_id),
            is_valid=getattr(result, "is_valid", None),
            reason=str(getattr(result, "reason", "") or ""),
        )


def load_run(snapshot_id: str, path: Any = None) -> dict | None:
    """讀回一筆 run（重啟後仍可讀）；找不到回 ``None``。"""
    from fa.data import quote_repository

    record = quote_repository.load_snapshot(snapshot_id, path)
    if not isinstance(record, Mapping):
        return None
    run = record.get(RUN_KEY)
    if not isinstance(run, Mapping):
        payload = record.get("payload") or {}
        if isinstance(payload, Mapping):
            run = payload.get(RUN_KEY)
    return dict(run) if isinstance(run, Mapping) else None


__all__ = [
    "RUN_CONTRACT_VERSION",
    "RUN_KEY",
    "RUN_KIND",
    "RunRecorder",
    "RunResult",
    "build_run_meta",
    "load_run",
    "run_id_for",
]
