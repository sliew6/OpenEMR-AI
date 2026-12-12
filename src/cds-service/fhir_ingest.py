"""FHIR fetch, filtering, snapshot and chunk building (SRS-MVP-DAT-001..005, SEC-010/011)."""
from __future__ import annotations

import asyncio
import base64
import json
import html
import io
import re
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx
from pypdf import PdfReader

from rag_store import ChunkRecord, make_content_hash

FhirGet = Callable[[str], Awaitable[tuple[int, dict[str, Any]]]]

OPTIONAL_RAG_RESOURCES: tuple[tuple[str, str], ...] = (
    ("allergies", "AllergyIntolerance"),
    ("encounters", "Encounter"),
    ("diagnostic_reports", "DiagnosticReport"),
    ("documents", "DocumentReference"),
    ("procedures", "Procedure"),
)

BUNDLE_KEYS = ("conditions", "observations", "medications", "allergies", "encounters",
               "diagnostic_reports", "documents", "procedures")


def fhir_url(base: str, resource: str, **params: Any) -> str:
    """Build a FHIR URL with query parameters encoded by httpx (SRS-MVP-SEC-010)."""
    return str(httpx.URL(f"{base}/{resource}", params={k: v for k, v in params.items() if v is not None}))


# --- Shared FHIR Resource Formatting Helpers ---

def extract_patient_name(patient: dict[str, Any]) -> str:
    names = patient.get("name") or []
    if isinstance(names, list) and names:
        primary = names[0]
        if primary.get("text"):
            return str(primary["text"])
        full = f"{' '.join(primary.get('given') or [])} {primary.get('family') or ''}".strip()
        if full:
            return full
    return f"Patient {patient.get('id', 'Unknown')}"


def extract_patient_mrn(patient: dict[str, Any]) -> str | None:
    for ident in patient.get("identifier") or []:
        if isinstance(ident, dict) and ident.get("value"):
            return str(ident["value"])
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
        for coding in status_obj.get("coding") or []:
            if isinstance(coding, dict) and coding.get("code"):
                return str(coding["code"])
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


def is_entered_in_error(res: dict[str, Any]) -> bool:
    """SRS-MVP-DAT-004: status, clinicalStatus or verificationStatus == entered-in-error."""
    for key in ("status", "clinicalStatus", "verificationStatus"):
        val = res.get(key)
        if val is None:
            continue
        if isinstance(val, str):
            if val.lower() == "entered-in-error":
                return True
        elif isinstance(val, dict):
            for coding in val.get("coding") or []:
                if isinstance(coding, dict) and str(coding.get("code", "")).lower() == "entered-in-error":
                    return True
            if str(val.get("text", "")).lower() == "entered-in-error":
                return True
    return False


def filter_entered_in_error(bundle: dict[str, Any]) -> tuple[dict[str, Any], int]:
    removed = 0
    out = dict(bundle)
    for key in BUNDLE_KEYS:
        b = bundle.get(key)
        if not isinstance(b, dict):
            continue
        kept = []
        for item in b.get("entry") or []:
            res = (item or {}).get("resource") or {}
            if isinstance(res, dict) and is_entered_in_error(res):
                removed += 1
                continue
            kept.append(item)
        out[key] = {**b, "entry": kept}
    return out, removed


def format_reference_range(res: dict[str, Any]) -> str:
    ranges = res.get("referenceRange") or []
    if isinstance(ranges, list) and ranges and isinstance(ranges[0], dict):
        low = (ranges[0].get("low") or {}).get("value")
        high = (ranges[0].get("high") or {}).get("value")
        if low is not None or high is not None:
            return f"{'' if low is None else low}-{'' if high is None else high}"
    return ""


def format_fhir_entry_line(res: dict[str, Any]) -> str:
    rtype = res.get("resourceType", "Resource")
    code_obj = res.get("code") or res.get("medicationCodeableConcept") or res.get("type")
    if rtype == "Encounter" and not code_obj:
        types = res.get("type") or []
        code_obj = types[0] if isinstance(types, list) and types else res.get("class")
    code_text = extract_code_display(code_obj) if isinstance(code_obj, dict) else "Unknown"

    details: list[str] = []
    if isinstance(res.get("valueQuantity"), dict):
        vq = res["valueQuantity"]
        details.append(f"value={vq.get('value')} {vq.get('unit') or vq.get('code') or ''}".strip())
    elif "valueString" in res:
        details.append(f"value={res['valueString']}")
    elif "valueCodeableConcept" in res:
        details.append(f"value={extract_code_display(res['valueCodeableConcept'])}")

    if rtype == "Condition":
        for label, key in (("status", "clinicalStatus"), ("verification", "verificationStatus")):
            v = extract_status_code(res.get(key))
            if v:
                details.append(f"{label}={v}")
    elif rtype == "Observation":
        interps = res.get("interpretation") or []
        if isinstance(interps, list) and interps:
            first = interps[0]
            codes = [c.get("code") for c in (first.get("coding") or []) if isinstance(c, dict) and c.get("code")]
            details.append(f"interp={codes[0] if codes else extract_code_display(first)}")
        rr = format_reference_range(res)
        if rr:
            details.append(f"range={rr}")
        if res.get("status"):
            details.append(f"status={res['status']}")
    elif rtype == "MedicationRequest":
        m_status = extract_status_code(res.get("status"))
        if m_status:
            details.append(f"status={m_status}")
        dosages = res.get("dosageInstruction") or []
        if isinstance(dosages, list) and dosages and isinstance(dosages[0], dict) and dosages[0].get("text"):
            details.append(f"sig={dosages[0]['text']}")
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


def _patient_line(patient: dict[str, Any]) -> str:
    card = format_patient_card(patient)
    mrn_part = f", MRN={card['mrn']}" if card["mrn"] else ""
    return f"Patient: {card['name']} (id={card['id']}{mrn_part}, gender={card['gender']}, birthDate={card['birthDate']})"


def count_bundle_resources(data: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for key in BUNDLE_KEYS:
        bundle = data.get(key, {})
        entries = bundle.get("entry", []) if isinstance(bundle, dict) else []
        if key in ("conditions", "observations", "medications") or entries:
            counts[key] = len(entries)
    return counts


# --- Paginated FHIR Fetch & Binary Attachment Decoding ---

def scope_allows_resource(scopes_str: str, resource_type: str) -> bool:
    tokens = set(scopes_str.split())
    return f"user/{resource_type}.read" in tokens or f"user/{resource_type}.*" in tokens


async def fetch_paginated_bundle(
    initial_url: str, fhir_get: FhirGet, max_pages: int = 10
) -> tuple[int, dict[str, Any], bool]:
    """Returns (first_status, merged_bundle, truncated). `truncated` is True if more pages remained."""
    next_url: str | None = initial_url
    entries_all: list[dict[str, Any]] = []
    first_status = 200
    visited: set[str] = set()
    truncated = False

    for page_idx in range(max_pages):
        if not next_url or next_url in visited:
            next_url = None
            break
        visited.add(next_url)
        status, bundle = await fhir_get(next_url)
        if page_idx == 0:
            first_status = status
        if status != 200 or not isinstance(bundle, dict):
            if page_idx > 0:
                truncated = True  # a later page failed: data is incomplete
            next_url = None
            break
        entries = bundle.get("entry") or []
        if isinstance(entries, list):
            entries_all.extend(entries)
        next_url = None
        for link in bundle.get("link") or []:
            if isinstance(link, dict) and link.get("relation") == "next" and link.get("url"):
                next_url = str(link["url"])
                break
    if next_url and next_url not in visited:
        truncated = True
    return first_status, {"resourceType": "Bundle", "entry": entries_all}, truncated


def extract_attachment_text(raw_bytes: bytes, content_type: str, max_pdf_pages: int = 50) -> str:
    ctype = (content_type or "").lower()
    if "pdf" in ctype or raw_bytes.startswith(b"%PDF"):
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [p.extract_text() or "" for p in reader.pages[:max_pdf_pages]]
        return "\n".join(p.strip() for p in pages if p.strip()).strip()
    if "html" in ctype:
        decoded = raw_bytes.decode("utf-8", errors="replace")
        stripped = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", decoded, flags=re.S | re.I)
        stripped = re.sub(r"<[^>]+>", " ", stripped)
        return re.sub(r"\s+", " ", html.unescape(stripped)).strip()
    if ctype.startswith("text/") or "xml" in ctype or "json" in ctype or not ctype:
        return raw_bytes.decode("utf-8", errors="replace").strip()
    return ""


def is_allowed_binary_url(url: str, fhir_base: str) -> bool:
    """SRS-MVP-SEC-011: scheme, netloc and base path must match on a segment boundary."""
    u, b = urlsplit(url), urlsplit(fhir_base)
    if (u.scheme, u.netloc) != (b.scheme, b.netloc):
        return False
    base_path = b.path.rstrip("/")
    path = u.path
    if ".." in path.split("/"):
        return False
    return path == base_path or path.startswith(base_path + "/")


class AttachmentTooLarge(Exception):
    pass


async def _parse_with_limits(raw: bytes, ctype: str, max_bytes: int, max_pages: int, timeout: float) -> str:
    if len(raw) > max_bytes:
        raise AttachmentTooLarge(f"attachment exceeds {max_bytes} bytes")
    return await asyncio.wait_for(asyncio.to_thread(extract_attachment_text, raw, ctype, max_pages), timeout)


def _unwrap_binary(body: bytes, header_ctype: str, attachment_ctype: str) -> tuple[bytes | None, str]:
    """OpenEMR may answer a Binary read with a FHIR Binary JSON (base64 `data`) or with the raw document."""
    h = (header_ctype or "").lower()
    looks_json = "json" in h or body[:1] in (b"{", b" ", b"\n")
    if looks_json:
        try:
            doc = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            doc = None
        if isinstance(doc, dict) and doc.get("resourceType") in ("Binary", None) and ("data" in doc or doc.get("resourceType") == "Binary"):
            data = doc.get("data")
            if not data:
                return None, ""
            return base64.b64decode(data, validate=False), str(doc.get("contentType") or attachment_ctype)
        if isinstance(doc, dict) and "json" in h:
            return None, ""          # some other JSON (for example an OperationOutcome)
    return body, (header_ctype.split(";")[0].strip() if header_ctype else attachment_ctype)


async def fetch_attachment_texts(
    bundle: dict[str, Any],
    fhir_base: str,
    fhir_get: FhirGet,
    allow_binary_fetch: bool,
    max_bytes: int = 5_000_000,
    max_pdf_pages: int = 50,
    parse_timeout: float = 10.0,
    raw_get: Callable[[str], Awaitable[tuple[int, bytes, str]]] | None = None,
) -> tuple[dict[str, str], list[str]]:
    extracted: dict[str, str] = {}
    warnings: list[str] = []

    for key in ("documents", "diagnostic_reports"):
        for item in (bundle.get(key) or {}).get("entry") or []:
            res = (item or {}).get("resource") or {}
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
                attachments.extend(a for a in (res.get("presentedForm") or []) if isinstance(a, dict))

            texts: list[str] = []
            for n, att in enumerate(attachments):
                label = f"{rtype}:{rid}#{n}"
                ctype = str(att.get("contentType") or "")
                try:
                    if att.get("data"):
                        if len(str(att["data"])) * 3 // 4 > max_bytes + 4:
                            raise AttachmentTooLarge(f"attachment exceeds {max_bytes} bytes")
                        raw = base64.b64decode(att["data"], validate=False)
                        text = await _parse_with_limits(raw, ctype, max_bytes, max_pdf_pages, parse_timeout)
                    elif att.get("url"):
                        if not allow_binary_fetch:
                            warnings.append(f"Attachment {label} skipped: scope 'user/Binary.read' not enabled.")
                            continue
                        att_url = str(att["url"])
                        if not urlsplit(att_url).scheme:
                            att_url = f"{fhir_base}/{att_url.lstrip('/')}"
                        if not is_allowed_binary_url(att_url, fhir_base):
                            warnings.append(f"Attachment {label} skipped: URL outside the OpenEMR FHIR base.")
                            continue
                        if raw_get is not None:
                            status, body, hdr_ctype = await raw_get(att_url)
                            if status != 200:
                                warnings.append(f"Attachment {label} could not be fetched (HTTP {status}).")
                                continue
                            if not body:
                                warnings.append(f"Attachment {label} skipped: OpenEMR returned an empty body.")
                                continue
                            raw, eff_ctype = _unwrap_binary(body, hdr_ctype, ctype)
                            if raw is None:
                                if len(body) > max_bytes:
                                    raise AttachmentTooLarge(f"attachment exceeds {max_bytes} bytes")
                                warnings.append(f"Attachment {label} skipped: Binary resource carried no data "
                                                f"(content type {hdr_ctype or 'unknown'}).")
                                continue
                            if len(raw) > max_bytes:
                                raise AttachmentTooLarge(f"attachment exceeds {max_bytes} bytes")
                        else:
                            status, bin_res = await fhir_get(att_url)
                            if status != 200 or not isinstance(bin_res, dict) or not bin_res.get("data"):
                                warnings.append(f"Attachment {label} could not be fetched (HTTP {status}).")
                                continue
                            raw = base64.b64decode(bin_res["data"], validate=False)
                            eff_ctype = str(bin_res.get("contentType") or ctype)
                        text = await _parse_with_limits(raw, eff_ctype, max_bytes, max_pdf_pages, parse_timeout)
                        if not text:
                            warnings.append(f"Attachment {label} skipped: no extractable text "
                                            f"(content type {eff_ctype or 'unknown'}; scanned images are not read).")
                    else:
                        continue
                    if text:
                        texts.append(text)
                except AttachmentTooLarge as exc:
                    warnings.append(f"Attachment {label} skipped: {exc}.")
                except asyncio.TimeoutError:
                    warnings.append(f"Attachment {label} skipped: text extraction timed out.")
                except Exception as exc:  # per-attachment failure never aborts the sync
                    warnings.append(f"Attachment {label} skipped: {type(exc).__name__}.")
            if texts:
                extracted[f"{rtype}:{rid}"] = "\n\n".join(texts)
    return extracted, warnings


async def fetch_full_patient_bundle(
    patient_id: str,
    fhir_base: str,
    active_scopes: str,
    fhir_get: FhirGet,
    max_pages: int = 10,
    max_bytes: int = 5_000_000,
    max_pdf_pages: int = 50,
    parse_timeout: float = 10.0,
    raw_get: Callable[[str], Awaitable[tuple[int, bytes, str]]] | None = None,
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    warnings: list[str] = []
    bundle: dict[str, Any] = {}

    pt_status, pt_res = await fhir_get(fhir_url(fhir_base, f"Patient/{patient_id}"))
    bundle["_patient_status"] = pt_status
    bundle["patient"] = pt_res if pt_status == 200 else {}
    if pt_status != 200:
        return bundle, warnings, {}

    core = {
        "conditions": "Condition", "observations": "Observation", "medications": "MedicationRequest",
    }
    for key, rtype in core.items():
        status, res_bundle, truncated = await fetch_paginated_bundle(
            fhir_url(fhir_base, rtype, patient=patient_id, _count=100), fhir_get, max_pages
        )
        bundle[key] = res_bundle if status == 200 else {"resourceType": "Bundle", "entry": []}
        if status != 200:
            warnings.append(f"Core FHIR query '{rtype}' returned HTTP {status}; data may be missing.")
        elif truncated:
            warnings.append(f"{rtype}: results truncated at FHIR_MAX_PAGES={max_pages}; older records may be missing.")

    for key, rtype in OPTIONAL_RAG_RESOURCES:
        if not scope_allows_resource(active_scopes, rtype):
            bundle[key] = {"resourceType": "Bundle", "entry": []}
            warnings.append(f"Optional scope 'user/{rtype}.read' not enabled; {rtype} records are not indexed.")
            continue
        status, res_bundle, truncated = await fetch_paginated_bundle(
            fhir_url(fhir_base, rtype, patient=patient_id, _count=100), fhir_get, max_pages
        )
        if status == 200:
            bundle[key] = res_bundle
            if truncated:
                warnings.append(f"{rtype}: results truncated at FHIR_MAX_PAGES={max_pages}; older records may be missing.")
        else:
            bundle[key] = {"resourceType": "Bundle", "entry": []}
            warnings.append(f"Optional FHIR query '{rtype}' returned HTTP {status}.")

    allow_binary = scope_allows_resource(active_scopes, "Binary")
    attachments, att_warnings = await fetch_attachment_texts(
        bundle, fhir_base, fhir_get, allow_binary, max_bytes, max_pdf_pages, parse_timeout, raw_get
    )
    warnings.extend(att_warnings)
    return bundle, warnings, attachments


# --- Active Snapshot & Resource-Aware Chunker ---

def build_active_snapshot(bundle: dict[str, Any]) -> str:
    lines: list[str] = []
    patient = bundle.get("patient", {})
    if isinstance(patient, dict) and patient.get("resourceType") == "Patient":
        lines.append(_patient_line(patient))

    def _collect(key: str, limit: int) -> list[str]:
        entries = (bundle.get(key) or {}).get("entry") or []
        resources = [i.get("resource", {}) for i in entries if isinstance(i, dict)]
        resources.sort(key=extract_resource_date, reverse=True)
        return [format_fhir_entry_line(r) for r in resources[:limit] if isinstance(r, dict)]

    for title, key, limit in (
        ("Allergies:", "allergies", 10),
        ("Conditions (recent/active):", "conditions", 15),
        ("Medications (recent/active):", "medications", 15),
        ("Latest Observations/Vitals:", "observations", 10),
    ):
        got = _collect(key, limit)
        if got:
            lines.append(title)
            lines.extend(got)

    clinical = len(lines) - (1 if lines and lines[0].startswith("Patient:") else 0)
    if clinical <= 0:
        lines.append("No clinical records found for this patient.")
    return "\n".join(lines)


def summarize_fhir_data(data: dict[str, Any]) -> str:
    return build_active_snapshot(data)


def chunk_text(text: str, max_chars: int = 1200, overlap: int = 180) -> list[str]:
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]
    chunks: list[str] = []
    start, total = 0, len(cleaned)
    while start < total:
        end = min(start + max_chars, total)
        if end < total:
            split_at = max(cleaned.rfind("\n", start + max_chars // 2, end), cleaned.rfind(". ", start + max_chars // 2, end))
            if split_at > start:
                end = split_at + 1
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return chunks


def _batch_structured_chunks(resources: list[dict[str, Any]], resource_type: str, batch_size: int = 8) -> list[ChunkRecord]:
    """Whole resources only: a single FHIR resource is never split across chunks (SRS-MVP-DAT-005)."""
    if not resources:
        return []
    sorted_res = sorted(resources, key=extract_resource_date, reverse=True)
    records: list[ChunkRecord] = []
    for batch_idx in range(0, len(sorted_res), batch_size):
        batch = sorted_res[batch_idx: batch_idx + batch_size]
        lines = [format_fhir_entry_line(r) for r in batch]
        dates = [extract_resource_date(r) for r in batch if extract_resource_date(r)]
        date_range = dates[0] if dates else "undated"
        ids = [str(r.get("id") or f"batch-{batch_idx}-{n}") for n, r in enumerate(batch)]
        title = f"{resource_type} records ({date_range})"
        body = "\n".join(lines)
        records.append(ChunkRecord(
            chunk_id=f"{resource_type}:batch:{batch_idx}:{ids[0]}",
            resource_type=resource_type, resource_id=ids[0], effective_date=date_range,
            title=title, text=body, content_hash=make_content_hash(title, body), resource_ids=ids,
        ))
    return records


def build_patient_chunks(bundle: dict[str, Any], attachments: dict[str, str] | None = None) -> list[ChunkRecord]:
    attachments = attachments or {}
    records: list[ChunkRecord] = []

    for key, rtype in (("conditions", "Condition"), ("medications", "MedicationRequest"),
                       ("observations", "Observation"), ("allergies", "AllergyIntolerance"),
                       ("procedures", "Procedure")):
        entries = (bundle.get(key) or {}).get("entry") or []
        resources = [i["resource"] for i in entries if isinstance(i, dict) and isinstance(i.get("resource"), dict)]
        records.extend(_batch_structured_chunks(resources, rtype, batch_size=8))

    for idx, item in enumerate((bundle.get("encounters") or {}).get("entry") or []):
        res = (item or {}).get("resource") or {}
        if not isinstance(res, dict):
            continue
        rid = str(res.get("id") or f"enc-{idx}")
        r_date = extract_resource_date(res)
        reasons = [extract_code_display(rc) for rc in (res.get("reasonCode") or []) if isinstance(rc, dict)]
        text = f"{format_fhir_entry_line(res)}" + (f"; reasons: {', '.join(reasons)}" if reasons else "")
        title = f"Encounter ({r_date or 'undated'})"
        records.append(ChunkRecord(f"Encounter:{rid}:0", "Encounter", rid, r_date, title, text,
                                   make_content_hash(title, text), [rid]))

    for key, rtype in (("diagnostic_reports", "DiagnosticReport"), ("documents", "DocumentReference")):
        for idx, item in enumerate((bundle.get(key) or {}).get("entry") or []):
            res = (item or {}).get("resource") or {}
            if not isinstance(res, dict):
                continue
            rid = str(res.get("id") or f"{rtype.lower()}-{idx}")
            r_date = extract_resource_date(res)
            label = extract_code_display(res.get("code") or res.get("type"))
            parts = [p for p in (
                f"[{rtype}] {label}" + (f" ({r_date})" if r_date else ""),
                str(res.get("description") or "").strip(),
                str(res.get("conclusion") or "").strip(),
                attachments.get(f"{rtype}:{rid}", ""),
            ) if p]
            for part_idx, chunk in enumerate(chunk_text("\n\n".join(parts))):
                title = f"{rtype}: {label}" + (f" ({r_date})" if r_date else "")
                records.append(ChunkRecord(f"{rtype}:{rid}:{part_idx}", rtype, rid, r_date, title, chunk,
                                           make_content_hash(title, chunk), [rid]))
    return records
