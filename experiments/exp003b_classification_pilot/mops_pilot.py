"""Budget-enforced MOPS t21sc03 historical live pilot & offline audit (EXP003B.1).

Two strictly separated CLI modes:
- ``--mode fetch``: Live HTTP probe to official ``mopsov.twse.com.tw`` ONLY.
  Hard budget ``<= 20`` requests (including retries), ``>= 1.5s`` post-response
  throttle, idempotent manifest cache, and 2-failure early circuit breaker.
- ``--mode analyze``: 100% offline HTML parsing, Stage A cross-verification,
  historical classification/name overwrite checks, CSV/JSON audit outputs, and
  prototype ``industry_membership_revisions.parquet`` build.

Hard safety guarantees:
- Writes raw captures & prototype Parquet ONLY inside ``data/exp003b_1_pilot/``.
- Writes CSV/JSON deliverables ONLY inside ``experiments/exp003b_classification_pilot/``.
- Zero FinMind API usage. Zero 2026 market price access.
- ``2025-12`` revenue HTML (published Jan 2026) is strictly quarantined with
  ``available_at >= 2026-01-12T23:59:59+08:00`` so it is invisible to ``as_of <= 2025-12-31``.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pandas as pd

from experiments.exp003b_classification_pilot.pit_classification import (
    TAIPEI_TZ,
    PITClassificationStore,
    conservative_month_end_cutoff,
    conservative_next_month_start,
    conservative_report_start,
    make_revision_record,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_DIR = Path(__file__).resolve().parent
PILOT_DATA_DIR = REPO_ROOT / "data/exp003b_1_pilot"
RAW_DIR = PILOT_DATA_DIR / "raw/mops_t21sc03"
MANIFEST_PATH = PILOT_DATA_DIR / "manifest/pilot_fetch_manifest.jsonl"
PARQUET_PATH = PILOT_DATA_DIR / "processed/industry_membership_revisions.parquet"

STAGE_A_PRICES_PATH = REPO_ROOT / "data/exp002a_historical/processed/daily_prices.parquet"
STAGE_A_MASTER_PATH = REPO_ROOT / "data/exp002a_historical/processed/security_master.parquet"

MAX_HTTP_REQUESTS = 20
THROTTLE_SECONDS = 1.5
REQUEST_TIMEOUT_SECONDS = 20.0
USER_AGENT = "TWQuant-EXP003B1-ResearchPilot/1.0 (+academic-pit-verification)"

POST_2023_NEW4 = frozenset({"綠能環保", "數位雲端", "運動休閒", "居家生活"})
TOURISM_OLD = "觀光事業"
TOURISM_NEW = "觀光餐旅"
SPECIAL_5_SYMBOLS = ("4947", "5317", "6446", "2448", "2888")
TICKER_REUSE_SYMBOLS = ("2432",)
KNOWN_RECLASSIFIED_WATCHLIST = (
    "1319",
    "1536",
    "6288",
    "3450",
    "2340",
    "8454",
    "8044",
    "6806",
    "9914",
    "9921",
    "8091",
    "6187",
    "5443",
    "2601",
    "6446",
    "6472",
    "1795",
)


@dataclass(frozen=True)
class ProbeTarget:
    priority: int
    report_month: str  # YYYY-MM
    market: str  # TWSE | TPEX
    mkt_code: str  # sii | otc
    company_type: str  # domestic | ky
    type_code: str  # "0" | "1"

    @property
    def roc_year(self) -> int:
        return int(self.report_month[:4]) - 1911

    @property
    def month_int(self) -> int:
        return int(self.report_month[5:7])

    @property
    def document_id(self) -> str:
        return f"mops_t21sc03_{self.mkt_code}_{self.report_month}_{self.type_code}"

    @property
    def filename(self) -> str:
        return f"t21sc03_{self.mkt_code}_{self.roc_year}_{self.month_int}_{self.type_code}.html.gz"

    @property
    def url(self) -> str:
        return (
            f"https://mopsov.twse.com.tw/nas/t21/{self.mkt_code}/"
            f"t21sc03_{self.roc_year}_{self.month_int}_{self.type_code}.html"
        )


def build_probe_targets() -> list[ProbeTarget]:
    """Build exact 20-slot prioritized MOPS t21sc03 probe schedule."""
    targets: list[ProbeTarget] = []
    # Priority 1 (10 requests): domestic _0 across all 5 probe months x 2 markets
    for ym in ("2019-01", "2023-06", "2023-07", "2023-08", "2025-12"):
        targets.append(ProbeTarget(1, ym, "TWSE", "sii", "domestic", "0"))
        targets.append(ProbeTarget(1, ym, "TPEX", "otc", "domestic", "0"))
    # Priority 2 (6 requests): critical KY _1 (incl. 2019-01 otc _1 for 4947 昂寶-KY)
    targets.append(ProbeTarget(2, "2019-01", "TPEX", "otc", "ky", "1"))
    targets.append(ProbeTarget(2, "2019-01", "TWSE", "sii", "ky", "1"))
    targets.append(ProbeTarget(2, "2023-06", "TWSE", "sii", "ky", "1"))
    targets.append(ProbeTarget(2, "2023-06", "TPEX", "otc", "ky", "1"))
    targets.append(ProbeTarget(2, "2023-07", "TWSE", "sii", "ky", "1"))
    targets.append(ProbeTarget(2, "2023-07", "TPEX", "otc", "ky", "1"))
    # Priority 3 (4 requests): remaining KY _1
    targets.append(ProbeTarget(3, "2023-08", "TWSE", "sii", "ky", "1"))
    targets.append(ProbeTarget(3, "2023-08", "TPEX", "otc", "ky", "1"))
    targets.append(ProbeTarget(3, "2025-12", "TWSE", "sii", "ky", "1"))
    targets.append(ProbeTarget(3, "2025-12", "TPEX", "otc", "ky", "1"))
    assert len(targets) == MAX_HTTP_REQUESTS
    return targets


class RequestBudget:
    """Hard HTTP request budget enforced BEFORE every live call (retries count)."""

    def __init__(self, max_requests: int = MAX_HTTP_REQUESTS, used: int = 0) -> None:
        self.max_requests = max_requests
        self.used = used

    @property
    def remaining(self) -> int:
        return max(0, self.max_requests - self.used)

    def consume(self) -> int:
        if self.used >= self.max_requests:
            raise RuntimeError(f"HTTP request budget exhausted ({self.used}/{self.max_requests})")
        self.used += 1
        return self.used


def _load_manifest_rows(path: Path = MANIFEST_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s:
            rows.append(json.loads(s))
    return rows


def _append_manifest_row(row: dict[str, Any], path: Path = MANIFEST_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _extract_declared_encoding(raw_bytes: bytes, content_type: str) -> str:
    m_ct = re.search(r"charset=([A-Za-z0-9_\-]+)", content_type or "", re.IGNORECASE)
    if m_ct:
        return m_ct.group(1).strip().lower()
    head = raw_bytes[:4096].decode("ascii", errors="ignore")
    m_meta = re.search(r"charset=[\"']?([A-Za-z0-9_\-]+)", head, re.IGNORECASE)
    if m_meta:
        return m_meta.group(1).strip().lower()
    return "unspecified"


def _verify_cached_raw(row: dict[str, Any]) -> bool:
    if row.get("http_status") != 200:
        return False
    rel = row.get("raw_relpath")
    if not rel:
        return False
    fpath = PILOT_DATA_DIR / rel
    if not fpath.exists():
        return False
    raw_bytes = gzip.decompress(fpath.read_bytes())
    digest = hashlib.sha256(raw_bytes).hexdigest()
    return digest == row.get("sha256")


def run_live_fetch(max_requests: int = MAX_HTTP_REQUESTS) -> dict[str, Any]:
    """Execute budget-enforced live HTTP probe against official MOPS t21sc03 archive."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    existing = _load_manifest_rows()
    budget = RequestBudget(max_requests=max_requests, used=len(existing))
    cached_ok_urls = {r["source_url"] for r in existing if _verify_cached_raw(r)}

    targets = build_probe_targets()
    consecutive_init_failures = 0
    made_any_success = bool(cached_ok_urls)
    fetched_new = 0
    skipped_cached = 0
    failed = 0
    last_response_ts = 0.0

    for tgt in targets:
        if tgt.url in cached_ok_urls:
            skipped_cached += 1
            continue
        if budget.remaining <= 0:
            break

        # Allow 1 retry ONLY on transient 5xx / network error while remaining budget >= 2
        # so we don't starve Priority 1/2 targets unnecessarily.
        max_attempts = 2 if budget.remaining >= 4 else 1
        for attempt in range(1, max_attempts + 1):
            if budget.remaining <= 0:
                break
            elapsed = time.monotonic() - last_response_ts
            if last_response_ts > 0.0 and elapsed < THROTTLE_SECONDS:
                time.sleep(THROTTLE_SECONDS - elapsed)

            used_now = budget.consume()
            t0 = time.monotonic()
            http_status: int | None = None
            content_type = ""
            last_modified = ""
            etag = ""
            raw_bytes = b""
            error_msg = ""
            transient = False

            req = urllib.request.Request(
                tgt.url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
                    http_status = int(resp.status)
                    headers = resp.headers
                    content_type = str(headers.get("Content-Type", ""))
                    last_modified = str(headers.get("Last-Modified", ""))
                    etag = str(headers.get("ETag", ""))
                    raw_bytes = resp.read()
            except urllib.error.HTTPError as exc:
                http_status = int(exc.code)
                content_type = str(exc.headers.get("Content-Type", "")) if exc.headers else ""
                last_modified = str(exc.headers.get("Last-Modified", "")) if exc.headers else ""
                error_msg = f"HTTPError {exc.code}: {exc.reason}"
                transient = 500 <= exc.code < 600
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                transient = True
            finally:
                latency_s = round(time.monotonic() - t0, 4)
                last_response_ts = time.monotonic()

            retrieved_at = datetime.now(tz=TAIPEI_TZ).isoformat()
            declared_enc = _extract_declared_encoding(raw_bytes, content_type)
            raw_sha256 = hashlib.sha256(raw_bytes).hexdigest() if raw_bytes else ""
            raw_relpath = ""
            gzip_bytes_len = 0

            if raw_bytes:
                gz_data = gzip.compress(raw_bytes, mtime=0)
                gzip_bytes_len = len(gz_data)
                out_file = RAW_DIR / tgt.filename
                if http_status == 200:
                    tmp = out_file.with_suffix(".gz.tmp")
                    tmp.write_bytes(gz_data)
                    tmp.replace(out_file)
                    raw_relpath = str(out_file.relative_to(PILOT_DATA_DIR))
                else:
                    err_file = RAW_DIR / f"err_status{http_status}_{tgt.filename}"
                    err_file.write_bytes(gz_data)
                    raw_relpath = str(err_file.relative_to(PILOT_DATA_DIR))

            manifest_row = {
                "document_id": tgt.document_id,
                "source_url": tgt.url,
                "market": tgt.market,
                "report_month": tgt.report_month,
                "company_type": tgt.company_type,
                "priority": tgt.priority,
                "http_status": http_status,
                "content_type": content_type,
                "last_modified_header": last_modified,
                "etag_header": etag,
                "declared_encoding": declared_enc,
                "retrieved_at": retrieved_at,
                "raw_bytes": len(raw_bytes),
                "gzip_bytes": gzip_bytes_len,
                "sha256": raw_sha256,
                "latency_s": latency_s,
                "attempt_number": attempt,
                "budget_used_cumulative": used_now,
                "raw_relpath": raw_relpath,
                "error": error_msg,
            }
            _append_manifest_row(manifest_row)

            if http_status == 200 and raw_bytes:
                made_any_success = True
                consecutive_init_failures = 0
                fetched_new += 1
                cached_ok_urls.add(tgt.url)
                print(
                    f"[{used_now:02d}/{max_requests}] 200 {tgt.document_id} "
                    f"bytes={len(raw_bytes)} enc={declared_enc} "
                    f"last_mod={last_modified or 'NONE'}",
                    flush=True,
                )
                break

            failed += 1
            print(
                f"[{used_now:02d}/{max_requests}] FAIL {tgt.document_id} "
                f"status={http_status} err={error_msg}",
                flush=True,
            )
            if not made_any_success:
                consecutive_init_failures += 1
                if consecutive_init_failures >= 2:
                    raise RuntimeError(
                        "Circuit breaker triggered: first 2 live MOPS requests failed. "
                        "Stopping immediately to preserve budget."
                    )
            if not transient:
                break

    return {
        "max_requests": max_requests,
        "budget_used": budget.used,
        "fetched_new_ok": fetched_new,
        "skipped_cached_ok": skipped_cached,
        "failed_attempts": failed,
        "manifest_path": str(MANIFEST_PATH),
    }


# ---------------------------------------------------------------------------
# HTML Parsing for MOPS t21sc03 Nested Tables
# ---------------------------------------------------------------------------

_IND_PREFIX_RE = re.compile(r"產業別\s*[\uff1a:]\s*([^\s\uff08(]+)")
_SYMBOL_RE = re.compile(r"^[0-9A-Z]{4,6}$")
_SKIP_NAMES = frozenset({"合計", "總計", "公司代號", "公司名稱"})


class MopsT21Parser(HTMLParser):
    """Stdlib HTMLParser for MOPS t21sc03 static monthly revenue HTML tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_depth = 0
        self.in_row = False
        self.in_cell = False
        self.cell_chunks: list[str] = []
        self.current_row: list[str] = []
        self.current_industry: str | None = None
        self.banners: list[str] = []
        self.header_samples: list[list[str]] = []
        self.industry_order: list[str] = []
        self.records: list[dict[str, str]] = []
        self._in_title_or_h = False
        self._title_chunks: list[str] = []
        self.title_text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            self.table_depth += 1
        elif t == "tr":
            self.in_row = True
            self.current_row = []
        elif t in {"td", "th"} and self.in_row:
            self.in_cell = True
            self.cell_chunks = []
        elif t in {"title", "h1", "h2", "h3"}:
            self._in_title_or_h = True
            self._title_chunks = []

    def handle_data(self, data: str) -> None:
        if self.in_cell:
            self.cell_chunks.append(data)
        if self._in_title_or_h:
            self._title_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"td", "th"} and self.in_cell:
            txt = " ".join("".join(self.cell_chunks).replace("\xa0", " ").split())
            self.current_row.append(txt)
            self.in_cell = False
            self.cell_chunks = []
        elif t == "tr" and self.in_row:
            self._process_row(self.current_row)
            self.in_row = False
            self.current_row = []
        elif t == "table":
            self.table_depth = max(0, self.table_depth - 1)
        elif t in {"title", "h1", "h2", "h3"} and self._in_title_or_h:
            txt = " ".join("".join(self._title_chunks).replace("\xa0", " ").split())
            if txt:
                if t == "title" and not self.title_text:
                    self.title_text = txt
                elif txt not in self.banners and len(self.banners) < 20:
                    self.banners.append(txt)
            self._in_title_or_h = False
            self._title_chunks = []

    def _process_row(self, row: list[str]) -> None:
        if not row:
            return
        joined = " ".join(c for c in row if c)
        if not joined:
            return

        # Capture industry section header, e.g., "產業別:半導體業" or "上市公司 產業別:水泥工業"
        m_ind = _IND_PREFIX_RE.search(joined)
        if m_ind:
            ind_name = m_ind.group(1).strip()
            # Filter trailing parentheses/noise
            ind_name = ind_name.split("(")[0].split("\uff08")[0].strip()
            if ind_name:
                self.current_industry = ind_name
                if ind_name not in self.industry_order:
                    self.industry_order.append(ind_name)
            return

        # Capture print timestamp / banner text if present
        if (
            ("中華民國" in joined or "營業收入" in joined)
            and len(self.banners) < 20
            and len(joined) <= 120
            and joined not in self.banners
        ):
            self.banners.append(joined)

        # Header detection
        if len(row) >= 5 and ("公司代號" in row[0] or "當月營收" in joined):
            if len(self.header_samples) < 3:
                self.header_samples.append(row[:12])
            return

        # Security data row: col 0 = symbol, col 1 = company_name, col 2 = monthly revenue
        if len(row) >= 4:
            sym = row[0].strip().upper()
            name = row[1].strip()
            if _SYMBOL_RE.match(sym) and name and name not in _SKIP_NAMES and sym not in {"TOTAL"}:
                # Avoid accidental match of outer wrapper cells containing full nested rows
                if len(name) > 40:
                    return
                rev_txt = row[2].strip() if len(row) > 2 else ""
                self.records.append(
                    {
                        "symbol": sym,
                        "company_name": name,
                        "industry": self.current_industry or "UNKNOWN",
                        "monthly_revenue": rev_txt,
                    }
                )


def decode_mops_html(raw_bytes: bytes, declared_enc: str) -> tuple[str, str, int]:
    """Decode MOPS HTML bytes preferring cp950/big5 with strict error accounting."""
    candidates: list[str] = []
    if declared_enc and declared_enc not in {"unspecified"}:
        if "big5" in declared_enc or "cp950" in declared_enc:
            candidates.extend(["cp950", "big5", "big5hkscs"])
        else:
            candidates.append(declared_enc)
    for enc in ("cp950", "big5", "utf-8"):
        if enc not in candidates:
            candidates.append(enc)

    for enc in candidates:
        try:
            return raw_bytes.decode(enc, errors="strict"), enc, 0
        except UnicodeDecodeError:
            continue

    # Fallback: count replacement chars explicitly
    text = raw_bytes.decode("cp950", errors="replace")
    return text, "cp950_with_replace", text.count("\ufffd")


def _parse_http_last_modified(val: str) -> pd.Timestamp | None:
    s = (val or "").strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            return None
        return pd.Timestamp(dt).tz_convert(TAIPEI_TZ).as_unit("ns")
    except Exception:
        return None


def _normalize_company_name_for_cmp(name: str) -> str:
    return re.sub(r"\s+", "", str(name or "")).replace("\uff0a", "*").strip()


def _group_id_for_l1(industry_name: str) -> str:
    return f"L1_TW_{industry_name}"


def _build_issuer_id(symbol: str, company_name: str, report_month: str) -> str:
    """Assign pilot issuer_id isolating known ticker reuse (2432)."""
    if symbol == "2432":
        if "倚天資訊" in company_name or report_month < "2023-05":
            return "TW_ISS_2432_PREDECESSOR_ETEN"
        return "TW_ISS_2432_ACER_GADGET"
    return f"TW_ISS_{symbol}"


def _classify_document_status(
    *,
    report_month: str,
    market: str,
    company_type: str,
    industries_present: set[str],
    name_exact_rate: float,
    renamed_matches_historical: int,
    renamed_matches_latest: int,
    last_modified_ts: pd.Timestamp | None,
    has_2026_reclass_leak: bool = False,
) -> tuple[str, float, str]:
    """Honestly assign verification status strictly from empirical audit evidence."""
    reasons: list[str] = []

    if report_month <= "2023-06":
        if industries_present & POST_2023_NEW4:
            reasons.append("contains post-2023-07-03 industry categories")
        if TOURISM_NEW in industries_present:
            reasons.append("contains post-2023-07-03 '觀光餐旅' name")

    if renamed_matches_latest > renamed_matches_historical:
        reasons.append(
            f"renamed companies overwritten to latest names "
            f"(latest={renamed_matches_latest} vs historical={renamed_matches_historical})"
        )

    if has_2026_reclass_leak:
        reasons.append("contains 2026-06-01 reclassification (2601 -> 航運業)")

    # Check if HTTP Last-Modified is dramatically later than statutory filing window (> 90 days)
    if last_modified_ts is not None:
        cutoff = conservative_month_end_cutoff(report_month)
        lag_days = (last_modified_ts - cutoff).days
        if lag_days > 90:
            reasons.append(
                f"server Last-Modified ({last_modified_ts.date()}) "
                f"is {lag_days}d after filing cutoff"
            )

    if reasons:
        return (
            "RETROSPECTIVELY_REVISED",
            0.15,
            "; ".join(reasons),
        )

    if report_month == "2025-12":
        return (
            "PARTIALLY_VERIFIED",
            0.85,
            "2025-12 revenue published Jan 2026: format/schema verified ONLY, strictly "
            "quarantined (available_at >= 2026-01-12) and excluded from <=2025-12-31 PIT",
        )

    if name_exact_rate >= 0.90:
        return (
            "PARTIALLY_VERIFIED",
            0.70,
            "No overwrite evidence detected in pilot checks; exact filing timestamp unknown",
        )

    return (
        "UNKNOWN",
        0.30,
        f"name_exact_rate={name_exact_rate:.3f}; insufficient verification evidence",
    )


def run_offline_analyze() -> dict[str, Any]:
    """Parse captured raw HTML files offline, cross-check Stage A, build Parquet & CSVs."""
    manifest_rows = _load_manifest_rows()
    if not manifest_rows:
        raise RuntimeError("No pilot fetch manifest found. Run --mode fetch first.")

    # Load Stage A read-only & enforce zero-2026 price guard
    dp = pd.read_parquet(
        STAGE_A_PRICES_PATH, columns=["date", "symbol", "name", "market", "trading_status"]
    )
    max_dp_date = max(dp["date"].tolist())
    if max_dp_date > date(2025, 12, 31):
        raise ValueError(f"2026 holdout guard violated in Stage A daily_prices: {max_dp_date}")

    sm = pd.read_parquet(STAGE_A_MASTER_PATH)
    sm["symbol"] = sm["symbol"].astype(str).str.strip()
    sm_delist_pre2026 = set(
        sm.loc[
            (sm["security_type"] == "common_stock")
            & sm["delisting_date"].notna()
            & (sm["delisting_date"].astype(str) <= "2025-12-31"),
            "symbol",
        ]
    )
    dp_syms = set(dp["symbol"].astype(str).str.strip().unique())
    missing_sm_common = {s for s in (dp_syms - set(sm["symbol"])) if s not in {"00769B", "00797B"}}
    delisted_pre2026 = sm_delist_pre2026 | missing_sm_common

    # Build Stage A per-month active name & market maps (zero 2026)
    dp["sym"] = dp["symbol"].astype(str).str.strip()
    dp["ym"] = pd.to_datetime(dp["date"]).dt.strftime("%Y-%m")
    dp["name_clean"] = dp["name"].fillna("").astype(str).str.strip()
    non_common_syms = set(sm.loc[sm["security_type"] != "common_stock", "symbol"].unique()) | {
        "00769B",
        "00797B",
    }
    dp_common = dp.loc[~dp["sym"].isin(non_common_syms)]

    stage_a_latest_name: dict[str, str] = (
        dp_common.loc[dp_common["name_clean"] != ""]
        .sort_values("date")
        .groupby("sym")["name_clean"]
        .last()
        .to_dict()
    )
    stage_a_month_sym_name: dict[tuple[str, str], str] = {}
    stage_a_month_sym_mkt: dict[tuple[str, str], str] = {}
    stage_a_month_mkts: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for ym in ("2019-01", "2023-06", "2023-07", "2023-08", "2025-12"):
        sub = dp_common.loc[dp_common["ym"] == ym]
        for sym, g in sub.groupby("sym", sort=False):
            mkt = str(g["market"].iloc[-1]).upper()
            nm = str(g["name_clean"].iloc[-1])
            stage_a_month_sym_name[(ym, sym)] = nm
            stage_a_month_sym_mkt[(ym, sym)] = mkt
            stage_a_month_mkts[ym][mkt].add(sym)

    # Identify Stage A renamed common stocks (2017-2025)
    name_counts = (
        dp_common.loc[dp_common["name_clean"] != ""].groupby("sym")["name_clean"].nunique()
    )
    renamed_syms = set(name_counts[name_counts > 1].index.tolist())
    mkt_counts = dp_common.groupby("sym")["market"].nunique()
    board_transfer_syms = set(mkt_counts[mkt_counts > 1].index.tolist())

    # Deduplicate manifest to latest 200 capture per document_id
    ok_docs: dict[str, dict[str, Any]] = {}
    for row in manifest_rows:
        if row.get("http_status") == 200 and row.get("raw_relpath"):
            ok_docs[row["document_id"]] = row

    coverage_rows: list[dict[str, Any]] = []
    doc_summaries: list[dict[str, Any]] = []
    # Map (report_month, symbol) -> observed dict
    obs_by_month_sym: dict[tuple[str, str], dict[str, Any]] = {}
    # Also retain all parsed rows by month
    month_doc_industries: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    month_sym_records: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for doc_id in sorted(ok_docs.keys()):
        mrow = ok_docs[doc_id]
        fpath = PILOT_DATA_DIR / mrow["raw_relpath"]
        raw_bytes = gzip.decompress(fpath.read_bytes())
        sha_actual = hashlib.sha256(raw_bytes).hexdigest()
        if sha_actual != mrow["sha256"]:
            raise RuntimeError(f"SHA-256 mismatch for {doc_id}: {sha_actual} != {mrow['sha256']}")

        text, decoded_enc, decode_errors = decode_mops_html(raw_bytes, mrow["declared_encoding"])
        parser = MopsT21Parser()
        parser.feed(text)

        ym = mrow["report_month"]
        mkt = mrow["market"]
        ctype = mrow["company_type"]
        last_mod_ts = _parse_http_last_modified(mrow.get("last_modified_header", ""))
        retrieved_ts = pd.Timestamp(mrow["retrieved_at"]).tz_convert(TAIPEI_TZ).as_unit("ns")

        # Count duplicates inside single doc
        seen_in_doc: dict[str, dict[str, str]] = {}
        ind_counter: Counter[str] = Counter()
        name_exact = 0
        name_compared = 0
        renamed_hist = 0
        renamed_latest = 0
        delisted_seen = 0

        for rec in parser.records:
            sym = rec["symbol"]
            if sym in seen_in_doc:
                continue
            seen_in_doc[sym] = rec
            ind_counter[rec["industry"]] += 1
            month_doc_industries[ym][mkt].add(rec["industry"])

            sa_name = stage_a_month_sym_name.get((ym, sym), "")
            sa_latest = stage_a_latest_name.get(sym, "")
            if sa_name:
                name_compared += 1
                m_nm = _normalize_company_name_for_cmp(rec["company_name"])
                s_nm = _normalize_company_name_for_cmp(sa_name)
                l_nm = _normalize_company_name_for_cmp(sa_latest)
                if m_nm == s_nm:
                    name_exact += 1
                if sym in renamed_syms and s_nm != l_nm:
                    if m_nm == s_nm:
                        renamed_hist += 1
                    elif m_nm == l_nm:
                        renamed_latest += 1
            if sym in delisted_pre2026 and not (
                sym == "2432" and "倚天酷碁" in rec["company_name"]
            ):
                # Exclude active ticker-reuse successor (2432 倚天酷碁-創 listed 2023-05-31)
                delisted_seen += 1

        has_2026_reclass_leak = (
            "2601" in seen_in_doc and seen_in_doc["2601"]["industry"] == "航運業"
        )
        name_exact_rate = (name_exact / name_compared) if name_compared > 0 else 1.0
        doc_status, doc_conf, doc_note = _classify_document_status(
            report_month=ym,
            market=mkt,
            company_type=ctype,
            industries_present=set(ind_counter.keys()),
            name_exact_rate=name_exact_rate,
            renamed_matches_historical=renamed_hist,
            renamed_matches_latest=renamed_latest,
            last_modified_ts=last_mod_ts,
            has_2026_reclass_leak=has_2026_reclass_leak,
        )

        # Conservative available_at: strictly after month-end (statutory filing window)
        # For 2025-12, ensure strictly >= 2026-01-12T23:59:59+08:00 (quarantined from <=2025-12-31)
        avail_ts = conservative_month_end_cutoff(ym)
        if ym == "2025-12" and last_mod_ts is not None and last_mod_ts > avail_ts:
            avail_ts = last_mod_ts
        if doc_status == "RETROSPECTIVELY_REVISED":
            avail_ts = None

        doc_summary = {
            "document_id": doc_id,
            "source_url": mrow["source_url"],
            "report_month": ym,
            "market": mkt,
            "company_type": ctype,
            "http_status": mrow["http_status"],
            "declared_encoding": mrow["declared_encoding"],
            "decoded_encoding": decoded_enc,
            "decode_errors": decode_errors,
            "last_modified_header": mrow.get("last_modified_header", ""),
            "last_modified_taipei": str(last_mod_ts) if last_mod_ts is not None else "",
            "retrieved_at": str(retrieved_ts),
            "raw_bytes": mrow["raw_bytes"],
            "gzip_bytes": mrow["gzip_bytes"],
            "sha256": sha_actual,
            "title_text": parser.title_text,
            "banner_samples": parser.banners[:5],
            "header_sample": parser.header_samples[0] if parser.header_samples else [],
            "parsed_unique_symbols": len(seen_in_doc),
            "industry_count": len(ind_counter),
            "has_new4_categories": sorted(set(ind_counter.keys()) & POST_2023_NEW4),
            "has_tourism_old": TOURISM_OLD in ind_counter,
            "has_tourism_new": TOURISM_NEW in ind_counter,
            "has_tpex_ecommerce": ("電子商務" in ind_counter) if mkt == "TPEX" else False,
            "has_trade_retail": "貿易百貨" in ind_counter,
            "name_compared_vs_stage_a": name_compared,
            "name_exact_matches_stage_a": name_exact,
            "name_exact_rate": round(name_exact_rate, 4),
            "renamed_matches_historical": renamed_hist,
            "renamed_matches_latest": renamed_latest,
            "pre2026_delisted_symbols_present": delisted_seen,
            "verification_status": doc_status,
            "confidence": doc_conf,
            "assigned_available_at": str(avail_ts) if avail_ts is not None else "UNKNOWN(NaT)",
            "notes": doc_note,
        }
        doc_summaries.append(doc_summary)

        for sym, rec in seen_in_doc.items():
            obs = {
                "report_month": ym,
                "market": mkt,
                "company_type": ctype,
                "symbol": sym,
                "company_name": rec["company_name"],
                "industry": rec["industry"],
                "source_document_id": doc_id,
                "available_at": avail_ts,
                "vendor_revised_at": last_mod_ts,
                "retrieved_at": retrieved_ts,
                "verification_status": doc_status,
                "confidence": doc_conf,
                "notes": doc_note,
            }
            obs_by_month_sym[(ym, sym)] = obs
            month_sym_records[ym].append(obs)

        for ind, cnt in sorted(ind_counter.items()):
            coverage_rows.append(
                {
                    "row_type": "INDUSTRY_DETAIL",
                    "report_month": ym,
                    "market": mkt,
                    "company_type": ctype,
                    "document_id": doc_id,
                    "industry": ind,
                    "parsed_symbols": cnt,
                    "stage_a_active_common_symbols": len(stage_a_month_mkts[ym][mkt]),
                    "name_exact_rate_doc": round(name_exact_rate, 4),
                    "last_modified_header": mrow.get("last_modified_header", ""),
                    "decoded_encoding": decoded_enc,
                    "verification_status": doc_status,
                    "confidence": doc_conf,
                    "notes": doc_note
                    if ind in (POST_2023_NEW4 | {TOURISM_OLD, TOURISM_NEW, "電子商務", "貿易百貨"})
                    else "",
                }
            )

    # Monthly coverage vs Stage A active common stocks
    monthly_match_summary: list[dict[str, Any]] = []
    for ym in ("2019-01", "2023-06", "2023-07", "2023-08", "2025-12"):
        for mkt in ("TWSE", "TPEX"):
            sa_set = stage_a_month_mkts[ym][mkt]
            mops_set = {r["symbol"] for r in month_sym_records[ym] if r["market"] == mkt}
            overlap = sa_set & mops_set
            monthly_match_summary.append(
                {
                    "report_month": ym,
                    "market": mkt,
                    "stage_a_active_common": len(sa_set),
                    "mops_parsed_unique_symbols": len(mops_set),
                    "overlap_symbols": len(overlap),
                    "stage_a_coverage_pct": round(100.0 * len(overlap) / len(sa_set), 2)
                    if sa_set
                    else 0.0,
                    "in_stage_a_only_sample": sorted(sa_set - mops_set)[:10],
                    "in_mops_only_count": len(mops_set - sa_set),
                }
            )

    # Detect ALL changes across consecutive probe months
    months_ordered = ["2019-01", "2023-06", "2023-07", "2023-08", "2025-12"]
    all_seen_syms = sorted({sym for (_ym, sym) in obs_by_month_sym})
    change_rows: list[dict[str, Any]] = []
    for sym in all_seen_syms:
        prev: dict[str, Any] | None = None
        for ym in months_ordered:
            curr = obs_by_month_sym.get((ym, sym))
            if prev is None and curr is not None:
                if (
                    sym in SPECIAL_5_SYMBOLS
                    or sym in TICKER_REUSE_SYMBOLS
                    or sym in KNOWN_RECLASSIFIED_WATCHLIST
                ):
                    change_rows.append(
                        {
                            "symbol": sym,
                            "event_type": "INITIAL_OBSERVED",
                            "from_month": "",
                            "to_month": ym,
                            "from_market": "",
                            "to_market": curr["market"],
                            "from_name": "",
                            "to_name": curr["company_name"],
                            "from_industry": "",
                            "to_industry": curr["industry"],
                            "in_stage_a_to_month": (ym, sym) in stage_a_month_sym_mkt,
                            "stage_a_name_to_month": stage_a_month_sym_name.get((ym, sym), ""),
                            "is_special_5": sym in SPECIAL_5_SYMBOLS,
                            "is_board_transfer_stage_a": sym in board_transfer_syms,
                            "is_pre2026_delisted": sym in delisted_pre2026,
                            "source_document_id": curr["source_document_id"],
                            "verification_status": curr["verification_status"],
                        }
                    )
            elif prev is not None and curr is None:
                if (
                    sym in SPECIAL_5_SYMBOLS
                    or sym in delisted_pre2026
                    or sym in TICKER_REUSE_SYMBOLS
                ):
                    change_rows.append(
                        {
                            "symbol": sym,
                            "event_type": "ABSENT_OR_DELISTED",
                            "from_month": prev["report_month"],
                            "to_month": ym,
                            "from_market": prev["market"],
                            "to_market": "",
                            "from_name": prev["company_name"],
                            "to_name": "",
                            "from_industry": prev["industry"],
                            "to_industry": "",
                            "in_stage_a_to_month": (ym, sym) in stage_a_month_sym_mkt,
                            "stage_a_name_to_month": stage_a_month_sym_name.get((ym, sym), ""),
                            "is_special_5": sym in SPECIAL_5_SYMBOLS,
                            "is_board_transfer_stage_a": sym in board_transfer_syms,
                            "is_pre2026_delisted": sym in delisted_pre2026,
                            "source_document_id": prev["source_document_id"],
                            "verification_status": prev["verification_status"],
                        }
                    )
            elif prev is not None and curr is not None:
                mkt_chg = prev["market"] != curr["market"]
                ind_chg = prev["industry"] != curr["industry"]
                nm_chg = _normalize_company_name_for_cmp(
                    prev["company_name"]
                ) != _normalize_company_name_for_cmp(curr["company_name"])
                if mkt_chg or ind_chg or nm_chg:
                    etypes = []
                    if mkt_chg:
                        etypes.append("BOARD_TRANSFER")
                    if ind_chg:
                        etypes.append("INDUSTRY_CHANGE")
                    if nm_chg:
                        etypes.append("NAME_CHANGE")
                    change_rows.append(
                        {
                            "symbol": sym,
                            "event_type": "|".join(etypes),
                            "from_month": prev["report_month"],
                            "to_month": ym,
                            "from_market": prev["market"],
                            "to_market": curr["market"],
                            "from_name": prev["company_name"],
                            "to_name": curr["company_name"],
                            "from_industry": prev["industry"],
                            "to_industry": curr["industry"],
                            "in_stage_a_to_month": (ym, sym) in stage_a_month_sym_mkt,
                            "stage_a_name_to_month": stage_a_month_sym_name.get((ym, sym), ""),
                            "is_special_5": sym in SPECIAL_5_SYMBOLS,
                            "is_board_transfer_stage_a": sym in board_transfer_syms,
                            "is_pre2026_delisted": sym in delisted_pre2026,
                            "source_document_id": curr["source_document_id"],
                            "verification_status": curr["verification_status"],
                        }
                    )
            prev = curr

    # Special 5-symbol matrix (4947, 5317, 6446, 2448, 2888) + ticker reuse 2432
    special_matrix: dict[str, list[dict[str, Any]]] = {}
    for sym in SPECIAL_5_SYMBOLS + TICKER_REUSE_SYMBOLS:
        rows_s: list[dict[str, Any]] = []
        for ym in months_ordered:
            obs = obs_by_month_sym.get((ym, sym))
            rows_s.append(
                {
                    "report_month": ym,
                    "expected_in_stage_a": (ym, sym) in stage_a_month_sym_mkt,
                    "stage_a_market": stage_a_month_sym_mkt.get((ym, sym), ""),
                    "stage_a_name": stage_a_month_sym_name.get((ym, sym), ""),
                    "observed_in_mops": obs is not None,
                    "mops_market": obs["market"] if obs else "",
                    "mops_company_type": obs["company_type"] if obs else "",
                    "mops_name": obs["company_name"] if obs else "",
                    "mops_industry": obs["industry"] if obs else "",
                    "verification_status": obs["verification_status"] if obs else "",
                    "source_document_id": obs["source_document_id"] if obs else "",
                }
            )
        special_matrix[sym] = rows_s

    # Build prototype PIT revisions Parquet (strictly non-overlapping half-open intervals)
    proto_records: list[dict[str, Any]] = []
    for sym in all_seen_syms:
        # Collect observed month slices in order; each snapshot represents its observed
        # pilot month interval [YYYY-MM-01, next_month-01) so we never fabricate unobserved
        # months between 2019-01 and 2023-06!
        for ym in months_ordered:
            obs = obs_by_month_sym.get((ym, sym))
            if obs is None:
                continue
            issuer_id = _build_issuer_id(sym, obs["company_name"], ym)
            proto_records.append(
                make_revision_record(
                    symbol=sym,
                    issuer_id=issuer_id,
                    market=obs["market"],
                    group_id=_group_id_for_l1(obs["industry"]),
                    group_name=obs["industry"],
                    group_type="L1_OFFICIAL_INDUSTRY",
                    effective_from=conservative_report_start(ym),
                    effective_to=conservative_next_month_start(ym),
                    available_at=obs["available_at"],
                    announcement_at=None,
                    vendor_revised_at=obs["vendor_revised_at"],
                    retrieved_at=obs["retrieved_at"],
                    source="mops_t21sc03",
                    source_document_id=obs["source_document_id"],
                    revision=1,
                    confidence=obs["confidence"],
                    verification_status=obs["verification_status"],
                    is_primary=True,
                    notes=obs["notes"],
                )
            )

    proto_df = pd.DataFrame(proto_records)
    store = PITClassificationStore(proto_df)
    store.to_parquet(PARQUET_PATH)

    # Verify live-pilot Parquet with PITClassificationStore sanity checks
    # 1. 2025-12 must be completely invisible at as_of = 2025-12-31T23:59:59+08:00
    pre_2026_hist = store.dataframe
    pre_2026_check_as_of = pd.Timestamp("2025-12-31T23:59:59+08:00")
    dec2025_leaks = 0
    for r in pre_2026_hist.itertuples(index=False):
        if (
            "2025-12" in r.source_document_id
            and pd.notna(r.available_at)
            and r.available_at <= pre_2026_check_as_of
        ):
            dec2025_leaks += 1

    # Structural break summary
    ind_by_month_mkt: dict[str, dict[str, Any]] = {}
    for ym in months_ordered:
        ind_by_month_mkt[ym] = {}
        for mkt in ("TWSE", "TPEX"):
            inds = sorted(month_doc_industries[ym][mkt])
            ind_by_month_mkt[ym][mkt] = {
                "industry_count": len(inds),
                "new4_present": sorted(set(inds) & POST_2023_NEW4),
                "tourism_old_present": TOURISM_OLD in inds,
                "tourism_new_present": TOURISM_NEW in inds,
                "ecommerce_present": "電子商務" in inds,
                "trade_retail_present": "貿易百貨" in inds,
                "industries": inds,
            }

    # Count unique event types in pilot_classification_changes.csv
    change_type_counts = Counter(r["event_type"] for r in change_rows)

    cov_df = pd.DataFrame(coverage_rows)
    chg_df = pd.DataFrame(change_rows)
    cov_path = EXP_DIR / "pilot_industry_coverage.csv"
    chg_path = EXP_DIR / "pilot_classification_changes.csv"
    diag_path = EXP_DIR / "pilot_audit_diagnostics.json"

    cov_df.to_csv(cov_path, index=False, encoding="utf-8")
    chg_df.to_csv(chg_path, index=False, encoding="utf-8")

    # Watchlist spot checks across probe months
    watchlist_matrix: dict[str, dict[str, str]] = {}
    for sym in KNOWN_RECLASSIFIED_WATCHLIST:
        row_map: dict[str, str] = {}
        for ym in months_ordered:
            obs = obs_by_month_sym.get((ym, sym))
            row_map[ym] = (
                f"{obs['market']}|{obs['company_name']}|{obs['industry']}" if obs else "ABSENT"
            )
        watchlist_matrix[sym] = row_map

    # Name overwrite audit across renamed stocks
    renamed_audit: list[dict[str, Any]] = []
    for sym in sorted(renamed_syms):
        obs_19 = obs_by_month_sym.get(("2019-01", sym))
        sa_19 = stage_a_month_sym_name.get(("2019-01", sym), "")
        sa_lat = stage_a_latest_name.get(sym, "")
        if (
            obs_19
            and sa_19
            and _normalize_company_name_for_cmp(sa_19) != _normalize_company_name_for_cmp(sa_lat)
        ):
            m_nm = _normalize_company_name_for_cmp(obs_19["company_name"])
            s_nm = _normalize_company_name_for_cmp(sa_19)
            l_nm = _normalize_company_name_for_cmp(sa_lat)
            renamed_audit.append(
                {
                    "symbol": sym,
                    "stage_a_2019_01_name": sa_19,
                    "mops_2019_01_name": obs_19["company_name"],
                    "stage_a_2025_latest_name": sa_lat,
                    "verdict": (
                        "MATCH_HISTORICAL_2019"
                        if m_nm == s_nm
                        else ("OVERWRITTEN_TO_LATEST" if m_nm == l_nm else "DIFF_OTHER")
                    ),
                }
            )

    diagnostics: dict[str, Any] = {
        "experiment": "EXP003B.1",
        "manifest_total_attempts": len(manifest_rows),
        "manifest_budget_max": MAX_HTTP_REQUESTS,
        "documents_200_ok": len(ok_docs),
        "documents_failed": len(manifest_rows) - len(ok_docs),
        "dec2025_leaks_at_2025_12_31": dec2025_leaks,
        "prototype_parquet_path": str(PARQUET_PATH),
        "prototype_parquet_rows": len(proto_df),
        "document_summaries": doc_summaries,
        "monthly_match_vs_stage_a": monthly_match_summary,
        "structural_break_by_month_market": ind_by_month_mkt,
        "special_5_and_ticker_reuse_matrix": special_matrix,
        "watchlist_matrix": watchlist_matrix,
        "renamed_stocks_2019_01_audit": renamed_audit,
        "renamed_stocks_2019_01_verdict_counts": dict(Counter(r["verdict"] for r in renamed_audit)),
        "change_event_type_counts": dict(change_type_counts),
        "outputs": {
            "pilot_industry_coverage_csv": str(cov_path),
            "pilot_classification_changes_csv": str(chg_path),
            "pilot_audit_diagnostics_json": str(diag_path),
            "industry_membership_revisions_parquet": str(PARQUET_PATH),
        },
    }
    diag_path.write_text(json.dumps(diagnostics, ensure_ascii=False, indent=2), encoding="utf-8")
    return diagnostics


def main() -> None:
    ap = argparse.ArgumentParser(description="EXP003B.1 MOPS t21sc03 live pilot & offline audit")
    ap.add_argument("--mode", choices=["fetch", "analyze"], required=True)
    args = ap.parse_args()
    if args.mode == "fetch":
        res = run_live_fetch()
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        diag = run_offline_analyze()
        print(
            json.dumps(
                {
                    "manifest_total_attempts": diag["manifest_total_attempts"],
                    "documents_200_ok": diag["documents_200_ok"],
                    "prototype_parquet_rows": diag["prototype_parquet_rows"],
                    "dec2025_leaks_at_2025_12_31": diag["dec2025_leaks_at_2025_12_31"],
                    "renamed_stocks_2019_01_verdict_counts": diag[
                        "renamed_stocks_2019_01_verdict_counts"
                    ],
                    "change_event_type_counts": diag["change_event_type_counts"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
