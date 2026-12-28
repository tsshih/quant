# EXP003B.2 — Prospective L3 Theme Database Prototype (Part B)

- **實作模組**：[part_b_theme_database.py](part_b_theme_database.py)
- **初始化資料庫**：`data/exp003b_2_foundation/theme_db/`（4 張不可變 Parquet + 初始空白成員快照 `snapshots/SNAP_INIT_V1/`）
- **匯出清單**：[theme_registry.csv](theme_registry.csv)（9 大初始前瞻主題 × 完整納入／排除／佐證／信心門檻／審查週期／過期政策／版本號）
- **合規聲明**：**零虛構真實股票名單（`evidence_count = 0`, `membership_revision_count = 0`）、零歷史回填、零 2026 holdout 行情存取。**

---

## 1. 四表版本化 Schema

| 資料表（Parquet） | 主鍵與版本機制 | 核心欄位與職責 |
|---|---|---|
| `theme_registry.parquet` | `theme_id` | 主題代碼、中英文名稱、狀態、`theme_created_at`（任何成員 `effective_from` 不得早於此日）、最新 `criteria_version`、預設 `confidence_threshold`、`review_frequency`、`expiration_policy` |
| `theme_criteria_revisions.parquet` | `(theme_id, criteria_version)` | 納入／排除條件、證據要求、信心門檻、審查週期與過期政策之不可變歷史版本 |
| `theme_evidence_registry.parquet` | `evidence_id` | 證據類型、來源 URL、`published_at`、`captured_at`、`expires_at`（支援過期淘汰）、`excerpt_hash`（SHA-256）、`license_class`（拒絕 `RESTRICTED_DO_NOT_SCRAPE` 自動註冊）、`is_primary_filing` |
| `theme_membership_revisions.parquet` | `(theme_id, issuer_id, effective_from, revision)` | `event_type`（`ADD`/`REMOVE`/`REVISE`/`REVOKE`）、`symbol`、`issuer_id`、`effective_from`/`effective_to`、`available_at`/`announcement_at`/`retrieved_at`、`membership_role`、`confidence`、`verification_status`、`evidence_ids_json`、`conflict_flag`、`criteria_version` |

---

## 2. 初始九大前瞻主題摘要（詳見 [theme_registry.csv](theme_registry.csv)）

| `theme_id` | `theme_code` | 名稱 | `confidence_threshold` | `review_frequency` | `expiration_policy` | `criteria_version` |
|---|---|---|---:|---|---|---:|
| `L3_CYBERSECURITY` | `CYBERSECURITY` | 資安 | `0.70` | `QUARTERLY` | `365d_evidence_ttl_requires_reverification` | `1` |
| `L3_SILICON_PHOTONICS` | `SILICON_PHOTONICS` | 矽光子 | `0.75` | `QUARTERLY` | `180d_evidence_ttl_fast_moving_tech` | `1` |
| `L3_OPTICAL_COMMUNICATION` | `OPTICAL_COMMUNICATION` | 光通訊 | `0.70` | `QUARTERLY` | `365d_evidence_ttl_requires_reverification` | `1` |
| `L3_THERMAL_MANAGEMENT` | `THERMAL_MANAGEMENT` | 散熱 | `0.70` | `QUARTERLY` | `270d_evidence_ttl_requires_reverification` | `1` |
| `L3_ADVANCED_PACKAGING` | `ADVANCED_PACKAGING` | 先進封裝 | `0.75` | `QUARTERLY` | `180d_evidence_ttl_fast_moving_tech` | `1` |
| `L3_ROBOTICS` | `ROBOTICS` | 機器人 | `0.70` | `QUARTERLY` | `270d_evidence_ttl_requires_reverification` | `1` |
| `L3_MEMORY` | `MEMORY` | 記憶體 | `0.75` | `QUARTERLY` | `365d_evidence_ttl_requires_reverification` | `1` |
| `L3_AI_SERVER` | `AI_SERVER` | AI 伺服器 | `0.70` | `QUARTERLY` | `180d_evidence_ttl_fast_moving_tech` | `1` |
| `L3_LEO_SATELLITE` | `LEO_SATELLITE` | 低軌衛星 | `0.75` | `QUARTERLY` | `270d_evidence_ttl_requires_reverification` | `1` |

---

## 3. 實作 API 與防禦性驗證

| 方法名稱 | 契約與內建防護 |
|---|---|
| `register_theme(...)` | 建立主題與 `criteria_version=1`，拒絕重複 `theme_id` 與無時區 `created_at` |
| `revise_theme_criteria(...)` | 附加新版本準則，保留舊版歷史不覆寫 |
| `register_evidence(...)` | 登記佐證與 SHA-256，**禁止 `RESTRICTED_DO_NOT_SCRAPE` 自動入庫** |
| `add_membership(...)` | **強制非空且已登記之 `evidence_ids`**；**禁止 `effective_from < theme_created_at` 回填**；允許 `available_at=None` 但絕不預設為已知 |
| `remove_membership(...)` | 附加 `REMOVE` 新版本並設定 `effective_to` 半開區間結束日 |
| `revise_membership(...)` | 支援 `REVISE`、`REVOKE`（撤回）、`conflict_flag`（衝突來源標記）、信心度與證據更新 |
| `get_theme_members(theme_id, as_of, ...)` | 嚴格依 `available_at <= as_of` 取最大 `revision`，預設排除 `conflict_flag=True`、信心未達標、已撤回及**全部佐證均已過期（`expires_at < as_of`）**之成員 |
| `get_symbol_themes(symbol, as_of, ...)` | 支援 **one-to-many** 多主題反查 |
| `get_membership_history(...)` | 回傳不可變修訂歷程（預設隱藏未知 `available_at` 與未來修訂） |
| `export_snapshot(...)` | 寫出不可變 Parquet + 含逐檔 SHA-256、`as_of`、`prev_snapshot_id` 之 `manifest.json`（禁止覆寫非空目錄） |
| `validate_snapshot(...)` | 逐檔核對 SHA-256、列數、零孤兒 `evidence_id`、零回填、零 `available_at > as_of` 洩漏 |

### 初始快照驗證結果
`SNAP_INIT_V1`（`as_of = 2026-12-28T16:00:01+08:00`）：**`valid: true`**、`theme_count = 9`、`evidence_count = 0`、`membership_revision_count = 0`。

### Synthetic 功能測試涵蓋（詳見 `test_exp003b_2_foundation.py`）
已完整驗證：一對多歸屬、來源衝突排除與查詢開關、遲到資訊（`available_at` 切換前不可見）、撤回（`REVOKE`）、修訂（`REVISE`）、拒絕無佐證名單與孤兒證據、拒絕早於 `theme_created_at` 回填、未知 `available_at` 隱藏、證據過期自動失效、快照匯出與**竄改檔案 SHA-256 偵測**。
