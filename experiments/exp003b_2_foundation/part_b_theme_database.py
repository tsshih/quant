"""Part B: Prospective L3 Theme Database prototype (EXP003B.2).

Implements an immutable, bi-temporal, evidence-gated theme membership database:
- 4 Parquet tables: theme_registry, theme_criteria_revisions,
  theme_evidence_registry, theme_membership_revisions
- 9 initial prospective themes (ZERO fabricated real stock memberships)
- Mandatory API:
  register_theme, revise_theme_criteria, register_evidence,
  add_membership, remove_membership, revise_membership,
  get_theme_members, get_symbol_themes, get_membership_history,
  export_snapshot, validate_snapshot
- Enforces: one-to-many multi-theme membership, evidence provenance,
  no historical backfilling before theme_created_at, unknown available_at
  never defaulted, conflicting sources, late info, revocation,
  evidence expiration, and SHA-256 tamper-evident snapshots.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
EXP_DIR = Path(__file__).resolve().parent
DEFAULT_DB_DIR = REPO_ROOT / "data/exp003b_2_foundation/theme_db"
TAIPEI_TZ = ZoneInfo("Asia/Taipei")
_UNSET: Any = object()

VALID_EVENT_TYPES = frozenset({"ADD", "REMOVE", "REVISE", "REVOKE"})
VALID_ROLES = frozenset({"CORE", "PERIPHERAL", "SPECULATIVE"})
VALID_VERIFICATION = frozenset(
    {
        "VERIFIED_FILING",
        "VERIFIED_OFFICIAL",
        "PARTIALLY_VERIFIED",
        "MEDIA_CONSENSUS",
        "UNVERIFIED",
    }
)
VALID_LICENSES = frozenset(
    {
        "PUBLIC_OFFICIAL",
        "PUBLIC_FILING",
        "PERSONAL_RESEARCH_ONLY",
        "COMMERCIAL_LICENSED",
        "RESTRICTED_DO_NOT_SCRAPE",
    }
)


class ThemeDatabaseError(ValueError):
    """Raised on schema, provenance, anti-backfill, or snapshot integrity violations."""


def _to_taipei_ts(val: Any, *, field_name: str) -> pd.Timestamp | None:
    if val is None or val is pd.NaT:
        return None
    if isinstance(val, float) and np.isnan(val):
        return None
    if isinstance(val, pd.Timestamp):
        if pd.isna(val):
            return None
        if val.tzinfo is None:
            raise ThemeDatabaseError(f"{field_name} must be timezone-aware, got naive Timestamp")
        return val.tz_convert(TAIPEI_TZ).as_unit("ns")
    if isinstance(val, datetime):
        if pd.isna(val):
            return None
        if val.tzinfo is None:
            raise ThemeDatabaseError(f"{field_name} must be timezone-aware, got naive datetime")
        return pd.Timestamp(val).tz_convert(TAIPEI_TZ).as_unit("ns")
    if isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in {"nat", "none", "nan", "unknown"}:
            return None
        ts = pd.Timestamp(s)
        if pd.isna(ts) or ts.tzinfo is None:
            raise ThemeDatabaseError(f"{field_name} must include timezone offset: {val!r}")
        return ts.tz_convert(TAIPEI_TZ).as_unit("ns")
    raise ThemeDatabaseError(f"Unsupported timestamp for {field_name}: {val!r}")


def _to_date(val: Any, *, field_name: str) -> date | None:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return None
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.date()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or s.lower() in {"nat", "none", "nan"}:
        return None
    return date.fromisoformat(s[:10])


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _utc_ns(ts: pd.Timestamp) -> int:
    return ts.tz_convert("UTC").as_unit("ns").value


INITIAL_9_THEMES: list[dict[str, Any]] = [
    {
        "theme_id": "L3_CYBERSECURITY",
        "theme_code": "CYBERSECURITY",
        "name_zh": "資安",
        "name_en": "Cybersecurity",
        "inclusion_criteria": (
            "Security software, firewall/UTM, MDR/SOC managed services, zero-trust/IAM, "
            "or PKI/endpoint security accounting for material disclosed revenue or core product."
        ),
        "exclusion_criteria": (
            "General IT system integrators with no disclosed security product line or pure "
            "media speculation."
        ),
        "evidence_requirements": (
            "MOPS annual/quarterly report segment note, earnings call deck, or official "
            "contract announcement."
        ),
        "confidence_threshold": 0.70,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "365d_evidence_ttl_requires_reverification",
    },
    {
        "theme_id": "L3_SILICON_PHOTONICS",
        "theme_code": "SILICON_PHOTONICS",
        "name_zh": "矽光子",
        "name_en": "Silicon Photonics",
        "inclusion_criteria": (
            "CPO (co-packaged optics), silicon photonics IC design, epi-wafer, optical engine, "
            "or SiPh test/inspection equipment disclosed in filings or earnings calls."
        ),
        "exclusion_criteria": (
            "Legacy passive fiber cable makers without SiPh/CPO R&D or customer qualification."
        ),
        "evidence_requirements": (
            "Primary filing, earnings call presentation, or verified customer qualification PR."
        ),
        "confidence_threshold": 0.75,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "180d_evidence_ttl_fast_moving_tech",
    },
    {
        "theme_id": "L3_OPTICAL_COMMUNICATION",
        "theme_code": "OPTICAL_COMMUNICATION",
        "name_zh": "光通訊",
        "name_en": "Optical Communication",
        "inclusion_criteria": (
            "Optical transceivers (100G/400G/800G+), laser diodes, PD/LD chips, optical "
            "sub-assemblies (OSA), or active/passive fiber-optic telecom modules."
        ),
        "exclusion_criteria": (
            "Pure wireless/RF telecom operators or general copper cabling manufacturers."
        ),
        "evidence_requirements": "MOPS segment/product mix disclosure or earnings call deck.",
        "confidence_threshold": 0.70,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "365d_evidence_ttl_requires_reverification",
    },
    {
        "theme_id": "L3_THERMAL_MANAGEMENT",
        "theme_code": "THERMAL_MANAGEMENT",
        "name_zh": "散熱",
        "name_en": "Thermal Management",
        "inclusion_criteria": (
            "Vapor chambers (VC), cold plates, CDUs, manifolds, heat pipes, high-wattage "
            "server fans, or liquid-cooling systems with verified revenue or mass production."
        ),
        "exclusion_criteria": (
            "Standard HVAC/home appliance manufacturers with no data-center/electronics cooling."
        ),
        "evidence_requirements": (
            "Filing product mix, earnings call liquid-cooling disclosure, or official notice."
        ),
        "confidence_threshold": 0.70,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "270d_evidence_ttl_requires_reverification",
    },
    {
        "theme_id": "L3_ADVANCED_PACKAGING",
        "theme_code": "ADVANCED_PACKAGING",
        "name_zh": "先進封裝",
        "name_en": "Advanced Packaging",
        "inclusion_criteria": (
            "CoWoS/SoIC/InFO/FOPLP/2.5D/3D OSAT, front/back-end wet-process & inspection tools, "
            "ABF substrates, advanced molding/underfill materials, or bonding equipment."
        ),
        "exclusion_criteria": (
            "Pure legacy wire-bond packaging or general PCB makers lacking ABF/FOPLP exposure."
        ),
        "evidence_requirements": (
            "Primary filing, earnings call equipment/capacity disclosure, or official PR."
        ),
        "confidence_threshold": 0.75,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "180d_evidence_ttl_fast_moving_tech",
    },
    {
        "theme_id": "L3_ROBOTICS",
        "theme_code": "ROBOTICS",
        "name_zh": "機器人",
        "name_en": "Robotics",
        "inclusion_criteria": (
            "Industrial/collaborative robotic arms, harmonic/RV reducers, servo motors/drives, "
            "ball screws, machine vision, or humanoid actuator components with verified products."
        ),
        "exclusion_criteria": (
            "Generic factory automation resellers or consumer toys with no industrial robotics."
        ),
        "evidence_requirements": "MOPS annual report product mix or earnings call disclosure.",
        "confidence_threshold": 0.70,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "270d_evidence_ttl_requires_reverification",
    },
    {
        "theme_id": "L3_MEMORY",
        "theme_code": "MEMORY",
        "name_zh": "記憶體",
        "name_en": "Memory",
        "inclusion_criteria": (
            "DRAM, NAND Flash, HBM supply chain, NOR Flash, memory controller ICs, "
            "memory modules, or memory-dedicated OSAT/testing."
        ),
        "exclusion_criteria": (
            "General logic foundry or IT distributors with immaterial memory revenue share."
        ),
        "evidence_requirements": "MOPS segment/product revenue disclosure or official filing.",
        "confidence_threshold": 0.75,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "365d_evidence_ttl_requires_reverification",
    },
    {
        "theme_id": "L3_AI_SERVER",
        "theme_code": "AI_SERVER",
        "name_zh": "AI 伺服器",
        "name_en": "AI Server",
        "inclusion_criteria": (
            "GPU/ASIC AI server ODM/OEM, BMC ICs, server rail kits, chassis, high-layer "
            "CCL/PCB, high-speed interconnects, or high-wattage server PSU with verified shipments."
        ),
        "exclusion_criteria": (
            "Consumer PC assemblers or unverified rumor-only component suppliers."
        ),
        "evidence_requirements": (
            "Primary filing, earnings call shipment guidance, or verified MOPS announcement."
        ),
        "confidence_threshold": 0.70,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "180d_evidence_ttl_fast_moving_tech",
    },
    {
        "theme_id": "L3_LEO_SATELLITE",
        "theme_code": "LEO_SATELLITE",
        "name_zh": "低軌衛星",
        "name_en": "LEO Satellite",
        "inclusion_criteria": (
            "Ground-station user terminals, phased-array antennas, satellite RF/microwave "
            "modules, HDI/rigid-flex satellite PCBs, or verified space-grade harness/enclosures."
        ),
        "exclusion_criteria": (
            "General telecom carriers or terrestrial Wi-Fi equipment without satellite shipments."
        ),
        "evidence_requirements": (
            "Primary filing, earnings call LEO customer program confirmation, or official notice."
        ),
        "confidence_threshold": 0.75,
        "review_frequency": "QUARTERLY",
        "expiration_policy": "270d_evidence_ttl_requires_reverification",
    },
]


class ProspectiveThemeDatabase:
    """Append-only, bi-temporal, evidence-gated prospective L3 theme database."""

    def __init__(self, db_dir: Path = DEFAULT_DB_DIR) -> None:
        self.db_dir = Path(db_dir)
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self._themes_path = self.db_dir / "theme_registry.parquet"
        self._criteria_path = self.db_dir / "theme_criteria_revisions.parquet"
        self._evidence_path = self.db_dir / "theme_evidence_registry.parquet"
        self._members_path = self.db_dir / "theme_membership_revisions.parquet"

        self._themes: list[dict[str, Any]] = []
        self._criteria: list[dict[str, Any]] = []
        self._evidence: list[dict[str, Any]] = []
        self._members: list[dict[str, Any]] = []
        self._load_if_exists()

    def _load_if_exists(self) -> None:
        if self._themes_path.exists():
            self._themes = self._normalize_loaded_rows(
                pd.read_parquet(self._themes_path).to_dict("records"),
                date_cols=(),
                ts_cols=("theme_created_at",),
            )
        if self._criteria_path.exists():
            self._criteria = self._normalize_loaded_rows(
                pd.read_parquet(self._criteria_path).to_dict("records"),
                date_cols=("effective_from",),
                ts_cols=("available_at",),
            )
        if self._evidence_path.exists():
            self._evidence = self._normalize_loaded_rows(
                pd.read_parquet(self._evidence_path).to_dict("records"),
                date_cols=(),
                ts_cols=("published_at", "captured_at", "available_at", "expires_at"),
            )
        if self._members_path.exists():
            self._members = self._normalize_loaded_rows(
                pd.read_parquet(self._members_path).to_dict("records"),
                date_cols=("effective_from", "effective_to"),
                ts_cols=("available_at", "announcement_at", "retrieved_at"),
            )

    @staticmethod
    def _normalize_loaded_rows(
        rows: list[dict[str, Any]],
        *,
        date_cols: tuple[str, ...],
        ts_cols: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for raw in rows:
            r = dict(raw)
            for dc in date_cols:
                if dc in r:
                    r[dc] = _to_date(r[dc], field_name=dc)
            for tc in ts_cols:
                if tc in r:
                    ts = _to_taipei_ts(r[tc], field_name=tc)
                    r[tc] = ts.isoformat() if ts is not None else None
            normalized.append(r)
        return normalized

    def _persist(self) -> None:
        self._write_parquet(self._themes_path, self._themes, _THEME_COLS)
        self._write_parquet(self._criteria_path, self._criteria, _CRITERIA_COLS)
        self._write_parquet(self._evidence_path, self._evidence, _EVIDENCE_COLS)
        self._write_parquet(self._members_path, self._members, _MEMBER_COLS)

    @staticmethod
    def _write_parquet(path: Path, rows: list[dict[str, Any]], cols: tuple[str, ...]) -> None:
        df = pd.DataFrame(rows, columns=list(cols)) if rows else pd.DataFrame(columns=list(cols))
        tmp = path.with_suffix(".parquet.tmp")
        df.to_parquet(tmp, index=False)
        tmp.replace(path)

    def _get_theme(self, theme_id: str) -> dict[str, Any]:
        for t in self._themes:
            if t["theme_id"] == theme_id:
                return t
        raise ThemeDatabaseError(f"Unknown theme_id: {theme_id}")

    def _evidence_map(self) -> dict[str, dict[str, Any]]:
        return {str(e["evidence_id"]): e for e in self._evidence}

    def _validate_evidence_ids(self, evidence_ids: Sequence[str]) -> list[str]:
        cleaned = [str(eid).strip() for eid in evidence_ids if str(eid).strip()]
        if not cleaned:
            raise ThemeDatabaseError("evidence_ids must be non-empty; unverified lists forbidden")
        emap = self._evidence_map()
        missing = [eid for eid in cleaned if eid not in emap]
        if missing:
            raise ThemeDatabaseError(f"Unknown evidence_ids not in evidence registry: {missing}")
        return sorted(set(cleaned))

    def _next_revision(self, theme_id: str, issuer_id: str, effective_from: date) -> int:
        revs = [
            int(r["revision"])
            for r in self._members
            if r["theme_id"] == theme_id
            and r["issuer_id"] == issuer_id
            and r["effective_from"] == effective_from
        ]
        return max(revs) + 1 if revs else 1

    # ------------------------------------------------------------------
    # Required API
    # ------------------------------------------------------------------

    def register_theme(
        self,
        *,
        theme_id: str,
        theme_code: str,
        name_zh: str,
        name_en: str,
        created_at: datetime | pd.Timestamp | str,
        inclusion_criteria: str,
        exclusion_criteria: str,
        evidence_requirements: str,
        confidence_threshold: float,
        review_frequency: str,
        expiration_policy: str,
        criteria_version: int = 1,
        status: str = "PROSPECTIVE_ACTIVE",
    ) -> None:
        tid = str(theme_id).strip()
        if any(t["theme_id"] == tid for t in self._themes):
            raise ThemeDatabaseError(f"Theme already registered: {tid}")
        ts = _to_taipei_ts(created_at, field_name="created_at")
        if ts is None:
            raise ThemeDatabaseError("theme created_at must not be null")
        if not (0.0 <= float(confidence_threshold) <= 1.0):
            raise ThemeDatabaseError("confidence_threshold must be in [0.0, 1.0]")

        self._themes.append(
            {
                "theme_id": tid,
                "theme_code": str(theme_code).strip(),
                "name_zh": str(name_zh).strip(),
                "name_en": str(name_en).strip(),
                "status": str(status).strip(),
                "theme_created_at": ts.isoformat(),
                "latest_criteria_version": int(criteria_version),
                "confidence_threshold": float(confidence_threshold),
                "review_frequency": str(review_frequency).strip(),
                "expiration_policy": str(expiration_policy).strip(),
            }
        )
        self._criteria.append(
            {
                "theme_id": tid,
                "criteria_version": int(criteria_version),
                "effective_from": ts.date(),
                "available_at": ts.isoformat(),
                "inclusion_criteria": str(inclusion_criteria).strip(),
                "exclusion_criteria": str(exclusion_criteria).strip(),
                "evidence_requirements": str(evidence_requirements).strip(),
                "confidence_threshold": float(confidence_threshold),
                "review_frequency": str(review_frequency).strip(),
                "expiration_policy": str(expiration_policy).strip(),
            }
        )
        self._persist()

    def revise_theme_criteria(
        self,
        *,
        theme_id: str,
        criteria_version: int,
        effective_from: date,
        available_at: datetime | pd.Timestamp | str,
        inclusion_criteria: str,
        exclusion_criteria: str,
        evidence_requirements: str,
        confidence_threshold: float,
        review_frequency: str,
        expiration_policy: str,
    ) -> None:
        theme = self._get_theme(theme_id)
        ts = _to_taipei_ts(available_at, field_name="available_at")
        if ts is None:
            raise ThemeDatabaseError("criteria available_at must not be null")
        ef = _to_date(effective_from, field_name="effective_from")
        if ef is None:
            raise ThemeDatabaseError("criteria effective_from must not be null")
        if not (0.0 <= float(confidence_threshold) <= 1.0):
            raise ThemeDatabaseError("confidence_threshold must be in [0.0, 1.0]")
        if any(
            c["theme_id"] == theme_id and int(c["criteria_version"]) == int(criteria_version)
            for c in self._criteria
        ):
            raise ThemeDatabaseError(f"Criteria version {criteria_version} already exists")
        self._criteria.append(
            {
                "theme_id": theme_id,
                "criteria_version": int(criteria_version),
                "effective_from": ef,
                "available_at": ts.isoformat(),
                "inclusion_criteria": str(inclusion_criteria).strip(),
                "exclusion_criteria": str(exclusion_criteria).strip(),
                "evidence_requirements": str(evidence_requirements).strip(),
                "confidence_threshold": float(confidence_threshold),
                "review_frequency": str(review_frequency).strip(),
                "expiration_policy": str(expiration_policy).strip(),
            }
        )
        if int(criteria_version) > int(theme["latest_criteria_version"]):
            theme["latest_criteria_version"] = int(criteria_version)
            theme["confidence_threshold"] = float(confidence_threshold)
        self._persist()

    def resolve_theme_criteria(
        self,
        theme_id: str,
        as_of: datetime | pd.Timestamp | str,
    ) -> dict[str, Any] | None:
        """Resolve PIT-active criteria for ``theme_id`` strictly as of ``as_of``.

        Filters by theme creation time, criteria ``available_at <= as_of``, and
        ``effective_from <= as_of.date()``, selecting the highest
        ``(effective_from, criteria_version, available_at)`` revision.
        Never reads mutable ``theme_registry.confidence_threshold``.
        """
        as_of_ts = _to_taipei_ts(as_of, field_name="as_of")
        if as_of_ts is None:
            raise ThemeDatabaseError("as_of must not be null")
        as_of_ns = _utc_ns(as_of_ts)
        target_d = as_of_ts.date()

        theme = self._get_theme(theme_id)
        created_ts = _to_taipei_ts(theme["theme_created_at"], field_name="theme_created_at")
        if created_ts is None or _utc_ns(created_ts) > as_of_ns:
            return None

        candidates: list[tuple[tuple[date, int, int], dict[str, Any]]] = []
        for c in self._criteria:
            if c["theme_id"] != theme_id:
                continue
            av_ts = _to_taipei_ts(c.get("available_at"), field_name="available_at")
            if av_ts is None or _utc_ns(av_ts) > as_of_ns:
                continue
            ef = _to_date(c.get("effective_from"), field_name="effective_from")
            if ef is None or ef > target_d:
                continue
            candidates.append(((ef, int(c["criteria_version"]), _utc_ns(av_ts)), c))

        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return dict(candidates[-1][1])

    def register_evidence(
        self,
        *,
        evidence_id: str,
        evidence_type: str,
        source_url: str,
        captured_at: datetime | pd.Timestamp | str,
        excerpt_hash: str,
        license_class: str,
        published_at: datetime | pd.Timestamp | str | None = None,
        available_at: datetime | pd.Timestamp | str | None = _UNSET,
        expires_at: datetime | pd.Timestamp | str | None = None,
        is_primary_filing: bool = False,
        notes: str = "",
    ) -> None:
        eid = str(evidence_id).strip()
        if any(e["evidence_id"] == eid for e in self._evidence):
            raise ThemeDatabaseError(f"Duplicate evidence_id: {eid}")
        if license_class not in VALID_LICENSES:
            raise ThemeDatabaseError(f"Invalid license_class: {license_class}")
        if license_class == "RESTRICTED_DO_NOT_SCRAPE":
            raise ThemeDatabaseError(
                "Restricted sources cannot be registered as automated evidence"
            )
        cap_ts = _to_taipei_ts(captured_at, field_name="captured_at")
        if cap_ts is None:
            raise ThemeDatabaseError("evidence captured_at must not be null")
        pub_ts = _to_taipei_ts(published_at, field_name="published_at")
        exp_ts = _to_taipei_ts(expires_at, field_name="expires_at")
        if available_at is _UNSET:
            avail_ts = max(pub_ts, cap_ts) if pub_ts is not None else cap_ts
        else:
            avail_ts = _to_taipei_ts(available_at, field_name="available_at")
        self._evidence.append(
            {
                "evidence_id": eid,
                "evidence_type": str(evidence_type).strip(),
                "source_url": str(source_url).strip(),
                "published_at": pub_ts.isoformat() if pub_ts is not None else None,
                "captured_at": cap_ts.isoformat(),
                "available_at": avail_ts.isoformat() if avail_ts is not None else None,
                "expires_at": exp_ts.isoformat() if exp_ts is not None else None,
                "excerpt_hash": str(excerpt_hash).strip(),
                "license_class": str(license_class).strip(),
                "is_primary_filing": bool(is_primary_filing),
                "notes": str(notes),
            }
        )
        self._persist()

    def add_membership(
        self,
        *,
        theme_id: str,
        symbol: str,
        issuer_id: str,
        effective_from: date,
        available_at: datetime | pd.Timestamp | str | None,
        evidence_ids: Sequence[str],
        confidence: float,
        source: str,
        verification_status: str = "VERIFIED_FILING",
        membership_role: str = "CORE",
        announcement_at: datetime | pd.Timestamp | str | None = None,
        retrieved_at: datetime | pd.Timestamp | str | None = None,
        effective_to: date | None = None,
        conflict_flag: bool = False,
        notes: str = "",
    ) -> dict[str, Any]:
        theme = self._get_theme(theme_id)
        ef = _to_date(effective_from, field_name="effective_from")
        et = _to_date(effective_to, field_name="effective_to")
        if ef is None:
            raise ThemeDatabaseError("effective_from must not be null")
        created_date = _to_taipei_ts(
            theme["theme_created_at"], field_name="theme_created_at"
        ).date()
        if ef < created_date:
            raise ThemeDatabaseError(
                f"Historical backfilling forbidden: effective_from ({ef}) < "
                f"theme_created_at ({created_date}) for {theme_id}"
            )
        if et is not None and et < ef:
            raise ThemeDatabaseError(f"effective_to ({et}) < effective_from ({ef})")
        if verification_status not in VALID_VERIFICATION:
            raise ThemeDatabaseError(f"Invalid verification_status: {verification_status}")
        if membership_role not in VALID_ROLES:
            raise ThemeDatabaseError(f"Invalid membership_role: {membership_role}")
        if not (0.0 <= float(confidence) <= 1.0):
            raise ThemeDatabaseError("confidence must be in [0.0, 1.0]")

        eids = self._validate_evidence_ids(evidence_ids)
        avail_ts = _to_taipei_ts(available_at, field_name="available_at")
        ann_ts = _to_taipei_ts(announcement_at, field_name="announcement_at")
        ret_ts = _to_taipei_ts(retrieved_at, field_name="retrieved_at") or pd.Timestamp.now(
            tz=TAIPEI_TZ
        ).as_unit("ns")

        pit_crit = self.resolve_theme_criteria(theme_id, avail_ts) if avail_ts is not None else None
        recorded_crit_ver = (
            int(pit_crit["criteria_version"])
            if pit_crit is not None
            else int(theme["latest_criteria_version"])
        )

        rev = self._next_revision(theme_id, str(issuer_id).strip(), ef)
        rec = {
            "theme_id": theme_id,
            "symbol": str(symbol).strip(),
            "issuer_id": str(issuer_id).strip(),
            "event_type": "ADD",
            "effective_from": ef,
            "effective_to": et,
            "available_at": avail_ts.isoformat() if avail_ts is not None else None,
            "announcement_at": ann_ts.isoformat() if ann_ts is not None else None,
            "retrieved_at": ret_ts.isoformat(),
            "revision": rev,
            "membership_role": membership_role,
            "confidence": float(confidence),
            "verification_status": verification_status,
            "source": str(source).strip(),
            "evidence_ids_json": json.dumps(eids, ensure_ascii=False),
            "conflict_flag": bool(conflict_flag),
            "criteria_version": recorded_crit_ver,
            "notes": str(notes),
        }
        self._members.append(rec)
        self._persist()
        return rec

    def remove_membership(
        self,
        *,
        theme_id: str,
        symbol: str,
        issuer_id: str,
        effective_from: date,
        effective_to: date,
        available_at: datetime | pd.Timestamp | str | None,
        evidence_ids: Sequence[str],
        source: str,
        reason: str = "",
        announcement_at: datetime | pd.Timestamp | str | None = None,
    ) -> dict[str, Any]:
        return self.revise_membership(
            theme_id=theme_id,
            symbol=symbol,
            issuer_id=issuer_id,
            effective_from=effective_from,
            effective_to=effective_to,
            available_at=available_at,
            evidence_ids=evidence_ids,
            source=source,
            event_type="REMOVE",
            announcement_at=announcement_at,
            notes=reason,
        )

    def revise_membership(
        self,
        *,
        theme_id: str,
        symbol: str,
        issuer_id: str,
        effective_from: date,
        available_at: datetime | pd.Timestamp | str | None,
        evidence_ids: Sequence[str],
        source: str,
        event_type: str = "REVISE",
        effective_to: date | None = None,
        confidence: float | None = None,
        verification_status: str | None = None,
        membership_role: str | None = None,
        conflict_flag: bool | None = None,
        announcement_at: datetime | pd.Timestamp | str | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        if event_type not in VALID_EVENT_TYPES:
            raise ThemeDatabaseError(f"Invalid event_type: {event_type}")
        ef = _to_date(effective_from, field_name="effective_from")
        et = _to_date(effective_to, field_name="effective_to")
        if ef is None:
            raise ThemeDatabaseError("effective_from must not be null")
        iid = str(issuer_id).strip()
        prior = [
            r
            for r in self._members
            if r["theme_id"] == theme_id and r["issuer_id"] == iid and r["effective_from"] == ef
        ]
        if not prior:
            raise ThemeDatabaseError(
                f"Cannot revise non-existent membership ({theme_id}, {iid}, {ef})"
            )
        prev = max(prior, key=lambda r: int(r["revision"]))
        final_et = et if et is not None else prev["effective_to"]
        if final_et is not None and final_et < ef:
            raise ThemeDatabaseError(f"effective_to ({final_et}) < effective_from ({ef})")

        eids = self._validate_evidence_ids(evidence_ids)
        avail_ts = _to_taipei_ts(available_at, field_name="available_at")
        ann_ts = _to_taipei_ts(announcement_at, field_name="announcement_at")
        ret_ts = pd.Timestamp.now(tz=TAIPEI_TZ).as_unit("ns")
        conf = float(prev["confidence"]) if confidence is None else float(confidence)
        if not (0.0 <= conf <= 1.0):
            raise ThemeDatabaseError("confidence must be in [0.0, 1.0]")
        vs = prev["verification_status"] if verification_status is None else verification_status
        if vs not in VALID_VERIFICATION:
            raise ThemeDatabaseError(f"Invalid verification_status: {vs}")
        role = prev["membership_role"] if membership_role is None else membership_role
        if role not in VALID_ROLES:
            raise ThemeDatabaseError(f"Invalid membership_role: {role}")
        cflag = bool(prev["conflict_flag"]) if conflict_flag is None else bool(conflict_flag)

        rec = {
            "theme_id": theme_id,
            "symbol": str(symbol).strip(),
            "issuer_id": iid,
            "event_type": event_type,
            "effective_from": ef,
            "effective_to": final_et,
            "available_at": avail_ts.isoformat() if avail_ts is not None else None,
            "announcement_at": ann_ts.isoformat() if ann_ts is not None else None,
            "retrieved_at": ret_ts.isoformat(),
            "revision": int(prev["revision"]) + 1,
            "membership_role": role,
            "confidence": conf,
            "verification_status": vs,
            "source": str(source).strip(),
            "evidence_ids_json": json.dumps(eids, ensure_ascii=False),
            "conflict_flag": cflag,
            "criteria_version": int(prev["criteria_version"]),
            "notes": str(notes),
        }
        self._members.append(rec)
        self._persist()
        return rec

    @staticmethod
    def _evidence_is_pit_valid(
        ev: dict[str, Any],
        as_of_ns: int,
        *,
        include_expired_evidence: bool,
    ) -> bool:
        cap_ts = _to_taipei_ts(ev.get("captured_at"), field_name="captured_at")
        if cap_ts is None or _utc_ns(cap_ts) > as_of_ns:
            return False
        pub_ts = _to_taipei_ts(ev.get("published_at"), field_name="published_at")
        if pub_ts is not None and _utc_ns(pub_ts) > as_of_ns:
            return False
        if "available_at" in ev:
            ev_av_ts = _to_taipei_ts(ev.get("available_at"), field_name="available_at")
            if ev_av_ts is None or _utc_ns(ev_av_ts) > as_of_ns:
                return False
        else:
            ev_av_ts = max(pub_ts, cap_ts) if pub_ts is not None else cap_ts
            if _utc_ns(ev_av_ts) > as_of_ns:
                return False
        if not include_expired_evidence:
            exp_ts = _to_taipei_ts(ev.get("expires_at"), field_name="expires_at")
            if exp_ts is not None and _utc_ns(exp_ts) < as_of_ns:
                return False
        return True

    def _resolve_active(
        self,
        as_of: datetime | pd.Timestamp | str,
        *,
        theme_id: str | None = None,
        symbol: str | None = None,
        min_confidence: float | None = None,
        include_expired_evidence: bool = False,
        allow_conflicted: bool = False,
    ) -> pd.DataFrame:
        as_of_ts = _to_taipei_ts(as_of, field_name="as_of")
        if as_of_ts is None:
            raise ThemeDatabaseError("as_of must not be null")
        as_of_ns = _utc_ns(as_of_ts)
        target_d = as_of_ts.date()

        # Latest known revision per (theme_id, issuer_id, effective_from)
        latest: dict[tuple[str, str, date], dict[str, Any]] = {}
        for r in self._members:
            if r["available_at"] is None:
                continue
            r_ts = _to_taipei_ts(r["available_at"], field_name="available_at")
            if r_ts is None or _utc_ns(r_ts) > as_of_ns:
                continue
            key = (r["theme_id"], r["issuer_id"], r["effective_from"])
            prev = latest.get(key)
            if prev is None or int(r["revision"]) > int(prev["revision"]):
                latest[key] = r

        emap = self._evidence_map()
        crit_cache: dict[str, dict[str, Any] | None] = {}
        out_rows: list[dict[str, Any]] = []
        for r in latest.values():
            tid = r["theme_id"]
            if theme_id is not None and tid != theme_id:
                continue
            if symbol is not None and r["symbol"] != str(symbol).strip():
                continue
            # Revoked entries are inactive
            if r["event_type"] == "REMOVE" and r["effective_to"] is None:
                continue
            if r["event_type"] == "REVOKE":
                continue
            ef = r["effective_from"]
            et = r["effective_to"]
            if not (ef <= target_d and (et is None or target_d < et)):
                continue
            if not allow_conflicted and bool(r["conflict_flag"]):
                continue
            if tid not in crit_cache:
                crit_cache[tid] = self.resolve_theme_criteria(tid, as_of_ts)
            crit = crit_cache[tid]
            if crit is None:
                continue
            thresh = (
                float(crit["confidence_threshold"])
                if min_confidence is None
                else float(min_confidence)
            )
            if float(r["confidence"]) < thresh:
                continue
            eids = json.loads(r["evidence_ids_json"])
            has_valid_evidence = False
            for eid in eids:
                ev = emap.get(eid)
                if ev is None:
                    continue
                if self._evidence_is_pit_valid(
                    ev, as_of_ns, include_expired_evidence=include_expired_evidence
                ):
                    has_valid_evidence = True
                    break
            if not has_valid_evidence:
                continue
            out_rows.append(r)

        if not out_rows:
            return pd.DataFrame(columns=list(_MEMBER_COLS))
        return (
            pd.DataFrame(out_rows, columns=list(_MEMBER_COLS))
            .sort_values(["theme_id", "symbol", "issuer_id"])
            .reset_index(drop=True)
        )

    def get_theme_members(
        self,
        theme_id: str,
        as_of: datetime | pd.Timestamp | str,
        *,
        min_confidence: float | None = None,
        include_expired_evidence: bool = False,
        allow_conflicted: bool = False,
    ) -> pd.DataFrame:
        theme = self._get_theme(theme_id)
        as_of_ts = _to_taipei_ts(as_of, field_name="as_of")
        if as_of_ts is None:
            raise ThemeDatabaseError("as_of must not be null")
        created_ts = _to_taipei_ts(theme["theme_created_at"], field_name="theme_created_at")
        if created_ts is None or _utc_ns(created_ts) > _utc_ns(as_of_ts):
            return pd.DataFrame(columns=list(_MEMBER_COLS))
        return self._resolve_active(
            as_of_ts,
            theme_id=theme_id,
            min_confidence=min_confidence,
            include_expired_evidence=include_expired_evidence,
            allow_conflicted=allow_conflicted,
        )

    def get_symbol_themes(
        self,
        symbol: str,
        as_of: datetime | pd.Timestamp | str,
        *,
        min_confidence: float | None = None,
        include_expired_evidence: bool = False,
        allow_conflicted: bool = False,
    ) -> pd.DataFrame:
        return self._resolve_active(
            as_of,
            symbol=symbol,
            min_confidence=min_confidence,
            include_expired_evidence=include_expired_evidence,
            allow_conflicted=allow_conflicted,
        )

    def get_membership_history(
        self,
        *,
        symbol: str | None = None,
        theme_id: str | None = None,
        as_of: datetime | pd.Timestamp | str | None = None,
        include_unknown_availability: bool = False,
    ) -> pd.DataFrame:
        as_of_ns: int | None = None
        if as_of is not None:
            ts = _to_taipei_ts(as_of, field_name="as_of")
            if ts is None:
                raise ThemeDatabaseError("as_of must not be null")
            as_of_ns = _utc_ns(ts)

        visible_themes: set[str] | None = None
        if as_of_ns is not None:
            visible_themes = {
                t["theme_id"]
                for t in self._themes
                if (ct := _to_taipei_ts(t["theme_created_at"], field_name="theme_created_at"))
                is not None
                and _utc_ns(ct) <= as_of_ns
            }

        rows: list[dict[str, Any]] = []
        for r in self._members:
            if symbol is not None and r["symbol"] != str(symbol).strip():
                continue
            if theme_id is not None and r["theme_id"] != theme_id:
                continue
            if visible_themes is not None and r["theme_id"] not in visible_themes:
                continue
            avail_s = r["available_at"]
            if avail_s is None:
                if not include_unknown_availability:
                    continue
            elif as_of_ns is not None:
                r_ts = _to_taipei_ts(avail_s, field_name="available_at")
                if r_ts is None or _utc_ns(r_ts) > as_of_ns:
                    continue
            rows.append(r)

        if not rows:
            return pd.DataFrame(columns=list(_MEMBER_COLS))
        return (
            pd.DataFrame(rows, columns=list(_MEMBER_COLS))
            .sort_values(["theme_id", "issuer_id", "effective_from", "revision"])
            .reset_index(drop=True)
        )

    def export_snapshot(
        self,
        snapshot_id: str,
        snapshot_dir: Path,
        as_of: datetime | pd.Timestamp | str,
        *,
        prev_snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        as_of_ts = _to_taipei_ts(as_of, field_name="as_of")
        if as_of_ts is None:
            raise ThemeDatabaseError("snapshot as_of must not be null")
        as_of_ns = _utc_ns(as_of_ts)

        sdir = Path(snapshot_dir)
        if sdir.exists() and any(sdir.iterdir()):
            raise ThemeDatabaseError(f"Snapshot directory already exists and is non-empty: {sdir}")
        sdir.mkdir(parents=True, exist_ok=True)

        # Export only records visible as of snapshot timestamp (zero post-as_of leakage)
        pit_theme_rows: list[dict[str, Any]] = []
        exported_theme_ids: set[str] = set()
        for t in self._themes:
            created_ts = _to_taipei_ts(t["theme_created_at"], field_name="theme_created_at")
            if created_ts is None or _utc_ns(created_ts) > as_of_ns:
                continue
            tid = t["theme_id"]
            exported_theme_ids.add(tid)
            t_copy = dict(t)
            active_crit = self.resolve_theme_criteria(tid, as_of_ts)
            if active_crit is not None:
                t_copy["latest_criteria_version"] = int(active_crit["criteria_version"])
                t_copy["confidence_threshold"] = float(active_crit["confidence_threshold"])
                t_copy["review_frequency"] = str(active_crit["review_frequency"])
                t_copy["expiration_policy"] = str(active_crit["expiration_policy"])
            else:
                avail_crits = [
                    c
                    for c in self._criteria
                    if c["theme_id"] == tid
                    and (ct := _to_taipei_ts(c.get("available_at"), field_name="available_at"))
                    is not None
                    and _utc_ns(ct) <= as_of_ns
                ]
                if avail_crits:
                    latest_c = max(avail_crits, key=lambda c: int(c["criteria_version"]))
                    t_copy["latest_criteria_version"] = int(latest_c["criteria_version"])
                    t_copy["confidence_threshold"] = float(latest_c["confidence_threshold"])
                    t_copy["review_frequency"] = str(latest_c["review_frequency"])
                    t_copy["expiration_policy"] = str(latest_c["expiration_policy"])
            pit_theme_rows.append(t_copy)

        crit_rows = [
            c
            for c in self._criteria
            if c["theme_id"] in exported_theme_ids
            and (ct := _to_taipei_ts(c.get("available_at"), field_name="available_at")) is not None
            and _utc_ns(ct) <= as_of_ns
        ]
        ev_rows = [
            e
            for e in self._evidence
            if self._evidence_is_pit_valid(e, as_of_ns, include_expired_evidence=True)
        ]
        mem_rows = [
            m
            for m in self._members
            if m["theme_id"] in exported_theme_ids
            and m["available_at"] is not None
            and (mt := _to_taipei_ts(m["available_at"], field_name="available_at")) is not None
            and _utc_ns(mt) <= as_of_ns
        ]

        files_meta: dict[str, dict[str, Any]] = {}
        for name, rows, cols in (
            ("theme_registry.parquet", pit_theme_rows, _THEME_COLS),
            ("theme_criteria_revisions.parquet", crit_rows, _CRITERIA_COLS),
            ("theme_evidence_registry.parquet", ev_rows, _EVIDENCE_COLS),
            ("theme_membership_revisions.parquet", mem_rows, _MEMBER_COLS),
        ):
            fp = sdir / name
            self._write_parquet(fp, rows, cols)
            files_meta[name] = {
                "rows": len(rows),
                "bytes": fp.stat().st_size,
                "sha256": _file_sha256(fp),
            }

        manifest = {
            "schema_version": "l3_theme_snapshot_v1",
            "snapshot_id": snapshot_id,
            "as_of": as_of_ts.isoformat(),
            "prev_snapshot_id": prev_snapshot_id,
            "exported_at": pd.Timestamp.now(tz=TAIPEI_TZ).isoformat(),
            "files": files_meta,
        }
        (sdir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return manifest

    @staticmethod
    def validate_snapshot(snapshot_dir: Path) -> dict[str, Any]:
        sdir = Path(snapshot_dir)
        mpath = sdir / "manifest.json"
        if not mpath.exists():
            raise ThemeDatabaseError(f"Missing manifest.json in {sdir}")
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        as_of_ts = _to_taipei_ts(manifest["as_of"], field_name="as_of")
        if as_of_ts is None:
            raise ThemeDatabaseError("Invalid snapshot as_of")
        as_of_ns = _utc_ns(as_of_ts)

        for fname, fmeta in manifest["files"].items():
            fp = sdir / fname
            if not fp.exists():
                raise ThemeDatabaseError(f"Missing snapshot file: {fname}")
            actual_sha = _file_sha256(fp)
            if actual_sha != fmeta["sha256"]:
                raise ThemeDatabaseError(
                    f"SHA-256 mismatch for {fname}: {actual_sha} != {fmeta['sha256']}"
                )
            df = pd.read_parquet(fp)
            if len(df) != int(fmeta["rows"]):
                raise ThemeDatabaseError(f"Row count mismatch for {fname}")

        themes = pd.read_parquet(sdir / "theme_registry.parquet")
        crit = pd.read_parquet(sdir / "theme_criteria_revisions.parquet")
        ev = pd.read_parquet(sdir / "theme_evidence_registry.parquet")
        mem = pd.read_parquet(sdir / "theme_membership_revisions.parquet")
        ev_ids = set(ev["evidence_id"].astype(str)) if not ev.empty else set()
        t_created: dict[str, date] = {}
        for r in themes.itertuples(index=False):
            cts = _to_taipei_ts(r.theme_created_at, field_name="theme_created_at")
            if cts is None or _utc_ns(cts) > as_of_ns:
                raise ThemeDatabaseError(f"Snapshot leaks post-as_of theme: {r.theme_id}")
            t_created[r.theme_id] = cts.date()
        for r in crit.itertuples(index=False):
            if r.theme_id not in t_created:
                raise ThemeDatabaseError(f"Orphan theme_id in criteria snapshot: {r.theme_id}")
            c_ts = _to_taipei_ts(r.available_at, field_name="available_at")
            if c_ts is None or _utc_ns(c_ts) > as_of_ns:
                raise ThemeDatabaseError(
                    f"Snapshot leaks post-as_of or unknown criteria row: {r.theme_id}"
                )
        has_ev_avail = "available_at" in ev.columns
        for r in ev.itertuples(index=False):
            cap_ts = _to_taipei_ts(r.captured_at, field_name="captured_at")
            if cap_ts is None or _utc_ns(cap_ts) > as_of_ns:
                raise ThemeDatabaseError(
                    f"Snapshot leaks post-as_of evidence captured_at: {r.evidence_id}"
                )
            pub_ts = _to_taipei_ts(r.published_at, field_name="published_at")
            if pub_ts is not None and _utc_ns(pub_ts) > as_of_ns:
                raise ThemeDatabaseError(
                    f"Snapshot leaks post-as_of evidence published_at: {r.evidence_id}"
                )
            if has_ev_avail:
                av_ts = _to_taipei_ts(r.available_at, field_name="available_at")
                if av_ts is None or _utc_ns(av_ts) > as_of_ns:
                    raise ThemeDatabaseError(
                        f"Snapshot leaks post-as_of or unknown evidence available_at: "
                        f"{r.evidence_id}"
                    )
        for r in mem.itertuples(index=False):
            if r.theme_id not in t_created:
                raise ThemeDatabaseError(f"Orphan theme_id in snapshot: {r.theme_id}")
            if _to_date(r.effective_from, field_name="effective_from") < t_created[r.theme_id]:
                raise ThemeDatabaseError(f"Backfilled membership before created_at: {r.theme_id}")
            r_ts = _to_taipei_ts(r.available_at, field_name="available_at")
            if r_ts is None or _utc_ns(r_ts) > as_of_ns:
                raise ThemeDatabaseError("Snapshot leaks post-as_of or unknown available_at row")
            for eid in json.loads(r.evidence_ids_json):
                if eid not in ev_ids:
                    raise ThemeDatabaseError(f"Orphan evidence_id in snapshot: {eid}")

        return {
            "valid": True,
            "snapshot_id": manifest["snapshot_id"],
            "as_of": manifest["as_of"],
            "theme_count": len(themes),
            "evidence_count": len(ev),
            "membership_revision_count": len(mem),
        }


_THEME_COLS: tuple[str, ...] = (
    "theme_id",
    "theme_code",
    "name_zh",
    "name_en",
    "status",
    "theme_created_at",
    "latest_criteria_version",
    "confidence_threshold",
    "review_frequency",
    "expiration_policy",
)

_CRITERIA_COLS: tuple[str, ...] = (
    "theme_id",
    "criteria_version",
    "effective_from",
    "available_at",
    "inclusion_criteria",
    "exclusion_criteria",
    "evidence_requirements",
    "confidence_threshold",
    "review_frequency",
    "expiration_policy",
)

_EVIDENCE_COLS: tuple[str, ...] = (
    "evidence_id",
    "evidence_type",
    "source_url",
    "published_at",
    "captured_at",
    "available_at",
    "expires_at",
    "excerpt_hash",
    "license_class",
    "is_primary_filing",
    "notes",
)

_MEMBER_COLS: tuple[str, ...] = (
    "theme_id",
    "symbol",
    "issuer_id",
    "event_type",
    "effective_from",
    "effective_to",
    "available_at",
    "announcement_at",
    "retrieved_at",
    "revision",
    "membership_role",
    "confidence",
    "verification_status",
    "source",
    "evidence_ids_json",
    "conflict_flag",
    "criteria_version",
    "notes",
)


def bootstrap_initial_theme_db(
    db_dir: Path = DEFAULT_DB_DIR,
    export_registry_csv: Path = EXP_DIR / "theme_registry.csv",
) -> dict[str, Any]:
    """Initialize empty-membership prospective L3 DB with the 9 themes & initial snapshot."""
    # Start fresh idempotently for the prototype bootstrap directory
    for p in (
        db_dir / "theme_registry.parquet",
        db_dir / "theme_criteria_revisions.parquet",
        db_dir / "theme_evidence_registry.parquet",
        db_dir / "theme_membership_revisions.parquet",
    ):
        if p.exists():
            p.unlink()

    db = ProspectiveThemeDatabase(db_dir=db_dir)
    init_ts = datetime(2026, 12, 28, 16, 0, 0, tzinfo=TAIPEI_TZ)
    for spec in INITIAL_9_THEMES:
        db.register_theme(created_at=init_ts, **spec)

    # Export theme_registry.csv joined with v1 criteria
    reg_df = pd.DataFrame(db._themes).merge(
        pd.DataFrame(db._criteria)[
            [
                "theme_id",
                "criteria_version",
                "inclusion_criteria",
                "exclusion_criteria",
                "evidence_requirements",
            ]
        ],
        on="theme_id",
        how="left",
    )
    export_registry_csv.parent.mkdir(parents=True, exist_ok=True)
    reg_df.to_csv(export_registry_csv, index=False, encoding="utf-8")

    # Export initial immutable empty-membership snapshot (recreate if schema updated)
    import shutil

    snap_dir = db_dir / "snapshots" / "SNAP_INIT_V1"
    if snap_dir.exists():
        shutil.rmtree(snap_dir)
    db.export_snapshot("SNAP_INIT_V1", snap_dir, init_ts + timedelta(seconds=1))
    val = ProspectiveThemeDatabase.validate_snapshot(snap_dir)
    return {
        "db_dir": str(db_dir),
        "registry_csv": str(export_registry_csv),
        "snapshot_validation": val,
    }


def main() -> None:
    print(json.dumps(bootstrap_initial_theme_db(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
