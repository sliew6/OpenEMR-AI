from __future__ import annotations

import base64
import html
import io
import re
from typing import Any, Awaitable, Callable

from pypdf import PdfReader

from rag_store import ChunkRecord, make_content_hash

OPTIONAL_RAG_RESOURCES: tuple[tuple[str, str], ...] = (
    ("allergies", "AllergyIntolerance"),
    ("encounters", "Encounter"),
    ("diagnostic_reports", "DiagnosticReport"),
    ("documents", "DocumentReference"),
    ("procedures", "Procedure"),
)


# --- Shared FHIR Resource Formatting Helpers ---

def extract_patient_name(patient: dict[str, Any]) -> str:
    names = patient.get("name") or []
    if isinstance(names, list) and names:
        primary = names[0]
        if primary.get("text"):
            return str(primary["text"])
        given = " ".join(primary.get("given") or [])
        family = primary.get("family") or ""
        full = f"{given} {family}".strip()
        if full:
            return full
    return f"Patient {patient.get('id', 'Unknown')}"


def extract_patient_mrn(patient: dict[str, Any]) -> str | None:
    for ident in patient.get("identifier") or []:
        if not isinstance(ident, dict):
            continue
        val = ident.get("value")
        if val:
            return str(val)
    return None


def format_patient_card(patient: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": patient.get("id", ""),
        "name": extract_patient_name(patient),
        "gender": patient.get("gender") or "unknown",
        "birthDate": patient.get("birthDate") or "unknown",
        "mrn": extract_patient_mrn(patient),
    }


def extract_code_display(code_obj: dict[str, Any] | None) -> str:
    if not isinstance(code_obj, dict):
        return "Unknown"
    if code_obj.get("text"):
        return str(code_obj["text"])
    codings = code_obj.get("coding") or []
    if isinstance(codings, list) and codings:
        first = codings[0] or {}
        return str(first.get("display") or first.get("code") or "Unknown")
    return "Unknown"


def extract_status_code(status_obj: Any) -> str:
    if isinstance(status_obj, str):
        return status_obj
    if isinstance(status_obj, dict):
        return extract_code_display(status_obj)
    return ""


def extract_resource_date(res: dict[str, Any]) -> str:
    for key in ("effectiveDateTime", "authoredOn", "onsetDateTime", "recordedDate", "date", "issued"):
        val = res.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    period = res.get("period") or res.get("performedPeriod")
    if isinstance(period, dict) and period.get("start"):
        return str(period["start"])
    if isinstance(res.get("performedDateTime"), str):
        return res["performedDateTime"]
    return ""


def format_fhir_entry_line(res: dict[str, Any]) -> str:
    rtype = res.get("resourceType", "Resource")
    code_obj = res.get("code") or res.get("medicationCodeableConcept") or res.get("type")
    if rtype == "Encounter" and not code_obj:
        types = res.get("type") or []
        code_obj = types[0] if isinstance(types, list) and types else res.get("class")
    code_text = extract_code_display(code_obj) if isinstance(code_obj, dict) else "Unknown"

    details: list[str] = []
    if "valueQuantity" in res and isinstance(res["valueQuantity"], dict):
        vq = res["valueQuantity"]
        unit = vq.get("unit", "")
        details.append(f"value={vq.get('value')} {unit}".strip())
    elif "valueString" in res:
        details.append(f"value={res['valueString']}")
    elif "valueCodeableConcept" in res:
        details.append(f"value={extract_code_display(res['valueCodeableConcept'])}")

    if rtype == "Condition":
        c_status = extract_status_code(res.get("clinicalStatus"))
        if c_status:
            details.append(f"status={c_status}")
    elif rtype == "Observation":
        interps = res.get("interpretation") or []
        if isinstance(interps, list) and interps:
            details.append(f"interp={extract_code_display(interps[0])}")
    elif rtype == "MedicationRequest":
        m_status = extract_status_code(res.get("status"))
        if m_status:
            details.append(f"status={m_status}")
        dosages = res.get("dosageInstruction") or []
        if isinstance(dosages, list) and dosages and isinstance(dosages[0], dict):
            dosage_text = dosages[0].get("text")
            if dosage_text:
                details.append(f"sig={dosage_text}")
    elif rtype == "AllergyIntolerance":
        a_status = extract_status_code(res.get("clinicalStatus"))
        if a_status:
            details.append(f"status={a_status}")
        if res.get("criticality"):
            details.append(f"criticality={res['criticality']}")
    elif rtype == "Encounter":
        e_status = extract_status_code(res.get("status"))
        if e_status:
            details.append(f"status={e_status}")

    r_date = extract_resource_date(res)
    if r_date:
        details.append(f"date={r_date}")

    suffix = f" ({'; '.join(details)})" if details else ""
    return f"- [{rtype}] {code_text}{suffix}"


def summarize_fhir_data(data: dict[str, Any]) -> str:
    lines: list[str] = []
    patient = data.get("patient", {})
    if isinstance(patient, dict) and patient.get("resourceType") == "Patient":
        card = format_patient_card(patient)
        mrn_part = f", MRN={card['mrn']}" if card["mrn"] else ""
        lines.append(
            f"Patient: {card['name']} (id={card['id']}{mrn_part}, gender={card['gender']}, birthDate={card['birthDate']})"
        )

    for key in ("allergies", "conditions", "observations", "medications"):
        bundle = data.get(key, {})
        entries = bundle.get("entry", []) if isinstance(bundle, dict) else []
        for item in entries:
            res = item.get("resource", {})
            if isinstance(res, dict):
                lines.append(format_fhir_entry_line(res))

    return "\n".join(lines) if lines else "No clinical records found for this patient."


def count_bundle_resources(data: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for key in ("conditions", "observations", "medications", "allergies", "encounters", "diagnostic_reports", "documents", "procedures"):
        bundle = data.get(key, {})
        entries = bundle.get("entry", []) if isinstance(bundle, dict) else []
        if key in ("conditions", "observations", "medications") or entries:
            counts[key] = len(entries)
    return counts


# --- Paginated FHIR Fetch & Binary Attachment Decoding ---

def scope_allows_resource(scopes_str: str, resource_type: str) -> bool:
    tokens = set(scopes_str.split())
    return (
        f"user/{resource_type}.read" in tokens
        or f"user/{resource_type}.*" in tokens
        or "user/*.*" in tokens
        or "system/*.*" in tokens
    )


async def fetch_paginated_bundle(
    initial_url: str,
    fhir_get: Callable[[str], Awaitable[tuple[int, dict[str, Any]]]],
    max_pages: int = 10,
) -> tuple[int, dict[str, Any]]:
    next_url: str | None = initial_url
    all_entries: list[dict[str, Any]] = []
    first_status = 200
    visited: set[str] = set()

    for page_idx in range(max_pages):
        if not next_url or next_url in visited:
            break
        visited.add(next_url)
        status, bundle = await fhir_get(next_url)
        if page_idx == 0:
            first_status = status
        if status != 200 or not isinstance(bundle, dict):
            break

        entries = bundle.get("entry") or []
        if isinstance(entries, list):
            all_entries.extend(entries)

        next_url = None
        for link in bundle.get("link") or []:
            if isinstance(link, dict) and link.get("relation") == "next" and link.get("url"):
                next_url = str(link["url"])
                break

    return first_status, {"resourceType": "Bundle", "entry": all_entries}


def extract_attachment_text(raw_bytes: bytes, content_type: str) -> str:
    ctype = (content_type or "").lower()
    if "pdf" in ctype or raw_bytes.startswith(b"%PDF"):
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(p.strip() for p in pages if p.strip()).strip()
        except Exception:
            return ""
    if "html" in ctype:
        decoded = raw_bytes.decode("utf-8", errors="replace")
        stripped = re.sub(r"<[^>]+>", " ", decoded)
        return re.sub(r"\s+", " ", html.unescape(stripped)).strip()
    if ctype.startswith("text/") or "xml" in ctype or "json" in ctype or not ctype:
        return raw_bytes.decode("utf-8", errors="replace").strip()
    return ""


async def fetch_attachment_texts(
    bundle: dict[str, Any],
    fhir_base: str,
    fhir_get: Callable[[str], Awaitable[tuple[int, dict[str, Any]]]],
    allow_binary_fetch: bool,
) -> dict[str, str]:
    """Extract inline or Binary-linked attachment text for DocumentReference & DiagnosticReport."""
    extracted: dict[str, str] = {}

    for key in ("documents", "diagnostic_reports"):
        entries = (bundle.get(key) or {}).get("entry") or []
        for item in entries:
            res = item.get("resource") or {}
            rtype = res.get("resourceType", "")
            rid = str(res.get("id") or "")
            if not rid:
                continue

            attachments: list[dict[str, Any]] = []
            if rtype == "DocumentReference":
                for content in res.get("content") or []:
                    att = (content or {}).get("attachment")
                    if isinstance(att, dict):
                        attachments.append(att)
            elif rtype == "DiagnosticReport":
                for att in res.get("presentedForm") or []:
                    if isinstance(att, dict):
                        attachments.append(att)

            texts: list[str] = []
            for att in attachments:
                ctype = str(att.get("contentType") or "")
                if att.get("data"):
                    try:
                        raw = base64.b64decode(att["data"], validate=False)
                        text = extract_attachment_text(raw, ctype)
                        if text:
                            texts.append(text)
                    except Exception:
                        pass
                elif att.get("url") and allow_binary_fetch:
                    att_url = str(att["url"])
                    if att_url.startswith("Binary/"):
                        att_url = f"{fhir_base}/{att_url}"
                    if att_url.startswith(fhir_base):
                        status, bin_res = await fhir_get(att_url)
                        if status == 200 and isinstance(bin_res, dict) and bin_res.get("data"):
                            try:
                                raw = base64.b64decode(bin_res["data"], validate=False)
                                text = extract_attachment_text(raw, str(bin_res.get("contentType") or ctype))
                                if text:
                                    texts.append(text)
                            except Exception:
                                pass

            if texts:
                extracted[f"{rtype}:{rid}"] = "\n\n".join(texts)

    return extracted


async def fetch_full_patient_bundle(
    patient_id: str,
    fhir_base: str,
    active_scopes: str,
    fhir_get: Callable[[str], Awaitable[tuple[int, dict[str, Any]]]],
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    """Fetch core + optional FHIR resources (paginated) for RAG indexing."""
    warnings: list[str] = []
    bundle: dict[str, Any] = {}

    pt_status, pt_res = await fhir_get(f"{fhir_base}/Patient/{patient_id}")
    bundle["patient"] = pt_res if pt_status == 200 else {}

    core_queries = {
        "conditions": f"{fhir_base}/Condition?patient={patient_id}&_count=100",
        "observations": f"{fhir_base}/Observation?patient={patient_id}&_count=100",
        "medications": f"{fhir_base}/MedicationRequest?patient={patient_id}&_count=100",
    }
    for key, url in core_queries.items():
        status, res_bundle = await fetch_paginated_bundle(url, fhir_get)
        bundle[key] = res_bundle if status == 200 else {"resourceType": "Bundle", "entry": []}
        if status != 200:
            warnings.append(f"Core FHIR query '{key}' returned HTTP {status}.")

    for key, rtype in OPTIONAL_RAG_RESOURCES:
        if not scope_allows_resource(active_scopes, rtype):
            bundle[key] = {"resourceType": "Bundle", "entry": []}
            warnings.append(f"Optional scope 'user/{rtype}.read' not enabled in OPENEMR_SCOPES.")
            continue
        status, res_bundle = await fetch_paginated_bundle(f"{fhir_base}/{rtype}?patient={patient_id}&_count=100", fhir_get)
        if status == 200:
            bundle[key] = res_bundle
        else:
            bundle[key] = {"resourceType": "Bundle", "entry": []}
            warnings.append(f"Optional FHIR query '{rtype}' returned HTTP {status}.")

    allow_binary = scope_allows_resource(active_scopes, "Binary")
    attachments = await fetch_attachment_texts(bundle, fhir_base, fhir_get, allow_binary_fetch=allow_binary)
    return bundle, warnings, attachments


# --- Active Snapshot & Resource-Aware Chunker ---

def build_active_snapshot(bundle: dict[str, Any]) -> str:
    """Build a compact fixed chart header (~300-600 tokens) for active clinical context."""
    lines: list[str] = []
    patient = bundle.get("patient", {})
    if isinstance(patient, dict) and patient.get("resourceType") == "Patient":
        card = format_patient_card(patient)
        mrn_part = f", MRN={card['mrn']}" if card["mrn"] else ""
        lines.append(
            f"Patient: {card['name']} (id={card['id']}{mrn_part}, gender={card['gender']}, birthDate={card['birthDate']})"
        )

    def _collect_lines(key: str, limit: int) -> list[str]:
        entries = (bundle.get(key) or {}).get("entry") or []
        resources = [item.get("resource", {}) for item in entries if isinstance(item, dict)]
        resources.sort(key=extract_resource_date, reverse=True)
        return [format_fhir_entry_line(r) for r in resources[:limit] if isinstance(r, dict)]

    allergy_lines = _collect_lines("allergies", 10)
    if allergy_lines:
        lines.append("Allergies:")
        lines.extend(allergy_lines)

    cond_lines = _collect_lines("conditions", 15)
    if cond_lines:
        lines.append("Conditions (recent/active):")
        lines.extend(cond_lines)

    med_lines = _collect_lines("medications", 15)
    if med_lines:
        lines.append("Medications (recent/active):")
        lines.extend(med_lines)

    obs_lines = _collect_lines("observations", 10)
    if obs_lines:
        lines.append("Latest Observations/Vitals:")
        lines.extend(obs_lines)

    return "\n".join(lines) if lines else "No clinical records found for this patient."


def chunk_text(text: str, max_chars: int = 1200, overlap: int = 180) -> list[str]:
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    total = len(cleaned)
    while start < total:
        end = min(start + max_chars, total)
        if end < total:
            # Prefer splitting on newline or sentence boundary
            split_at = max(
                cleaned.rfind("\n", start + max_chars // 2, end),
                cleaned.rfind(". ", start + max_chars // 2, end),
            )
            if split_at > start:
                end = split_at + 1
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return chunks


def _batch_structured_chunks(
    resources: list[dict[str, Any]],
    resource_type: str,
    batch_size: int = 8,
) -> list[ChunkRecord]:
    if not resources:
        return []
    sorted_res = sorted(resources, key=extract_resource_date, reverse=True)
    records: list[ChunkRecord] = []
    for batch_idx in range(0, len(sorted_res), batch_size):
        batch = sorted_res[batch_idx : batch_idx + batch_size]
        lines = [format_fhir_entry_line(r) for r in batch]
        dates = [extract_resource_date(r) for r in batch if extract_resource_date(r)]
        date_range = dates[0] if dates else "undated"
        first_id = str(batch[0].get("id") or f"batch-{batch_idx}")
        title = f"{resource_type} records ({date_range})"
        body = "\n".join(lines)
        records.append(
            ChunkRecord(
                chunk_id=f"{resource_type}:batch:{batch_idx}:{first_id}",
                resource_type=resource_type,
                resource_id=first_id,
                effective_date=date_range,
                title=title,
                text=body,
                content_hash=make_content_hash(title, body),
            )
        )
    return records


def build_patient_chunks(
    bundle: dict[str, Any],
    attachments: dict[str, str] | None = None,
) -> list[ChunkRecord]:
    """Convert normalized FHIR resources and extracted notes/PDFs into ChunkRecords."""
    attachments = attachments or {}
    records: list[ChunkRecord] = []

    for key, rtype in (
        ("conditions", "Condition"),
        ("medications", "MedicationRequest"),
        ("observations", "Observation"),
        ("allergies", "AllergyIntolerance"),
        ("procedures", "Procedure"),
    ):
        entries = (bundle.get(key) or {}).get("entry") or []
        resources = [item["resource"] for item in entries if isinstance(item, dict) and isinstance(item.get("resource"), dict)]
        records.extend(_batch_structured_chunks(resources, rtype, batch_size=8))

    # Encounters: include reasonCode / type / participant / period
    enc_entries = (bundle.get("encounters") or {}).get("entry") or []
    for idx, item in enumerate(enc_entries):
        res = (item or {}).get("resource") or {}
        if not isinstance(res, dict):
            continue
        rid = str(res.get("id") or f"enc-{idx}")
        r_date = extract_resource_date(res)
        reasons = [extract_code_display(rc) for rc in (res.get("reasonCode") or []) if isinstance(rc, dict)]
        reason_str = f"; reasons: {', '.join(reasons)}" if reasons else ""
        text = f"{format_fhir_entry_line(res)}{reason_str}"
        title = f"Encounter ({r_date or 'undated'})"
        records.append(
            ChunkRecord(
                chunk_id=f"Encounter:{rid}:0",
                resource_type="Encounter",
                resource_id=rid,
                effective_date=r_date,
                title=title,
                text=text,
                content_hash=make_content_hash(title, text),
            )
        )

    # DiagnosticReports & DocumentReferences (narrative + extracted attachment text)
    for key, rtype in (("diagnostic_reports", "DiagnosticReport"), ("documents", "DocumentReference")):
        entries = (bundle.get(key) or {}).get("entry") or []
        for idx, item in enumerate(entries):
            res = (item or {}).get("resource") or {}
            if not isinstance(res, dict):
                continue
            rid = str(res.get("id") or f"{rtype.lower()}-{idx}")
            r_date = extract_resource_date(res)
            label = extract_code_display(res.get("code") or res.get("type"))
            desc = str(res.get("description") or "").strip()
            conclusion = str(res.get("conclusion") or "").strip()
            att_text = attachments.get(f"{rtype}:{rid}", "")

            parts = [p for p in (f"[{rtype}] {label}" + (f" ({r_date})" if r_date else ""), desc, conclusion, att_text) if p]
            combined = "\n\n".join(parts)
            for part_idx, chunk in enumerate(chunk_text(combined)):
                title = f"{rtype}: {label}" + (f" ({r_date})" if r_date else "")
                records.append(
                    ChunkRecord(
                        chunk_id=f"{rtype}:{rid}:{part_idx}",
                        resource_type=rtype,
                        resource_id=rid,
                        effective_date=r_date,
                        title=title,
                        text=chunk,
                        content_hash=make_content_hash(title, chunk),
                    )
                )

    return records
