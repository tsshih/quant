# EXP002A.6 — Stage B 資料問題與限制清單（最終結案版）

- **更新時間**：`2026-12-28T17:20:48+08:00`（Asia/Taipei）
- **最終 API 失敗／隔離／損毀數**：**`0` `FAILED`、`0` `QUARANTINED`、`0` `corrupt_gzip`、`0` `sha256_mismatch`、`0` `unexpected_2026_hits`**

---

## 1. 下載過程瞬態重試紀錄（均已自動恢復）

| `request_id` | 嘗試次數 | 最終狀態 | HTTP 狀態 | 完成時間 |
|---|---:|---|---:|---|
| `finmind_dividend_6156` | `2` | `SUCCEEDED_NON_EMPTY` | `200` | `2026-12-28T15:20:21+08:00` |
| `finmind_dividend_6283` | `2` | `SUCCEEDED_EMPTY` | `200` | `2026-12-28T15:41:25+08:00` |
| `finmind_dividend_6284` | `2` | `SUCCEEDED_NON_EMPTY` | `200` | `2026-12-28T15:42:09+08:00` |
| `finmind_dividend_6806` | `2` | `SUCCEEDED_NON_EMPTY` | `200` | `2026-12-28T16:38:51+08:00` |

> `SB-ACQ-001`（原進行中背景下載項目）：**已結案（`1,954 / 1,954` = `100.00%` 完成，`stage_b_cli validate` 回傳 `valid: true`）**。

---

## 2. 既有已知資料源限制（非本次下載錯誤）

1. **FinMind 無歷史修訂紀錄**：`TaiwanStockDividend` / `TaiwanStockCapitalReductionReferencePrice` 回傳當前狀態，無法追溯 API 歷史回溯修訂時間戳記。
2. **TWSE `TWTAUU` 缺乏減資比例與現金退還欄位**：官方減資表僅提供前後參考價，須於正規化階段搭配 FinMind（`172` 筆 `finmind_capred`）或公開資訊觀測站核實（如 `3481` 3 筆減資）。
3. **TPEx 無免費全市場歷史減資批次端點**：上櫃歷史減資仰賴 FinMind 逐檔查詢（已完成全數 `961` 檔普通股與 `2887I` 抓取）。
4. **公告時間戳記缺口**：部分官方表與 ETF 配息（如 `0050`）缺精確盤中公告分秒，下游正規化須遵守保守 PIT 可見時間契約。
5. **選配結算依賴未納入**：`2883B`、`3716`、`3717`（合計 `+6` requests / `+1,390` Stage A 列）維持預設排除；若未來擴大為全面板研究再以 `--include-optional-settlement` 補抓。
6. **既有 `AUDIT-EXP002A4-001` / `003`（非 Stage B Raw 阻斷）**：TWSE `MI_INDEX` 名稱回填非 PIT 與 Alternative 政策完整摘要落盤待後續補強。
7. **TRI 建構前待辦（對應 `TRI construction readiness: CONDITIONAL GO`）**：需完成正規化與跨源去重、`TWSE TWTB8U` 歷史面額變更交叉驗證（`AUDIT-1.2B-FINAL-001`），以及 8 檔存續合併主體（`2887, 2327, 2883, 2890, 2375, 4958, 6271, 2363`）之 `MERGER` / `identity_continuity_verified` 核對。

---

## 3. 未支援資料集（不在 EXP002A.6 範圍）

- 月營收、季財報、法說／MOPS 原始重大訊息 JSON 全文
- 正式 `total_return_prices` 全量建置
- EXP002B 動能因子與回測研究
- 2026 Holdout 任何行情或公司事件
