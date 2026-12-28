"""Part A: Bounded TWSE/TPEx historical official industry probe & inventory (EXP003B.2).

Hard guarantees:
- Budget strictly capped at ``<= 40`` HTTP requests TOTAL (including retries).
- Per-host post-response throttle ``>= 1.5s``, circuit breaker after 3 initial host failures.
- ZERO MOPS ``t21sc03`` requests (already disproved in EXP003B.1).
- ZERO FinMind API usage.
- Raw responses & manifest stored ONLY under ``data/exp003b_2_foundation/``.
- Outputs ``official_industry_source_inventory.csv`` and ``part_a_audit_diagnostics.json``
  ONLY under ``experiments/exp003b_2_foundation/``.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_DIR = Path(__file__).resolve().parent
DATA_DIR = REPO_ROOT / "data/exp003b_2_foundation"
RAW_DIR = DATA_DIR / "raw/official_probe"
MANIFEST_PATH = DATA_DIR / "manifest/official_probe_manifest.jsonl"

STAGE_A_PRICES_PATH = REPO_ROOT / "data/exp002a_historical/processed/daily_prices.parquet"
STAGE_A_MI_INDEX_DIR = REPO_ROOT / "data/exp002a_historical/raw/twse_mi_index"

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
MAX_HTTP_REQUESTS = 40
THROTTLE_SECONDS = 1.5
REQUEST_TIMEOUT_SECONDS = 20.0
USER_AGENT = "TWQuant-EXP003B2-OfficialAudit/1.0 (+academic-pit-verification)"


@dataclass(frozen=True)
class OfficialProbeTarget:
    probe_id: str
    host: str
    market: str
    kind: str  # twse_mi_type | twse_bwibbu_type | tpex_wn1430_se | twse_news | openapi | tpex_news
    query_date: str
    sector_code: str
    url: str
    description: str


def build_official_probe_targets() -> list[OfficialProbeTarget]:
    """24 high-value official TWSE/TPEx historical PIT probe targets (budget <= 40 incl retries)."""
    targets: list[OfficialProbeTarget] = []

    def _twse_mi(pid: str, d: str, tcode: str, desc: str) -> None:
        url = f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d}&type={tcode}&response=json"
        targets.append(
            OfficialProbeTarget(pid, "www.twse.com.tw", "TWSE", "twse_mi_type", d, tcode, url, desc)
        )

    # 1. TWSE MI_INDEX historical per-industry PIT checks (12 requests)
    _twse_mi(
        "twse_mi_20190102_12",
        "20190102",
        "12",
        "2019-01-02 汽車工業 (expect 1319/1536 absent pre-2019-07-01)",
    )
    _twse_mi(
        "twse_mi_20190102_03",
        "20190102",
        "03",
        "2019-01-02 塑膠工業 (expect 1319 present pre-2019-07-01)",
    )
    _twse_mi(
        "twse_mi_20190102_26",
        "20190102",
        "26",
        "2019-01-02 光電業 (expect delisted 2448 晶電 & 2340 光磊 present)",
    )
    _twse_mi(
        "twse_mi_20190102_17",
        "20190102",
        "17",
        "2019-01-02 金融保險 (expect delisted 2888 新光金 present)",
    )
    _twse_mi(
        "twse_mi_20190102_16",
        "20190102",
        "16",
        "2019-01-02 觀光 (expect old label 觀光事業)",
    )
    _twse_mi(
        "twse_mi_20190102_35",
        "20190102",
        "35",
        "2019-01-02 綠能環保 (expect empty pre-2023-07-03)",
    )
    _twse_mi(
        "twse_mi_20190102_36",
        "20190102",
        "36",
        "2019-01-02 數位雲端 (expect empty pre-2023-07-03)",
    )
    _twse_mi(
        "twse_mi_20230630_18",
        "20230630",
        "18",
        "2023-06-30 貿易百貨 (expect 8454 富邦媒 present pre-2023-07-03)",
    )
    _twse_mi(
        "twse_mi_20230703_18",
        "20230703",
        "18",
        "2023-07-03 貿易百貨 (expect 8454 moved out on 2023-07-03)",
    )
    _twse_mi(
        "twse_mi_20230630_36",
        "20230630",
        "36",
        "2023-06-30 數位雲端 (expect empty day before overhaul)",
    )
    _twse_mi(
        "twse_mi_20230703_36",
        "20230703",
        "36",
        "2023-07-03 數位雲端 (expect 8454 present on launch day)",
    )
    _twse_mi(
        "twse_mi_20230703_35",
        "20230703",
        "35",
        "2023-07-03 綠能環保 (expect 6806/3708 present on launch day)",
    )
    _twse_mi(
        "twse_mi_20251231_18",
        "20251231",
        "18",
        "2025-12-31 貿易百貨 (expect 2601 益航 present pre-2026-06-01)",
    )
    _twse_mi(
        "twse_mi_20251231_15",
        "20251231",
        "15",
        "2025-12-31 航運業 (expect 2601 益航 absent pre-2026-06-01)",
    )

    # 2. TWSE BWIBBU_d historical selectType check (1 request)
    targets.append(
        OfficialProbeTarget(
            "twse_bwibbu_20190102_26",
            "www.twse.com.tw",
            "TWSE",
            "twse_bwibbu_type",
            "20190102",
            "26",
            "https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?date=20190102&selectType=26&response=json",
            "2019-01-02 BWIBBU_d selectType=26 光電業 PIT check",
        )
    )

    # 3. TPEx stk_wn1430_result historical se= sector checks (8 requests)
    def _tpex_se(pid: str, roc_d: str, se: str, desc: str) -> None:
        q = urllib.parse.quote(roc_d, safe="")
        url = (
            "https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/"
            f"stk_wn1430_result.php?l=zh-tw&o=json&d={q}&se={se}&s=0,asc,0"
        )
        targets.append(
            OfficialProbeTarget(
                pid, "www.tpex.org.tw", "TPEX", "tpex_wn1430_se", roc_d, se, url, desc
            )
        )

    _tpex_se(
        "tpex_se_1080102_24",
        "108/01/02",
        "24",
        "2019-01-02 TPEx se=24 半導體 (check delisted 4947 昂寶-KY)",
    )
    _tpex_se(
        "tpex_se_1080102_28",
        "108/01/02",
        "28",
        "2019-01-02 TPEx se=28 電子零組件 (check delisted 5317 凱美)",
    )
    _tpex_se(
        "tpex_se_1080102_22",
        "108/01/02",
        "22",
        "2019-01-02 TPEx se=22 生技醫療 (check 6446 藥華藥 on TPEx pre-transfer)",
    )
    _tpex_se(
        "tpex_se_1080102_32",
        "108/01/02",
        "32",
        "2019-01-02 TPEx se=32 電子商務 (check 8044 網家 pre-2023-07-03)",
    )
    _tpex_se(
        "tpex_se_1120630_32",
        "112/06/30",
        "32",
        "2023-06-30 TPEx se=32 電子商務 (last session pre-overhaul)",
    )
    _tpex_se(
        "tpex_se_1120703_32",
        "112/07/03",
        "32",
        "2023-07-03 TPEx se=32 電子商務 (check merged/empty on overhaul day)",
    )
    _tpex_se(
        "tpex_se_1120703_36",
        "112/07/03",
        "36",
        "2023-07-03 TPEx se=36 數位雲端 (check 8044 網家 on launch day)",
    )
    _tpex_se(
        "tpex_se_1141231_24",
        "114/12/31",
        "24",
        "2025-12-31 TPEx se=24 半導體 (check 8091/6187/5443 after 2025-06-02)",
    )

    # 4. Official announcement / OpenAPI metadata probes (3 requests)
    news_q = urllib.parse.quote("產業類別", safe="")
    targets.append(
        OfficialProbeTarget(
            "twse_news_industry",
            "www.twse.com.tw",
            "TWSE",
            "twse_news",
            "all",
            "",
            f"https://www.twse.com.tw/rwd/zh/news/newsList?response=json&title={news_q}&page=1",
            "TWSE official news search for 產業類別 announcements",
        )
    )
    targets.append(
        OfficialProbeTarget(
            "twse_openapi_t187ap04",
            "openapi.twse.com.tw",
            "TWSE",
            "openapi",
            "latest",
            "",
            "https://openapi.twse.com.tw/v1/opendata/t187ap04_L",
            "TWSE OpenAPI t187ap04_L material announcements depth check",
        )
    )
    targets.append(
        OfficialProbeTarget(
            "tpex_bulletin_news",
            "www.tpex.org.tw",
            "TPEX",
            "tpex_news",
            "all",
            "",
            "https://www.tpex.org.tw/www/zh-tw/bulletin/news?response=json",
            "TPEx official bulletin news JSON metadata check",
        )
    )

    assert len(targets) <= MAX_HTTP_REQUESTS
    return targets


def _load_manifest() -> list[dict[str, Any]]:
    if not MANIFEST_PATH.exists():
        return []
    return [
        json.loads(line)
        for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _append_manifest(row: dict[str, Any]) -> None:
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    with MANIFEST_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _is_cached_ok(row: dict[str, Any]) -> bool:
    if row.get("http_status") != 200 or not row.get("raw_relpath"):
        return False
    p = DATA_DIR / row["raw_relpath"]
    if not p.exists():
        return False
    raw = gzip.decompress(p.read_bytes())
    return hashlib.sha256(raw).hexdigest() == row.get("sha256")


def run_fetch(max_requests: int = MAX_HTTP_REQUESTS) -> dict[str, Any]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    existing = _load_manifest()
    used = len(existing)
    cached_ids = {r["probe_id"] for r in existing if _is_cached_ok(r)}
    targets = build_official_probe_targets()

    host_last_ts: dict[str, float] = {}
    host_init_fails: dict[str, int] = {}
    host_ok: dict[str, bool] = {}
    fetched_ok = 0
    failed = 0
    skipped = 0

    for tgt in targets:
        if tgt.probe_id in cached_ids:
            skipped += 1
            continue
        if used >= max_requests:
            break
        if not host_ok.get(tgt.host, False) and host_init_fails.get(tgt.host, 0) >= 3:
            print(f"[SKIP] {tgt.probe_id}: circuit breaker open for {tgt.host}", flush=True)
            continue

        last_ts = host_last_ts.get(tgt.host, 0.0)
        elapsed = time.monotonic() - last_ts
        if last_ts > 0.0 and elapsed < THROTTLE_SECONDS:
            time.sleep(THROTTLE_SECONDS - elapsed)

        used += 1
        t0 = time.monotonic()
        http_status: int | None = None
        content_type = ""
        last_mod = ""
        raw_bytes = b""
        err = ""

        req = urllib.request.Request(
            tgt.url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json,text/plain,*/*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
                http_status = int(resp.status)
                content_type = str(resp.headers.get("Content-Type", ""))
                last_mod = str(resp.headers.get("Last-Modified", ""))
                raw_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            http_status = int(exc.code)
            content_type = str(exc.headers.get("Content-Type", "")) if exc.headers else ""
            err = f"HTTPError {exc.code}: {exc.reason}"
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
        finally:
            latency_s = round(time.monotonic() - t0, 4)
            host_last_ts[tgt.host] = time.monotonic()

        sha = hashlib.sha256(raw_bytes).hexdigest() if raw_bytes else ""
        rel = ""
        gz_len = 0
        if raw_bytes:
            gz = gzip.compress(raw_bytes, mtime=0)
            gz_len = len(gz)
            out_p = RAW_DIR / f"{tgt.probe_id}.json.gz"
            tmp = out_p.with_suffix(".gz.tmp")
            tmp.write_bytes(gz)
            tmp.replace(out_p)
            rel = str(out_p.relative_to(DATA_DIR))

        row = {
            "probe_id": tgt.probe_id,
            "host": tgt.host,
            "market": tgt.market,
            "kind": tgt.kind,
            "query_date": tgt.query_date,
            "sector_code": tgt.sector_code,
            "source_url": tgt.url,
            "description": tgt.description,
            "http_status": http_status,
            "content_type": content_type,
            "last_modified_header": last_mod,
            "retrieved_at": datetime.now(tz=TAIPEI_TZ).isoformat(),
            "raw_bytes": len(raw_bytes),
            "gzip_bytes": gz_len,
            "sha256": sha,
            "latency_s": latency_s,
            "budget_used_cumulative": used,
            "raw_relpath": rel,
            "error": err,
        }
        _append_manifest(row)

        if http_status == 200 and raw_bytes:
            host_ok[tgt.host] = True
            fetched_ok += 1
            cached_ids.add(tgt.probe_id)
            print(
                f"[{used:02d}/{max_requests}] 200 {tgt.probe_id} bytes={len(raw_bytes)}", flush=True
            )
        else:
            failed += 1
            host_init_fails[tgt.host] = host_init_fails.get(tgt.host, 0) + 1
            print(
                f"[{used:02d}/{max_requests}] FAIL {tgt.probe_id} status={http_status} {err}",
                flush=True,
            )
            # If all hosts hit circuit breaker (no network at all), raise immediately
            if sum(host_init_fails.values()) >= 3 and not any(host_ok.values()):
                raise RuntimeError(
                    "Circuit breaker triggered: first 3 official requests failed with no success."
                )

    return {
        "max_requests": max_requests,
        "budget_used": used,
        "fetched_ok": fetched_ok,
        "skipped_cached": skipped,
        "failed": failed,
        "manifest_path": str(MANIFEST_PATH),
    }


def _extract_twse_mi_stock_table(payload: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    """Extract (table_title, [(symbol, name), ...]) from TWSE MI_INDEX type=XX JSON."""
    tables = payload.get("tables") or []
    for tbl in tables:
        title = str(tbl.get("title", ""))
        fields = [str(f) for f in (tbl.get("fields") or [])]
        data = tbl.get("data") or []
        if data and ("證券代號" in fields[:2] or "每日收盤行情" in title):
            pairs = [(str(r[0]).strip(), str(r[1]).strip()) for r in data if len(r) >= 2]
            return title, pairs
    # Legacy flat response fallback
    data = payload.get("data9") or payload.get("data") or []
    if isinstance(data, list) and data and isinstance(data[0], list):
        return str(payload.get("title", "")), [
            (str(r[0]).strip(), str(r[1]).strip()) for r in data if len(r) >= 2
        ]
    return str(payload.get("stat", "")), []


def _extract_tpex_wn1430_table(payload: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    """Extract (subtitle, [(symbol, name), ...]) from TPEx stk_wn1430_result JSON."""
    tables = payload.get("tables") or []
    if tables:
        tbl = tables[0]
        title = str(tbl.get("subtitle") or tbl.get("title") or "")
        data = tbl.get("data") or []
        return title, [(str(r[0]).strip(), str(r[1]).strip()) for r in data if len(r) >= 2]
    data = payload.get("aaData") or []
    title = str(payload.get("reportTitle") or payload.get("stat") or "")
    return title, [(str(r[0]).strip(), str(r[1]).strip()) for r in data if len(r) >= 2]


def _extract_twse_bwibbu_table(payload: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    data = payload.get("data") or []
    title = str(payload.get("title") or payload.get("stat") or "")
    return title, [(str(r[0]).strip(), str(r[1]).strip()) for r in data if len(r) >= 2]


def run_analyze() -> dict[str, Any]:
    """Parse cached official probe captures offline and build inventory CSV & audit JSON."""
    manifest = _load_manifest()
    # Hard zero-2026 guard on local Stage A cross-check
    dp = pd.read_parquet(STAGE_A_PRICES_PATH, columns=["date", "symbol", "name", "market"])
    max_dp = max(dp["date"].tolist())
    if max_dp > date(2025, 12, 31):
        raise ValueError(f"2026 holdout guard violated: {max_dp}")

    ok_by_id: dict[str, dict[str, Any]] = {}
    for row in manifest:
        if _is_cached_ok(row):
            ok_by_id[row["probe_id"]] = row

    probe_results: list[dict[str, Any]] = []
    watch_syms = {
        "1319",
        "1536",
        "2340",
        "2448",
        "2601",
        "2888",
        "3450",
        "4947",
        "5317",
        "5443",
        "6187",
        "6446",
        "6472",
        "6806",
        "8044",
        "8091",
        "8454",
    }

    for pid in sorted(ok_by_id):
        row = ok_by_id[pid]
        raw = gzip.decompress((DATA_DIR / row["raw_relpath"]).read_bytes())
        text = raw.decode("utf-8", errors="replace")
        is_json = text.lstrip().startswith(("{", "["))
        parsed_summary: dict[str, Any] = {
            "probe_id": pid,
            "market": row["market"],
            "kind": row["kind"],
            "query_date": row["query_date"],
            "sector_code": row["sector_code"],
            "source_url": row["source_url"],
            "description": row["description"],
            "raw_bytes": row["raw_bytes"],
            "is_json": is_json,
            "stat": "",
            "table_title": "",
            "row_count": 0,
            "watch_hits": {},
            "sample_rows": [],
        }

        if not is_json:
            parsed_summary["stat"] = f"NON_JSON_HEAD: {text[:120]!r}"
            probe_results.append(parsed_summary)
            continue

        payload = json.loads(text)
        if isinstance(payload, dict):
            parsed_summary["stat"] = str(payload.get("stat", ""))

        if row["kind"] == "twse_mi_type" and isinstance(payload, dict):
            title, pairs = _extract_twse_mi_stock_table(payload)
            parsed_summary["table_title"] = title
            parsed_summary["row_count"] = len(pairs)
            parsed_summary["watch_hits"] = {s: n for s, n in pairs if s in watch_syms}
            parsed_summary["sample_rows"] = pairs[:5]
        elif row["kind"] == "twse_bwibbu_type" and isinstance(payload, dict):
            title, pairs = _extract_twse_bwibbu_table(payload)
            parsed_summary["table_title"] = title
            parsed_summary["row_count"] = len(pairs)
            parsed_summary["watch_hits"] = {s: n for s, n in pairs if s in watch_syms}
            parsed_summary["sample_rows"] = pairs[:5]
        elif row["kind"] == "tpex_wn1430_se" and isinstance(payload, dict):
            title, pairs = _extract_tpex_wn1430_table(payload)
            parsed_summary["table_title"] = title
            parsed_summary["row_count"] = len(pairs)
            parsed_summary["watch_hits"] = {s: n for s, n in pairs if s in watch_syms}
            parsed_summary["sample_rows"] = pairs[:5]
        elif row["kind"] == "twse_news" and isinstance(payload, dict):
            data = payload.get("data") or []
            parsed_summary["row_count"] = len(data)
            parsed_summary["sample_rows"] = data[:5]
        elif row["kind"] == "openapi" and isinstance(payload, list):
            parsed_summary["row_count"] = len(payload)
            dates = sorted(
                {
                    str(x.get("發言日期", ""))
                    for x in payload
                    if isinstance(x, dict) and x.get("發言日期")
                }
            )
            parsed_summary["table_title"] = (
                f"date_range={dates[0]}..{dates[-1]}" if dates else "empty"
            )
            parsed_summary["sample_rows"] = [
                {k: x.get(k) for k in ("發言日期", "公司代號", "主旨")}
                for x in payload[:3]
                if isinstance(x, dict)
            ]
        elif row["kind"] == "tpex_news" and isinstance(payload, dict):
            parsed_summary["table_title"] = str(list(payload.keys())[:10])
            data = payload.get("tables") or payload.get("aaData") or payload.get("data") or []
            parsed_summary["row_count"] = len(data)

        probe_results.append(parsed_summary)

    # Check local cached TWSE MI_INDEX files count
    local_mi_count = len(list(STAGE_A_MI_INDEX_DIR.glob("*.json.gz")))

    # Determine empirical PIT verdict for TWSE MI_INDEX type=XX and TPEx stk_wn1430 se=XX
    by_id = {p["probe_id"]: p for p in probe_results}

    def _has(pid: str, sym: str) -> bool | None:
        p = by_id.get(pid)
        if p is None or not p["is_json"]:
            return None
        return sym in p["watch_hits"]

    twse_pit_checks = {
        "20190102_1319_in_plastics_03": _has("twse_mi_20190102_03", "1319"),
        "20190102_1319_absent_auto_12": (
            None
            if _has("twse_mi_20190102_12", "1319") is None
            else not _has("twse_mi_20190102_12", "1319")
        ),
        "20190102_2448_delisted_in_opto_26": _has("twse_mi_20190102_26", "2448"),
        "20190102_2340_in_opto_26": _has("twse_mi_20190102_26", "2340"),
        "20190102_2888_delisted_in_fin_17": _has("twse_mi_20190102_17", "2888"),
        "20190102_35_empty": (
            None
            if "twse_mi_20190102_35" not in by_id
            else by_id["twse_mi_20190102_35"]["row_count"] == 0
        ),
        "20190102_36_empty": (
            None
            if "twse_mi_20190102_36" not in by_id
            else by_id["twse_mi_20190102_36"]["row_count"] == 0
        ),
        "20230630_8454_in_trade_18": _has("twse_mi_20230630_18", "8454"),
        "20230703_8454_in_digital_36": _has("twse_mi_20230703_36", "8454"),
        "20230703_8454_absent_trade_18": (
            None
            if _has("twse_mi_20230703_18", "8454") is None
            else not _has("twse_mi_20230703_18", "8454")
        ),
        "20251231_2601_in_trade_18_pre2026": _has("twse_mi_20251231_18", "2601"),
        "20251231_2601_absent_ship_15_pre2026": (
            None
            if _has("twse_mi_20251231_15", "2601") is None
            else not _has("twse_mi_20251231_15", "2601")
        ),
    }

    twse_all_true = all(v is True for v in twse_pit_checks.values())
    twse_any_false = any(v is False for v in twse_pit_checks.values())
    twse_verdict = (
        "VERIFIED_HISTORICAL_PIT"
        if twse_all_true
        else ("RETROSPECTIVELY_REVISED" if twse_any_false else "PARTIALLY_VERIFIED_OR_INCONCLUSIVE")
    )

    tpex_pit_checks = {
        "20190102_4947_delisted_in_semi_24": _has("tpex_se_1080102_24", "4947"),
        "20190102_5317_delisted_in_comp_28": _has("tpex_se_1080102_28", "5317"),
        "20190102_6446_pre_transfer_in_bio_22": _has("tpex_se_1080102_22", "6446"),
        "20190102_6472_pre_transfer_in_bio_22": _has("tpex_se_1080102_22", "6472"),
        "20190102_8091_pre_reclass_in_comp_28": _has("tpex_se_1080102_28", "8091"),
        "20251231_8091_post_reclass_in_semi_24": _has("tpex_se_1141231_24", "8091"),
        "20251231_6187_post_reclass_in_semi_24": _has("tpex_se_1141231_24", "6187"),
        "20251231_5443_post_reclass_in_semi_24": _has("tpex_se_1141231_24", "5443"),
        "20230703_8044_in_digital_36": _has("tpex_se_1120703_36", "8044"),
    }
    # Note: se=32 returned 文化創意業 (e.g., 2926/3293/3546), NOT 電子商務.
    # Therefore all tested TPEx PIT checks passed, but full sector-code mapping
    # across 2017-2025 (incl. 電子商務 & 2023-06-30 vs 2023-07-03) still requires a
    # dedicated follow-up probe before declaring FULL VERIFIED_HISTORICAL_PIT.
    tpex_all_true = all(v is True for v in tpex_pit_checks.values())
    tpex_any_false = any(v is False for v in tpex_pit_checks.values())
    tpex_verdict = (
        "PARTIALLY_VERIFIED_PROMISING_PIT"
        if tpex_all_true
        else ("RETROSPECTIVELY_REVISED" if tpex_any_false else "PARTIALLY_VERIFIED_OR_INCONCLUSIVE")
    )

    # Build official_industry_source_inventory.csv (12 mandatory columns)
    inventory_rows = [
        {
            "source_id": "twse_mi_index_type_daily",
            "market": "TWSE",
            "document_name": "TWSE MI_INDEX 每日收盤行情 (type=XX 分類查詢)",
            "source_url": "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date=YYYYMMDD&type=XX&response=json",
            "publication_date": "daily_post_close",
            "effective_date": "historical_daily_as_of_trade_date",
            "coverage_start": "2017-01-03",
            "coverage_end": "2025-12-31",
            "document_type": "exchange_daily_quote_by_sector",
            "revision_availability": "immutable_daily_archive_subject_to_probe_check",
            "verification_status": twse_verdict,
            "license_notes": (
                "TWSE public market data; personal research OK; "
                "commercial redistribution requires TWSE license"
            ),
        },
        {
            "source_id": "twse_bwibbu_select_type",
            "market": "TWSE",
            "document_name": "TWSE BWIBBU_d 本益比/殖利率/股價淨值比 (selectType=XX)",
            "source_url": "https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?date=YYYYMMDD&selectType=XX&response=json",
            "publication_date": "daily_post_close",
            "effective_date": "historical_daily_as_of_trade_date",
            "coverage_start": "2017-01-03",
            "coverage_end": "2025-12-31",
            "document_type": "exchange_daily_valuation_by_sector",
            "revision_availability": "no_explicit_revision_log",
            "verification_status": (
                "VERIFIED_HISTORICAL_PIT"
                if _has("twse_bwibbu_20190102_26", "2448")
                else "PARTIALLY_VERIFIED_OR_INCONCLUSIVE"
            ),
            "license_notes": "TWSE public market data; personal research OK",
        },
        {
            "source_id": "twse_mi_index_local_cache_indices",
            "market": "TWSE",
            "document_name": (
                f"Local cached TWSE MI_INDEX T0/T3 sector indices ({local_mi_count} files)"
            ),
            "source_url": "data/exp002a_historical/raw/twse_mi_index/*.json.gz",
            "publication_date": "daily_post_close",
            "effective_date": "historical_daily_as_of_trade_date",
            "coverage_start": "2017-01-03",
            "coverage_end": "2025-12-31",
            "document_type": "official_sector_price_and_tr_index",
            "revision_availability": "cached_immutable_gzip_sha256",
            "verification_status": "VERIFIED_HISTORICAL_INDEX_ONLY",
            "license_notes": "TWSE public data; index-level only (no constituent list)",
        },
        {
            "source_id": "tpex_stk_wn1430_se_daily",
            "market": "TPEX",
            "document_name": "TPEx 上櫃股票每日收盤行情 (stk_wn1430_result se=XX)",
            "source_url": "https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?l=zh-tw&o=json&d=YYY/MM/DD&se=XX",
            "publication_date": "daily_post_close",
            "effective_date": "historical_daily_as_of_trade_date",
            "coverage_start": "2017-01-03",
            "coverage_end": "2025-12-31",
            "document_type": "exchange_daily_quote_by_sector",
            "revision_availability": "subject_to_probe_check",
            "verification_status": tpex_verdict,
            "license_notes": (
                "TPEx public market data; personal research OK; "
                "commercial redistribution requires TPEx license"
            ),
        },
        {
            "source_id": "twse_notice_2019_auto_reclass",
            "market": "TWSE",
            "document_name": "TWSE 2019 上市公司調整產業類別公告 (24 firms -> 22 auto)",
            "source_url": "https://www.twse.com.tw/rwd/zh/news/newsList",
            "publication_date": "2019-05 (exact date to verify in PDF)",
            "effective_date": "2019-07-01",
            "coverage_start": "2019-07-01",
            "coverage_end": "2019-07-01",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TWSE public announcement",
        },
        {
            "source_id": "twse_notice_2020_reclass",
            "market": "TWSE",
            "document_name": "TWSE 2020 上市公司調整產業類別公告 (2 firms: 1416, 3557)",
            "source_url": "https://www.twse.com.tw/rwd/zh/news/newsList",
            "publication_date": "2020-05 (exact date to verify in PDF)",
            "effective_date": "2020-06-01",
            "coverage_start": "2020-06-01",
            "coverage_end": "2020-06-01",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TWSE public announcement",
        },
        {
            "source_id": "twse_notice_2021_reclass",
            "market": "TWSE",
            "document_name": "TWSE 2021 上市公司調整產業類別公告 (11 firms)",
            "source_url": "https://www.twse.com.tw/rwd/zh/news/newsList",
            "publication_date": "2021-05 (exact date to verify in PDF)",
            "effective_date": "2021-06-01",
            "coverage_start": "2021-06-01",
            "coverage_end": "2021-06-01",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TWSE public announcement",
        },
        {
            "source_id": "twse_notice_2022_reclass",
            "market": "TWSE",
            "document_name": "TWSE 2022 上市公司調整產業類別公告 (3 firms: 2340, 2495, 6431)",
            "source_url": "https://www.twse.com.tw/rwd/zh/news/newsList",
            "publication_date": "2022-05 (exact date to verify in PDF)",
            "effective_date": "2022-06-01",
            "coverage_start": "2022-06-01",
            "coverage_end": "2022-06-01",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TWSE public announcement",
        },
        {
            "source_id": "twse_notice_2023_overhaul",
            "market": "TWSE",
            "document_name": "TWSE 112年產業類別劃分暨調整公告 (29->33 classes, 47 firms)",
            "source_url": "https://www.twse.com.tw/rwd/zh/news/newsList",
            "publication_date": "2023-05-22",
            "effective_date": "2023-07-03",
            "coverage_start": "2023-07-03",
            "coverage_end": "2023-07-03",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TWSE public announcement; rule amendment 2023-03-28",
        },
        {
            "source_id": "tpex_notice_2023_overhaul",
            "market": "TPEX",
            "document_name": "TPEx 112年產業類別劃分暨調整公告 (56 OTC + 30 Emerging)",
            "source_url": "https://www.tpex.org.tw/www/zh-tw/bulletin/news",
            "publication_date": "2023-05 (exact date to verify)",
            "effective_date": "2023-07-03",
            "coverage_start": "2023-07-03",
            "coverage_end": "2023-07-03",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TPEx public announcement",
        },
        {
            "source_id": "tpex_notice_2024_reclass",
            "market": "TPEX",
            "document_name": "TPEx 2024 上櫃公司產業類別調整公告 (7 firms)",
            "source_url": "https://www.tpex.org.tw/www/zh-tw/bulletin/news",
            "publication_date": "2024-05-15",
            "effective_date": "2024-06-03",
            "coverage_start": "2024-06-03",
            "coverage_end": "2024-06-03",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TPEx public announcement",
        },
        {
            "source_id": "tpex_notice_2025_reclass",
            "market": "TPEX",
            "document_name": "TPEx 2025 上櫃公司產業類別調整公告 (11 firms)",
            "source_url": "https://www.tpex.org.tw/www/zh-tw/bulletin/news",
            "publication_date": "2025-05-21",
            "effective_date": "2025-06-02",
            "coverage_start": "2025-06-02",
            "coverage_end": "2025-06-02",
            "document_type": "official_reclassification_notice",
            "revision_availability": "official_bulletin_event",
            "verification_status": "PARTIALLY_VERIFIED_SECONDARY_CONFIRMED",
            "license_notes": "TPEx public announcement",
        },
        {
            "source_id": "twse_openapi_t187ap03_L",
            "market": "TWSE",
            "document_name": "TWSE OpenAPI t187ap03_L 上市公司基本資料",
            "source_url": "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
            "publication_date": "latest_snapshot_only",
            "effective_date": "latest_snapshot_only",
            "coverage_start": "snapshot",
            "coverage_end": "snapshot",
            "document_type": "current_master_snapshot",
            "revision_availability": "none",
            "verification_status": "CURRENT_SNAPSHOT_ONLY",
            "license_notes": "Open Government Data; no delisted or historical classifications",
        },
        {
            "source_id": "tpex_openapi_mopsfin_t187ap03_O",
            "market": "TPEX",
            "document_name": "TPEx OpenAPI mopsfin_t187ap03_O 上櫃公司基本資料",
            "source_url": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
            "publication_date": "latest_snapshot_only",
            "effective_date": "latest_snapshot_only",
            "coverage_start": "snapshot",
            "coverage_end": "snapshot",
            "document_type": "current_master_snapshot",
            "revision_availability": "none",
            "verification_status": "CURRENT_SNAPSHOT_ONLY",
            "license_notes": "Open Government Data; no delisted or historical classifications",
        },
        {
            "source_id": "twse_openapi_t187ap04_L",
            "market": "TWSE",
            "document_name": "TWSE OpenAPI t187ap04_L 上市公司每日重大訊息",
            "source_url": "https://openapi.twse.com.tw/v1/opendata/t187ap04_L",
            "publication_date": "daily_snapshot",
            "effective_date": "event_date",
            "coverage_start": "snapshot",
            "coverage_end": "snapshot",
            "document_type": "material_announcements_feed",
            "revision_availability": "current_batch_only",
            "verification_status": "CURRENT_SNAPSHOT_ONLY",
            "license_notes": "TWSE public data; not a 2017-2025 historical archive",
        },
        {
            "source_id": "twse_suspend_listing_csv",
            "market": "TWSE",
            "document_name": "TWSE suspendListingCsvAndHtml 終止上市公司清單",
            "source_url": "https://openapi.twse.com.tw/v1/company/suspendListingCsvAndHtml",
            "publication_date": "rolling_cumulative",
            "effective_date": "delisting_date",
            "coverage_start": "historical_cumulative",
            "coverage_end": "latest",
            "document_type": "delisted_registry",
            "revision_availability": "no_announcement_ts_or_industry_history",
            "verification_status": "PARTIALLY_VERIFIED_NO_INDUSTRY_HISTORY",
            "license_notes": "TWSE public data; 107/233 pre-2026 common stocks lack industry",
        },
        {
            "source_id": "mops_t21sc03_html",
            "market": "TWSE+TPEX",
            "document_name": "MOPS t21sc03 靜態月營收 HTML (EXP003B.1 已證偽)",
            "source_url": "https://mopsov.twse.com.tw/nas/t21/",
            "publication_date": "2026-12-27/28_regenerated",
            "effective_date": "overwritten_to_latest",
            "coverage_start": "2019-01",
            "coverage_end": "2025-12",
            "document_type": "disproved_monthly_revenue_html",
            "revision_availability": "overwritten_in_place_no_pit_archive",
            "verification_status": "NO_GO_RETROSPECTIVELY_REVISED",
            "license_notes": "FORBIDDEN for PIT historical classification (EXP003B.1 audit)",
        },
        {
            "source_id": "tej_commercial_pit",
            "market": "TWSE+TPEX",
            "document_name": "TEJ 台灣經濟新報 歷史產業分類與異動資料庫 (外部評估)",
            "source_url": "https://www.tejwin.com/",
            "publication_date": "continuous",
            "effective_date": "pit_effective_date",
            "coverage_start": "1990s",
            "coverage_end": "present",
            "document_type": "commercial_pit_database",
            "revision_availability": "full_historical_pit_with_delisted",
            "verification_status": "UNACQUIRED_COMMERCIAL_OPTION",
            "license_notes": (
                "Requires paid annual commercial or restricted academic campus license"
            ),
        },
    ]
    inv_df = pd.DataFrame(inventory_rows)
    inv_path = EXP_DIR / "official_industry_source_inventory.csv"
    inv_df.to_csv(inv_path, index=False, encoding="utf-8")

    diag = {
        "experiment": "EXP003B.2_PART_A",
        "manifest_total_attempts": len(manifest),
        "budget_max": MAX_HTTP_REQUESTS,
        "documents_200_ok": len(ok_by_id),
        "local_cached_mi_index_files": local_mi_count,
        "twse_mi_index_pit_checks": twse_pit_checks,
        "twse_mi_index_pit_verdict": twse_verdict,
        "tpex_wn1430_pit_checks": tpex_pit_checks,
        "tpex_wn1430_pit_verdict": tpex_verdict,
        "probe_results": probe_results,
        "outputs": {
            "official_industry_source_inventory_csv": str(inv_path),
            "part_a_audit_diagnostics_json": str(EXP_DIR / "part_a_audit_diagnostics.json"),
        },
    }
    (EXP_DIR / "part_a_audit_diagnostics.json").write_text(
        json.dumps(diag, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return diag


def main() -> None:
    ap = argparse.ArgumentParser(description="EXP003B.2 Part A official industry probe")
    ap.add_argument("--mode", choices=["fetch", "analyze"], required=True)
    args = ap.parse_args()
    if args.mode == "fetch":
        print(json.dumps(run_fetch(), ensure_ascii=False, indent=2))
    else:
        diag = run_analyze()
        print(
            json.dumps(
                {
                    "manifest_total_attempts": diag["manifest_total_attempts"],
                    "documents_200_ok": diag["documents_200_ok"],
                    "twse_mi_index_pit_verdict": diag["twse_mi_index_pit_verdict"],
                    "twse_mi_index_pit_checks": diag["twse_mi_index_pit_checks"],
                    "tpex_wn1430_pit_verdict": diag["tpex_wn1430_pit_verdict"],
                    "tpex_wn1430_pit_checks": diag["tpex_wn1430_pit_checks"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
