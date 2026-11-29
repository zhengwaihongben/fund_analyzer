# G 階段（G0–G6）— release manifest

G0–G6 的單一可追溯記錄：被 tag 的是哪個 commit、驗證數字、交付產物與已知限制。
格式對齊 [`release_manifest_v2.4.0.md`](release_manifest_v2.4.0.md)。

## 1. Source identity

| Item | Value |
| --- | --- |
| Tag | `g-stage-20261129` (annotated) |
| Peel | `git rev-list -n1 'g-stage-20261129^{commit}'` — 回傳的 commit 就是包含本文件的那個 commit。本文件隨 tag commit 一起被 tag，因此以 peel 結果自我指涉；ZIP 無法攜帶 `.git`，這個連結記在此處。 |
| Working tree at build | clean（`git status --porcelain` 空） |
| Baseline before P1 | `96f822f300f57b91ed5615defc961bafbe93d8f9`（G6 標記已接受） |

## 2. Commit chain

`v2.4.0`（見 `release_manifest_v2.4.0.md`）→ `f9e0625`（G5 接受與審查摘要）→
`ee106af`（G6 實作）→ `2ae77ba`（G6 審查 digest）→ `e3568d9`（G6 審查修正）→
`f21ac90`（G6 重切交付 digest）→ `96f822f`（G6 標記已接受）→ P1 交付 commit（本 manifest 所在）。

## 3. Verification

| Item | Value |
| --- | --- |
| Schema | `SCHEMA_VERSION = 11`（`fa/data/database/schema.py:17`；G4 的 `MIGRATION_011`） |
| Full suite | `Ran 1,959 tests in 634.597s` — `OK`（G6 實跑記錄，`g_evidence/G6_delivery.md` §6；P1 未重跑） |
| Test modules | 101（`Get-ChildItem tests -Filter test_*.py -Recurse`，2026-11-29 實測） |
| Production DB SHA-256 | `e713fb44ffad9d05b39a5401e97ba371c2f51d33ab5622c993c18283b4e94013`（唯讀量測，2026-11-29；與 G6 記錄相同） |
| compileall | `python -m compileall -q fa tests scripts fund_analyzer.py fund_analyzer_gui.py` → exit 0（G6 記錄） |

## 4. Artefacts

G 階段的交付 zip 都還在 `dist/`；以下是 2026-11-29 重新實測的 SHA-256。`dist/` 目前只保留
`MANIFEST_SHA256.txt`（另一批次的清單），G 階段各批的 digest 以
`docs/development/review_records/SHA256SUMS_G*.txt` 為版控記錄；本 manifest 是其摘要副本。

| Batch | File | SHA-256 |
| --- | --- | --- |
| G0 | `dist/fund_analyzer_G0_review.zip` | `8d15248b3e21c784f806d188c80ba555502f804914d5b8439b540d00a5401e77` |
| G1 | `dist/fund_analyzer_G1_review.zip` | `fc1e9fdc678105390ff62c8ad43e956bbbe762704abbc730d2a638e4530c7550` |
| G2 | `dist/fund_analyzer_G2_review.zip` | `387e7e845826e616a3b380290f1b731a4530fa297106776f66613fb3e5dbf0b7` |
| G3 | `dist/fund_analyzer_G3_review.zip` | `738bdec2c224f6871e7fdda7c46b1c9561508bc938ca02fc183e77b699b706e7` |
| G4 | `dist/fund_analyzer_G4_review.zip` | `18e0f90e76c5dff27ae8f88faa0be66f3c390a80567229b9d48308b86fc0340b` |
| G5 | `dist/fund_analyzer_G5_review.zip` | `0a8dd3f48c272bb5f5ea44af544e588f4b0cbdad867bd91bb898144dadae51d` |
| G6 | `dist/fund_analyzer_G6_review.zip` | `f9399ae04f752a1db4c04663da6fa3135ddcea79c11efd0b8178fd65bcbe534e` |

`dist/fund_analyzer_state_20261129_review.zip`（2026-11-29 審查用整樹包）不在 G0–G6 交付範圍，
其 digest 見交付訊息。

## 5. Known limits

各批次的已知限制見 `docs/development/backlog.md` §Stage G 與
`docs/development/g_evidence/G*.md` 的「已知限制」段。P1 只同步文件與階段狀態，
未改程式、測試、資料庫或既有交付 zip。

## 6. Reproduction

```powershell
git rev-list -n1 'g-stage-20261129^{commit}'
git describe --tags --exact-match HEAD      # g-stage-20261129
python -c "import zipfile;print(zipfile.ZipFile(r'dist/fund_analyzer_G6_review.zip').testzip())"
```
