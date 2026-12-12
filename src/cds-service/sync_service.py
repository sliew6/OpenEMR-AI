"""FHIR → index sync with per-(patient, access class) locks and stale-while-revalidate
(SRS-MVP-DAT-006, OPS-003)."""
from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import datetime, timezone
from typing import Any

import rag_store
from config import Settings
from fhir_ingest import (
    build_active_snapshot,
    build_patient_chunks,
    count_bundle_resources,
    fetch_full_patient_bundle,
    filter_entered_in_error,
    format_patient_card,
)
from openemr import OpenEMRClient, UpstreamError
from pipeline import build_structured, compute_findings


class PatientNotFound(Exception):
    pass


def age_seconds(last_synced_at: str | None, now: datetime | None = None) -> float | None:
    if not last_synced_at:
        return None
    now = now or datetime.now(timezone.utc)
    return (now - datetime.fromisoformat(last_synced_at)).total_seconds()


def index_state(status: dict[str, Any], s: Settings) -> str:
    """'missing' | 'hard_stale' | 'stale' | 'fresh'"""
    if not status["indexed"]:
        return "missing"
    age = age_seconds(status["last_synced_at"])
    if age is None or age > s.rag_hard_stale_seconds:
        return "hard_stale"
    return "stale" if age > s.rag_stale_seconds else "fresh"


class SyncService:
    def __init__(self, settings: Settings, client: OpenEMRClient) -> None:
        self.s, self.client = settings, client
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_started: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()

    def lock_for(self, patient_id: str, access_class: str) -> asyncio.Lock:
        return self._locks.setdefault(f"{patient_id}.{access_class}", asyncio.Lock())

    async def fetch_context(self, session: Any, patient_id: str) -> dict[str, Any]:
        """Fetch + normalise a patient's chart with the user's delegated token."""
        async with self.client.http_factory(30.0) as http:
            bundle, warnings, attachments = await fetch_full_patient_bundle(
                patient_id=patient_id, fhir_base=self.s.fhir_base, active_scopes=self.s.openemr_scopes,
                fhir_get=self.client.getter_for(session, http), max_pages=self.s.fhir_max_pages,
                max_bytes=self.s.max_attachment_bytes, max_pdf_pages=self.s.max_pdf_pages,
                parse_timeout=self.s.attachment_parse_timeout_sec,
                raw_get=self.client.raw_getter_for(session, http, self.s.max_attachment_bytes))
        if not getattr(self.s, "show_optional_scope_warnings", True):
            # Operator choice (SHOW_OPTIONAL_SCOPE_WARNINGS=false): hide only "optional scope not enabled" notes.
            # Truncation, query-error and attachment warnings are always kept.
            warnings = [w for w in warnings if not w.startswith("Optional scope '")]
        pt_status = bundle.pop("_patient_status", 200)
        patient_res = bundle.get("patient", {})
        if pt_status != 200:
            if pt_status == 404:
                raise PatientNotFound(patient_id)
            raise UpstreamError(pt_status)
        if not isinstance(patient_res, dict) or patient_res.get("resourceType") != "Patient":
            raise PatientNotFound(patient_id)
        bundle, _removed = filter_entered_in_error(bundle)
        snapshot = build_active_snapshot(bundle)
        return {
            "bundle": bundle, "warnings": warnings, "attachments": attachments, "snapshot": snapshot,
            "snapshot_hash": hashlib.sha256(snapshot.encode()).hexdigest()[:16],
            "patient": format_patient_card(patient_res), "counts": count_bundle_resources(bundle),
            "no_records": snapshot.endswith("No clinical records found for this patient."),
        }

    async def sync(self, session: Any, patient_id: str, access_class: str) -> dict[str, Any]:
        async with self.lock_for(patient_id, access_class):
            self._last_started[f"{patient_id}.{access_class}"] = time.monotonic()
            ctx = await self.fetch_context(session, patient_id)
            bundle = ctx["bundle"]
            meta = rag_store.IndexMeta(
                snapshot=ctx["snapshot"], snapshot_hash=ctx["snapshot_hash"], counts=ctx["counts"],
                patient=ctx["patient"], warnings=ctx["warnings"], findings=compute_findings(bundle),
                structured=build_structured(bundle))
            chunks = build_patient_chunks(bundle, attachments=ctx["attachments"])
            stats = await asyncio.to_thread(rag_store.sync_patient_chunks, patient_id, chunks, meta, access_class)
        return {"patient": ctx["patient"], "counts": ctx["counts"], "snapshot": ctx["snapshot"],
                "sync": stats, "warnings": ctx["warnings"]}

    def start_background_resync(self, session: Any, patient_id: str, access_class: str) -> bool:
        """At most one background re-sync per RAG_SYNC_MIN_INTERVAL_SECONDS (SRS-MVP-DAT-006 c)."""
        key = f"{patient_id}.{access_class}"
        last = self._last_started.get(key)
        if self.lock_for(patient_id, access_class).locked():
            return False
        if last is not None and time.monotonic() - last < self.s.rag_sync_min_interval_seconds:
            return False
        self._last_started[key] = time.monotonic()

        async def _run() -> None:
            try:
                await self.sync(session, patient_id, access_class)
            except Exception:
                pass  # stale data stays labelled stale; the next request retries after the interval

        task = asyncio.ensure_future(_run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True
