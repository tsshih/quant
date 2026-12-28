# EXP002A.6 — Stage B Provider Coverage Matrix 與完整性驗證報告（100% 完工）

- **報告產生時間**：`2026-12-28T17:20:48+08:00`（Asia/Taipei）
- **資料明細 CSV**：
  - [stage_b_coverage_summary.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_b_coverage_summary.csv)（完整 `1,954` 列）
  - [stage_b_event_inventory.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_b_event_inventory.csv)（完整 `1,954` 列，共 **`25,244`** 筆原始公司事件紀錄）
  - [stage_b_failed_requests.csv](file:///home/tsshih/mygits/quant/outputs/exp002a_6_stage_b/stage_b_failed_requests.csv)（`0` 列）

---

## 1. Provider / Dataset 覆蓋率矩陣（嚴格區分五種狀態）

| Provider | Dataset | Capabilities | `SUCCEEDED_NON_EMPTY` | `SUCCEEDED_EMPTY` *(權威空)* | `FAILED` | `NOT_FETCHED` | `QUARANTINED` | 總請求數 | 原始紀錄筆數 | 單檔筆數範圍 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `twse` | `twse_twt49u` | `CASH_DIVIDEND\|STOCK_DIVIDEND\|RIGHTS_ISSUE` | **`9`** | `0` | `0` | `0` | `0` | **`9`** | **`9,002`** | `781–1,358` |
| `twse` | `twse_twtauu` | `CAPITAL_REDUCTION` | **`9`** | `0` | `0` | `0` | `0` | **`9`** | **`242`** | `15–37` |
| `twse` | `twse_twtb8u` | `PAR_VALUE_CHANGE` | **`1`** | `0` | `0` | `0` | `0` | **`1`** | **`8`** | `8` |
| `tpex` | `tpex_exdailyq` | `CASH_DIVIDEND\|STOCK_DIVIDEND\|RIGHTS_ISSUE` | **`9`** | `0` | `0` | `0` | `0` | **`9`** | **`8,124`** | `534–1,250` |
| `finmind` | `finmind_split` | `STOCK_SPLIT\|REVERSE_SPLIT\|PAR_VALUE_CHANGE` | **`1`** | `0` | `0` | `0` | `0` | **`1`** | **`25`** | `25` |
| `finmind` | `finmind_dividend` | `CASH_DIVIDEND\|STOCK_DIVIDEND\|RIGHTS_ISSUE` | **`947`** | **`16`** | `0` | `0` | `0` | **`963`** | **`7,671`** | `0–29` |
| `finmind` | `finmind_capred` | `CAPITAL_REDUCTION` | **`140`** | **`822`** | `0` | `0` | `0` | **`962`** | **`172`** | `0–4` |
| **合計** | — | — | **`1,116`** | **`838`** | **`0`** | **`0`** | **`0`** | **`1,954`** | **`25,244`** | — |

> 註：絕不以 HTTP 200 自動判定 coverage complete；全部 `838` 筆 `SUCCEEDED_EMPTY` 皆經 JSON `status==200 & "success" in msg & data==[]` 權威驗證並標記 `is_empty_authoritative=true`。

---

## 2. 代表性關鍵標的覆蓋查核

| 標的 | 角色 | `finmind_dividend` 狀態 / 筆數 / 日期範圍 | `finmind_capred` 狀態 / 筆數 / 日期範圍 | `2026+` 筆數 |
|---|---|---|---|---:|
| **`0050`** | `BENCHMARK` | `SUCCEEDED_NON_EMPTY` / **`18`** 筆（`2017-02-14..2025-07-27`） | N/A（ETF 不抓減資） | `0` |
| **`0050` 分割** | `ALL_MARKET` (`finmind_split`) | `SUCCEEDED_NON_EMPTY` / 全市場 `25` 筆（含 **`2025-06-18` 1:4 分割 `188.65 -> 47.16`**） | — | `0` |
| **`2330`** | `UNIVERSE_CONSTITUENT` | `SUCCEEDED_NON_EMPTY` / **`29`** 筆（`2017-07-02..2025-12-17`） | `SUCCEEDED_EMPTY`（權威空） | `0` |
| **`2448`** | `UNIVERSE_CONSTITUENT` | `SUCCEEDED_NON_EMPTY` / **`2`** 筆（`2018-07-24..2019-07-23`） | `SUCCEEDED_EMPTY`（權威空） | `0` |
| **`3714`** | `UNIVERSE_CONSTITUENT`（承接 `2448`） | `SUCCEEDED_NON_EMPTY` / **`3`** 筆（`2022-06-22..2025-07-01`） | `SUCCEEDED_EMPTY`（權威空） | `0` |
| **`2888`** | `UNIVERSE_CONSTITUENT` | `SUCCEEDED_NON_EMPTY` / **`9`** 筆（`2017-08-04..2024-07-19`） | `SUCCEEDED_EMPTY`（權威空） | `0` |
| **`2887`** | `UNIVERSE_CONSTITUENT`（承接 `2888`） | `SUCCEEDED_NON_EMPTY` / **`14`** 筆（`2017-07-17..2025-08-18`） | `SUCCEEDED_EMPTY`（權威空） | `0` |
| **`2887I`** | `SETTLEMENT_ONLY`（`2888`） | `SUCCEEDED_EMPTY`（權威空；`2025-07-24..2025-12-31` 無配息） | `SUCCEEDED_EMPTY`（權威空） | `0` |
| **`3481`** | `UNIVERSE_CONSTITUENT` | `SUCCEEDED_NON_EMPTY` / **`7`** 筆（`2017-07-17..2025-05-28`） | `SUCCEEDED_NON_EMPTY` / **`3`** 筆（`2022-10-11..2024-08-26`） | `0` |

---

## 3. 終端併購證據與一般公司行動覆蓋嚴格分離

| 資料類別 | 來源 | 覆蓋狀態 | 說明 |
|---|---|---|---|
| 一般公司行動（股利／增資／分割／減資／面額變更） | TWSE `TWT49U`/`TWTAUU`/`TWTB8U`、TPEx `exDailyQ`、FinMind | **`1,954 / 1,954`（`100.00%`）完成** | 落地於 `data/exp002a_stage_b/raw/`（`1,116` non-empty + `838` 權威空） |
| 終端併購／下市／換股修訂證據（`2448`, `2888` 及其他 `22` 檔） | [terminal_event_revisions.csv](file:///home/tsshih/mygits/quant/docs/audit/terminal_event_revisions.csv) | **獨立唯讀證據（`49` 列 / `24` 檔：`20` 研究期 + `4` 2026 Holdout）** | **不混充一般 corporate action provider coverage**，不得將最終條款回填至初始公告 `available_at` |

---

## 4. Section 5 完整性檢核結果（全數 `1,954 / 1,954` 通過）

| 檢核項目 | 實測結果 | 狀態 |
|---|---|---|
| 重複 manifest `request_id` / `dedup_key` | `0` / `0` | **PASS** |
| 重複 non-empty 回應 SHA-256 | `0`（`{}`） | **PASS** |
| 損毀 gzip 檔案 | `0` | **PASS** |
| SHA-256 不符 | `0` | **PASS** |
| Schema drift | `0` | **PASS** |
| 異常 `>= 2026-01-01` 紀錄 | **`0`**（`[]`） | **PASS** |
| 前導零 `"0050"` / 特別股 `"2887I"` 保留 | `true` / `true` | **PASS** |
| Stage A raw & processed 指紋比對 | **`unchanged: true`**（`4,505` raw files / `667,255,784` bytes / `12` parquets，`0` mismatch） | **PASS** |
