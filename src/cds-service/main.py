import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from fhir_ingest import (
    build_active_snapshot,
    build_patient_chunks,
    count_bundle_resources,
    extract_patient_name,
    fetch_full_patient_bundle,
    format_patient_card,
    summarize_fhir_data,
)
from rag_store import (
    FASTEMBED_MODEL,
    delete_patient_index,
    get_index_status,
    hybrid_search,
    sync_patient_chunks,
)

load_dotenv()

OPENEMR_BASE_URL = os.getenv("OPENEMR_BASE_URL", "https://localhost:8443").rstrip("/")
CLIENT_ID = os.getenv("OPENEMR_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("OPENEMR_CLIENT_SECRET", "")
OE_USER = os.getenv("OPENEMR_USERNAME", "admin")
OE_PASS = os.getenv("OPENEMR_PASSWORD", "pass")
OPENEMR_SCOPES = os.getenv(
    "OPENEMR_SCOPES",
    "openid fhirUser api:fhir user/Patient.read user/Condition.read user/Observation.read user/MedicationRequest.read",
)
LMSTUDIO_BASE_URL = os.getenv("LMSTUDIO_BASE_URL", "http://localhost:1234/v1").rstrip("/")
MODEL_ID = os.getenv("LMSTUDIO_MODEL", "gemma-3-4b-it-abliterated")

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML_PATH = STATIC_DIR / "index.html"

app = FastAPI(title="OpenEMR Local AI CDS & Chat Service")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

llm_client = AsyncOpenAI(
    base_url=LMSTUDIO_BASE_URL,
    api_key="lm-studio",
)


# --- Pydantic Models ---

class CDSHookRequest(BaseModel):
    hook: str
    hookInstance: str
    context: dict[str, Any]
    prefetch: dict[str, Any] | None = None
    fhirAuthorization: dict[str, Any] | None = None


class ClinicalInsight(BaseModel):
    summary: str = Field(..., max_length=140, description="One-sentence headline for the clinician card")
    indicator: Literal["info", "warning", "critical"]
    detail: str = Field(..., description="Concise clinical rationale citing exact FHIR values")


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1)


class ChatRequest(BaseModel):
    patient_id: str | None = None
    messages: list[ChatMessage] = Field(..., min_length=1)
    temperature: float = Field(default=0.2, ge=0.0, le=1.5)
    include_chart_context: bool = True
    use_rag: bool = True
    top_k: int = Field(default=6, ge=1, le=15)


# --- OpenEMR OAuth2 Token Cache & FHIR R4 Client ---

class OpenEMRTokenCache:
    """Thread/async-safe cache for OpenEMR OAuth2 password-grant access tokens."""

    def __init__(self) -> None:
        self._token: str | None = None
        self._expires_at: float = 0.0
        self._lock = asyncio.Lock()

    async def get_token(self, client: httpx.AsyncClient, force_refresh: bool = False) -> str:
        if not force_refresh and self._token and time.monotonic() < self._expires_at:
            return self._token

        async with self._lock:
            if not force_refresh and self._token and time.monotonic() < self._expires_at:
                return self._token

            if not CLIENT_ID or not CLIENT_SECRET:
                raise HTTPException(
                    status_code=500,
                    detail="OPENEMR_CLIENT_ID and OPENEMR_CLIENT_SECRET must be configured in .env",
                )

            token_url = f"{OPENEMR_BASE_URL}/oauth2/default/token"
            data = {
                "grant_type": "password",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "user_role": "users",
                "username": OE_USER,
                "password": OE_PASS,
                "scope": OPENEMR_SCOPES,
            }
            try:
                resp = await client.post(
                    token_url,
                    data=data,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
            except httpx.HTTPError as exc:
                raise HTTPException(
                    status_code=502,
                    detail=f"Cannot reach OpenEMR OAuth2 endpoint at {token_url}: {exc}",
                ) from exc

            if resp.status_code != 200:
                raise HTTPException(
                    status_code=401,
                    detail=f"OpenEMR OAuth2 failed ({resp.status_code}): {resp.text}",
                )

            payload = resp.json()
            token = payload.get("access_token", "")
            if token.count(".") != 2:
                raise HTTPException(status_code=401, detail=f"Invalid JWT returned from OpenEMR: {resp.text}")

            expires_in = int(payload.get("expires_in", 300))
            self._token = token
            self._expires_at = time.monotonic() + max(expires_in - 30, 30)
            return token

    def invalidate(self) -> None:
        self._token = None
        self._expires_at = 0.0


token_cache = OpenEMRTokenCache()


def create_openemr_client(timeout: float = 15.0) -> httpx.AsyncClient:
    # verify=False bypasses OpenEMR's self-signed local TLS certificate
    return httpx.AsyncClient(verify=False, timeout=timeout)


async def get_openemr_token(client: httpx.AsyncClient) -> str:
    return await token_cache.get_token(client)


async def openemr_fhir_get(
    client: httpx.AsyncClient,
    url: str,
    bearer_token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    token = bearer_token or await token_cache.get_token(client)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/fhir+json"}
    resp = await client.get(url, headers=headers)

    # Refresh cached service token once if OpenEMR rejects an expired token
    if resp.status_code == 401 and bearer_token is None:
        token = await token_cache.get_token(client, force_refresh=True)
        headers["Authorization"] = f"Bearer {token}"
        resp = await client.get(url, headers=headers)

    if resp.status_code == 200:
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, {}
    return resp.status_code, {}


async def fetch_live_patient_bundle(patient_id: str, bearer_token: str | None = None) -> dict[str, Any]:
    fhir_base = f"{OPENEMR_BASE_URL}/apis/default/fhir"
    queries = {
        "patient": f"{fhir_base}/Patient/{patient_id}",
        "conditions": f"{fhir_base}/Condition?patient={patient_id}",
        "observations": f"{fhir_base}/Observation?patient={patient_id}&_count=30",
        "medications": f"{fhir_base}/MedicationRequest?patient={patient_id}",
    }

    async with create_openemr_client() as client:
        # Warm the token once before concurrent FHIR requests
        active_token = bearer_token or await token_cache.get_token(client)
        results = await asyncio.gather(
            *(openemr_fhir_get(client, url, active_token) for url in queries.values()),
            return_exceptions=False,
        )

    fetched: dict[str, Any] = {}
    for key, (status_code, payload) in zip(queries.keys(), results):
        fetched[key] = payload if status_code == 200 else {}
    return fetched


async def search_openemr_patients(query: str = "", count: int = 20) -> list[dict[str, Any]]:
    fhir_base = f"{OPENEMR_BASE_URL}/apis/default/fhir"
    params: dict[str, Any] = {"_count": count}
    if query.strip():
        params["name"] = query.strip()

    async with create_openemr_client() as client:
        token = await token_cache.get_token(client)
        url = str(httpx.URL(f"{fhir_base}/Patient", params=params))
        status_code, bundle = await openemr_fhir_get(client, url, token)

    if status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"Failed to query OpenEMR Patient FHIR endpoint (HTTP {status_code}).",
        )

    patients: list[dict[str, Any]] = []
    for item in bundle.get("entry", []) if isinstance(bundle, dict) else []:
        res = item.get("resource", {})
        if res.get("resourceType") != "Patient":
            continue
        patients.append(format_patient_card(res))
    return patients


# --- Helpers: Model Resolution & RAG Sync ---

async def sync_patient_rag(patient_id: str) -> dict[str, Any]:
    fhir_base = f"{OPENEMR_BASE_URL}/apis/default/fhir"
    async with create_openemr_client(timeout=30.0) as client:
        active_token = await token_cache.get_token(client)

        async def _fhir_get(url: str) -> tuple[int, dict[str, Any]]:
            return await openemr_fhir_get(client, url, active_token)

        bundle, warnings, attachments = await fetch_full_patient_bundle(
            patient_id=patient_id,
            fhir_base=fhir_base,
            active_scopes=OPENEMR_SCOPES,
            fhir_get=_fhir_get,
        )

    patient_res = bundle.get("patient", {})
    if not isinstance(patient_res, dict) or patient_res.get("resourceType") != "Patient":
        raise HTTPException(status_code=404, detail=f"Patient '{patient_id}' not found in OpenEMR.")

    patient_card = format_patient_card(patient_res)
    counts = count_bundle_resources(bundle)
    snapshot = build_active_snapshot(bundle)
    chunks = build_patient_chunks(bundle, attachments=attachments)
    sync_stats = await asyncio.to_thread(
        sync_patient_chunks,
        patient_id,
        chunks,
        snapshot,
        counts,
        patient_card,
    )

    return {
        "patient": patient_card,
        "counts": counts,
        "snapshot": snapshot,
        "sync": sync_stats,
        "warnings": warnings,
    }


def find_matching_model(models: list[str], configured: str) -> str | None:
    if configured in models:
        return configured
    target = configured.lower()
    for candidate in models:
        if target in candidate.lower():
            return candidate
    return None


def parse_clinical_insight(raw_content: str) -> ClinicalInsight:
    cleaned = raw_content.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    parsed = json.loads(cleaned)
    if isinstance(parsed, dict) and isinstance(parsed.get("summary"), str) and len(parsed["summary"]) > 140:
        parsed["summary"] = parsed["summary"][:137].rstrip() + "..."
    return ClinicalInsight.model_validate(parsed)


# --- Single-Page Chat UI ---

@app.get("/", response_class=HTMLResponse)
def serve_chat_ui():
    if not INDEX_HTML_PATH.exists():
        raise HTTPException(status_code=404, detail="Chat UI static/index.html not found.")
    return HTMLResponse(content=INDEX_HTML_PATH.read_text(encoding="utf-8"))


# --- Health, Patient Search, Summary & Streaming Chat Endpoints ---

@app.get("/api/health")
async def check_health():
    openemr_status: dict[str, Any] = {"ok": False, "url": OPENEMR_BASE_URL, "detail": ""}
    lmstudio_status: dict[str, Any] = {
        "ok": False,
        "url": LMSTUDIO_BASE_URL,
        "model": MODEL_ID,
        "available_models": [],
        "detail": "",
    }

    async def probe_openemr() -> None:
        try:
            async with create_openemr_client(timeout=3.5) as client:
                token = await token_cache.get_token(client)
                resp = await client.get(
                    f"{OPENEMR_BASE_URL}/apis/default/fhir/metadata",
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/fhir+json"},
                )
                openemr_status["ok"] = resp.status_code == 200
                openemr_status["detail"] = "Connected (FHIR R4 + OAuth2 OK)" if resp.status_code == 200 else f"HTTP {resp.status_code}"
        except HTTPException as exc:
            openemr_status["detail"] = str(exc.detail)
        except Exception as exc:
            openemr_status["detail"] = str(exc)

    async def probe_lmstudio() -> None:
        try:
            async with httpx.AsyncClient(timeout=3.5) as client:
                resp = await client.get(f"{LMSTUDIO_BASE_URL}/models")
                if resp.status_code == 200:
                    models = [m.get("id") for m in resp.json().get("data", []) if m.get("id")]
                    matched_model = find_matching_model(models, MODEL_ID)
                    lmstudio_status["ok"] = True
                    lmstudio_status["available_models"] = models
                    if matched_model:
                        lmstudio_status["model"] = matched_model
                        lmstudio_status["detail"] = "Connected"
                    elif not models:
                        lmstudio_status["detail"] = "Connected (no model currently loaded)"
                    else:
                        lmstudio_status["detail"] = f"Connected (configured model '{MODEL_ID}' not listed)"
                else:
                    lmstudio_status["detail"] = f"HTTP {resp.status_code}"
        except Exception as exc:
            lmstudio_status["detail"] = str(exc)

    await asyncio.gather(probe_openemr(), probe_lmstudio())
    return {"openemr": openemr_status, "lmstudio": lmstudio_status}


@app.get("/api/patients")
async def list_patients(
    q: str = Query(default="", description="Optional patient name filter"),
    count: int = Query(default=20, ge=1, le=100),
):
    patients = await search_openemr_patients(query=q, count=count)
    return {"patients": patients, "count": len(patients)}


@app.get("/api/patients/{patient_id}/summary")
async def get_patient_summary(patient_id: str):
    fhir_data = await fetch_live_patient_bundle(patient_id)
    patient_res = fhir_data.get("patient", {})
    if not isinstance(patient_res, dict) or patient_res.get("resourceType") != "Patient":
        raise HTTPException(status_code=404, detail=f"Patient '{patient_id}' not found in OpenEMR.")

    rag_status = await asyncio.to_thread(get_index_status, patient_id)
    return {
        "patient": format_patient_card(patient_res),
        "counts": count_bundle_resources(fhir_data),
        "summary": summarize_fhir_data(fhir_data),
        "rag": {
            "indexed": rag_status["indexed"],
            "chunk_count": rag_status["chunk_count"],
            "last_synced_at": rag_status["last_synced_at"],
            "embedding_model": rag_status["embedding_model"],
        },
    }


@app.get("/api/patients/{patient_id}/rag")
async def get_patient_rag_status(patient_id: str):
    return await asyncio.to_thread(get_index_status, patient_id)


@app.post("/api/patients/{patient_id}/sync")
async def sync_patient_rag_endpoint(patient_id: str):
    return await sync_patient_rag(patient_id)


@app.delete("/api/patients/{patient_id}/rag")
async def delete_patient_rag_endpoint(patient_id: str):
    deleted = await asyncio.to_thread(delete_patient_index, patient_id)
    return {"patient_id": patient_id, "deleted": deleted}


@app.post("/api/chat")
async def chat_with_openemr(payload: ChatRequest):
    clinical_context = "No patient is currently selected."
    patient_label = "None"
    retrieved_sources: list[dict[str, Any]] = []

    if payload.patient_id and payload.include_chart_context:
        if payload.use_rag:
            rag_status = await asyncio.to_thread(get_index_status, payload.patient_id)
            if not rag_status["indexed"]:
                sync_res = await sync_patient_rag(payload.patient_id)
                snapshot = sync_res["snapshot"]
                patient_card = sync_res["patient"]
            else:
                snapshot = rag_status["snapshot"] or "No active chart snapshot available."
                patient_card = rag_status["patient"] or {"name": payload.patient_id}

            patient_label = patient_card.get("name") or payload.patient_id
            latest_user_query = next(
                (m.content for m in reversed(payload.messages) if m.role == "user"),
                payload.messages[-1].content,
            )
            hits = await asyncio.to_thread(
                hybrid_search,
                payload.patient_id,
                latest_user_query,
                payload.top_k,
            )
            retrieved_sources = [
                {
                    "chunk_id": h["chunk_id"],
                    "resource_type": h["resource_type"],
                    "effective_date": h["effective_date"],
                    "title": h["title"],
                    "score": h["score"],
                }
                for h in hits
            ]

            if hits:
                rag_blocks = "\n\n".join(
                    f"[Source: {h['title']} | id={h['resource_id']}]\n{h['text']}"
                    for h in hits
                )
            else:
                rag_blocks = "No additional historical chunks indexed."

            clinical_context = (
                f"Active Chart Snapshot:\n{snapshot}\n\n"
                f"Retrieved Patient History (Per-Patient RAG, top {len(hits)}):\n{rag_blocks}"
            )
        else:
            fhir_data = await fetch_live_patient_bundle(payload.patient_id)
            patient_res = fhir_data.get("patient", {})
            if not isinstance(patient_res, dict) or patient_res.get("resourceType") != "Patient":
                raise HTTPException(status_code=404, detail=f"Patient '{payload.patient_id}' not found in OpenEMR.")
            patient_label = extract_patient_name(patient_res)
            clinical_context = summarize_fhir_data(fhir_data)
    elif payload.patient_id:
        patient_label = payload.patient_id
        clinical_context = "Chart context injection was disabled by the user for this message."

    system_prompt = (
        "You are a local Healthcare & EHR Assistant connected to OpenEMR FHIR R4 records.\n"
        "Guidelines:\n"
        "- Ground clinical facts strictly in the Patient FHIR Context below.\n"
        "- Cite exact values, units, statuses, dates, and source labels when present.\n"
        "- If asked for information not present in the context (e.g., allergies, imaging, notes, or missing labs), "
        "state clearly that it is not available in the indexed/fetched FHIR records rather than guessing.\n"
        "- Keep responses concise, structured, and clearly formatted.\n\n"
        f"Selected Patient: {patient_label}\n"
        f"{clinical_context}"
    )

    llm_messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    llm_messages.extend({"role": m.role, "content": m.content} for m in payload.messages[-20:])

    async def event_stream():
        try:
            if retrieved_sources:
                yield f"data: {json.dumps({'sources': retrieved_sources})}\n\n"
            stream = await llm_client.chat.completions.create(
                model=MODEL_ID,
                temperature=payload.temperature,
                messages=llm_messages,
                stream=True,
            )
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    yield f"data: {json.dumps({'delta': delta})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'error': f'LM Studio inference error: {exc}'})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# --- CDS Hooks Endpoints ---

@app.get("/cds-services")
def discover_services():
    return {
        "services": [
            {
                "id": "ai-patient-brief",
                "hook": "patient-view",
                "title": "AI Longitudinal Chart & Lab Risk Brief",
                "description": "Pulls live FHIR data from OpenEMR and generates a clinical decision card.",
                "prefetch": {
                    "patient": "Patient/{{context.patientId}}",
                    "conditions": "Condition?patient={{context.patientId}}",
                    "observations": "Observation?patient={{context.patientId}}&_count=15",
                    "medications": "MedicationRequest?patient={{context.patientId}}",
                },
            }
        ]
    }


@app.post("/cds-services/ai-patient-brief")
async def run_patient_brief(payload: CDSHookRequest):
    patient_id = payload.context.get("patientId")
    if not patient_id:
        raise HTTPException(status_code=400, detail="Missing context.patientId")

    # Use prefetched data if provided; otherwise query OpenEMR's FHIR R4 server directly
    if payload.prefetch:
        fhir_data = payload.prefetch
    else:
        incoming_token = (payload.fhirAuthorization or {}).get("access_token")
        fhir_data = await fetch_live_patient_bundle(patient_id, incoming_token)

    clinical_context = summarize_fhir_data(fhir_data)

    try:
        response = await llm_client.chat.completions.create(
            model=MODEL_ID,
            temperature=0.2,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a Clinical Decision Support engine. Review the patient's FHIR records "
                        "for abnormal labs, drug-disease interactions, or care gaps. Cite exact values."
                    ),
                },
                {"role": "user", "content": f"Patient FHIR Summary:\n{clinical_context}"},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "cds_insight",
                    "strict": True,
                    "schema": ClinicalInsight.model_json_schema(),
                },
            },
        )
        insight = parse_clinical_insight(response.choices[0].message.content or "")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LM Studio inference error: {exc}")

    return {
        "cards": [
            {
                "summary": insight.summary,
                "indicator": insight.indicator,
                "detail": insight.detail,
                "source": {"label": f"OpenEMR Local AI CDS ({MODEL_ID})"},
            }
        ]
    }
