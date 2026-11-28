# -*- coding: utf-8 -*-
"""Verifiable research bundles (G6-1).

A bundle is a directory holding ``report.md``, ``charts/*.svg`` and
``manifest.json``; the manifest records the SHA-256 and size of every file, so a
reviewer can prove they received exactly what the application wrote.  Nothing in
this module talks to a database, runs a backtest or rewrites files.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "BundleError",
    "BundleExists",
    "BundleIntegrityError",
    "BundleFile",
    "BundleManifest",
    "MANIFEST_NAME",
    "BUNDLE_VERSION",
    "file_entry",
    "manifest_payload",
    "write_manifest",
    "read_manifest",
    "verify_bundle",
]

MANIFEST_NAME = "manifest.json"
BUNDLE_VERSION = 1


class BundleError(RuntimeError):
    """Base error for bundle writing and verification."""


class BundleExists(BundleError):
    """The target directory already exists and ``force`` was not given."""


class BundleIntegrityError(BundleError):
    """The bundle on disk does not match its manifest."""


@dataclass(frozen=True)
class BundleFile:
    relative_path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class BundleManifest:
    kind: str
    source_id: str
    created_at: str
    report: BundleFile
    charts: tuple[BundleFile, ...]
    run_ids: tuple[str, ...] = ()
    data_fingerprints: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    git_commit: str = ""
    schema_version: int = 0
    bundle_version: int = BUNDLE_VERSION
    extra: dict[str, Any] = field(default_factory=dict)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_entry(directory: Path, relative_path: str) -> BundleFile:
    """Describe one file inside ``directory`` (path relative, POSIX separators)."""
    path = Path(directory) / relative_path
    if not path.is_file():
        raise BundleError(f"找不到檔案：{relative_path}")
    return BundleFile(relative_path=relative_path, sha256=_sha256(path),
                      size=path.stat().st_size)


def _file_payload(item: BundleFile) -> dict[str, Any]:
    return {"relative_path": item.relative_path, "sha256": item.sha256,
            "size": item.size}


def manifest_payload(manifest: BundleManifest) -> dict[str, Any]:
    payload = {
        "bundle_version": manifest.bundle_version,
        "kind": manifest.kind,
        "source_id": manifest.source_id,
        "created_at": manifest.created_at,
        "git_commit": manifest.git_commit,
        "schema_version": manifest.schema_version,
        "report": _file_payload(manifest.report),
        "charts": [_file_payload(item) for item in manifest.charts],
        "run_ids": list(manifest.run_ids),
        "data_fingerprints": list(manifest.data_fingerprints),
        "warnings": list(manifest.warnings),
    }
    for key, value in manifest.extra.items():
        payload.setdefault(key, value)
    return payload


def write_manifest(directory: Path, manifest: BundleManifest) -> Path:
    """Write ``manifest.json`` with sorted keys and a trailing newline."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / MANIFEST_NAME
    text = json.dumps(manifest_payload(manifest), ensure_ascii=False,
                      indent=2, sort_keys=True) + "\n"
    target.write_text(text, encoding="utf-8", newline="\n")
    return target


def _file_from_payload(payload: Any, where: str) -> BundleFile:
    if not isinstance(payload, dict):
        raise BundleIntegrityError(f"{MANIFEST_NAME} 的 {where} 格式不正確")
    try:
        relative = str(payload["relative_path"])
        digest = str(payload["sha256"])
        size = int(payload["size"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BundleIntegrityError(f"{MANIFEST_NAME} 的 {where} 缺少欄位") from exc
    if not relative or relative.startswith("/") or ".." in Path(relative).parts:
        raise BundleIntegrityError(f"{MANIFEST_NAME} 的 {where} 路徑不合法：{relative}")
    if len(digest) != 64:
        raise BundleIntegrityError(f"{MANIFEST_NAME} 的 {where} SHA-256 格式不正確")
    return BundleFile(relative_path=relative, sha256=digest, size=size)


def read_manifest(directory: Path) -> BundleManifest:
    directory = Path(directory)
    path = directory / MANIFEST_NAME
    if not path.is_file():
        raise BundleIntegrityError(f"缺少 {MANIFEST_NAME}：{directory}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BundleIntegrityError(f"{MANIFEST_NAME} 無法解析：{exc}") from exc
    if not isinstance(payload, dict):
        raise BundleIntegrityError(f"{MANIFEST_NAME} 最外層必須是物件")
    version = payload.get("bundle_version")
    if version != BUNDLE_VERSION:
        raise BundleIntegrityError(f"不支援的 bundle_version：{version!r}")
    charts = payload.get("charts") or []
    if not isinstance(charts, list):
        raise BundleIntegrityError(f"{MANIFEST_NAME} 的 charts 必須是陣列")
    try:
        schema_version = int(payload.get("schema_version") or 0)
    except (TypeError, ValueError) as exc:
        raise BundleIntegrityError(
            f"{MANIFEST_NAME} 的 schema_version 不是整數："
            f"{payload.get('schema_version')!r}") from exc
    try:
        return BundleManifest(
            kind=str(payload["kind"]),
            source_id=str(payload["source_id"]),
            created_at=str(payload["created_at"]),
            report=_file_from_payload(payload.get("report"), "report"),
            charts=tuple(_file_from_payload(item, "charts") for item in charts),
            run_ids=tuple(str(item) for item in payload.get("run_ids") or ()),
            data_fingerprints=tuple(str(item) for item in
                                    payload.get("data_fingerprints") or ()),
            warnings=tuple(str(item) for item in payload.get("warnings") or ()),
            git_commit=str(payload.get("git_commit") or ""),
            schema_version=schema_version,
            bundle_version=BUNDLE_VERSION,
        )
    except KeyError as exc:
        raise BundleIntegrityError(f"{MANIFEST_NAME} 缺少欄位：{exc}") from exc


def _files(directory: Path) -> set[str]:
    return {path.relative_to(directory).as_posix()
            for path in directory.rglob("*") if path.is_file()}


def verify_bundle(directory: Path) -> BundleManifest:
    """Re-hash every file and reject missing, extra or modified content."""
    directory = Path(directory)
    if not directory.is_dir():
        raise BundleIntegrityError(f"找不到研究包目錄：{directory}")
    manifest = read_manifest(directory)
    described: Iterable[BundleFile] = (manifest.report, *manifest.charts)
    expected = {MANIFEST_NAME} | {item.relative_path for item in described}
    present = _files(directory)
    missing = sorted(expected - present)
    extra = sorted(present - expected)
    if missing:
        raise BundleIntegrityError(f"研究包缺少檔案：{', '.join(missing)}")
    if extra:
        raise BundleIntegrityError(f"研究包有未列入清單的檔案：{', '.join(extra)}")
    for item in described:
        path = directory / item.relative_path
        if path.stat().st_size != item.size:
            raise BundleIntegrityError(
                f"{item.relative_path} 大小不符（{path.stat().st_size} ≠ {item.size}）")
        if _sha256(path) != item.sha256:
            raise BundleIntegrityError(f"{item.relative_path} 的 SHA-256 不符")
    return manifest
