"""OpenEMR local AI chart assistant (MVP).  Run with:  uvicorn main:create_app --factory"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from contextlib import aclosing
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import rag_store
from app_store import PROBLEM_CATEGORIES, AppStore
from auth import COOKIE_NAME, AuthError, OidcClient, RateLimiter, Session, SessionStore
from config import APP_VERSION, PROMPT_VERSION, ConfigError, Settings, check_embedding_cache, load_settings, validate_settings
from fhir_ingest import format_patient_card
from obs import correlation_id, setup_logging
from openemr import OpenEMRClient, UpstreamError, default_http_factory
from pipeline import (
    InferenceQueue, LLMBackend, OpenAICompatBackend, QueueTimeout, build_system_prompt, match_model, route_query,
    verify_answer, window_history,
)
from sync_service import PatientNotFound, SyncService, age_seconds, index_state

log = logging.getLogger("cds")
PATIENT_ID_RE = re.compile(r"^[A-Za-z0-9.-]{1,64}$")
CSP = "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'"


class ChatRequest(BaseModel):
    patient_id: str | None = None
    conversation_id: str | None = None
    message: str | None = Field(default=None, max_length=8000)
    messages: list[dict[str, str]] | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=1.5)
    include_chart_context: bool = True
    use_rag: bool = True
    top_k: int = Field(default=6, ge=1, le=15)


class ReportRequest(BaseModel):
    category: Literal["incorrect_value", "wrong_patient", "out_of_scope_advice", "missing_data", "other"]
    comment: str | None = Field(default=None, max_length=5000)


class SecurityHeadersMiddleware:
    """Pure ASGI (keeps SSE streaming and disconnect cancellation intact)."""

    def __init__(self, app, extra: dict[str, str]) -> None:
        self.app, self.extra = app, extra

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        cid = uuid.uuid4().hex[:12]
        token = correlation_id.set(cid)
        started = time.perf_counter()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                for k, v in {**self.extra, "x-correlation-id": cid}.items():
                    if k.lower().encode() not in present:
                        headers.append((k.lower().encode(), v.encode()))
                message = {**message, "headers": headers}
                log.info("request", extra={"path": scope.get("path"), "method": scope.get("method"),
                                           "status": message["status"],
                                           "latency_ms": round((time.perf_counter() - started) * 1000, 1)})
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            correlation_id.reset(token)


def _sse(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj)}\n\n"


def baseline() -> dict[str, Any]:
    """Configuration baseline for the running build (SRS-MVP-RSK-002)."""
    import hashlib as _h, os as _os
    lock = Path(__file__).resolve().parent / "requirements.lock"
    return {
        "app_version": APP_VERSION, "prompt_version": PROMPT_VERSION,
        "source_revision": _os.getenv("SOURCE_REVISION", "unknown"),
        "image_digest": _os.getenv("IMAGE_DIGEST", "unknown"),
        "requirements_lock_sha256": _h.sha256(lock.read_bytes()).hexdigest() if lock.exists() else "missing",
        "embedding_model_digest": _os.getenv("FASTEMBED_MODEL_DIGEST", "unknown"),
    }


def create_app(
    settings: Settings | None = None,
    *,
    llm: LLMBackend | None = None,
    http_factory=None,
    clock=time.time,
) -> FastAPI:
    s = settings or load_settings()
    setup_logging()
    for w in validate_settings(s):
        log.warning(w)
    check_embedding_cache(s)
    s.data_dir.mkdir(parents=True, exist_ok=True)
    rag_store.configure(s.rag_dir, s.fastembed_model, s.fastembed_cache_dir)
    store = AppStore(s.app_db_path)
    if not store.check():
        raise ConfigError("app.db is not usable")

    factory = http_factory or default_http_factory(s)
    sessions = SessionStore(s, clock=clock)
    oidc = OidcClient(s, factory)

    async def token_getter(sess: Session, force: bool) -> str:
        try:
            return await oidc.ensure_token(sess, sessions, force)
        except AuthError as exc:
            raise HTTPException(401, "Session expired; please sign in again") from exc

    emr = OpenEMRClient(s, factory, token_getter)
    sync = SyncService(s, emr)
    backend: LLMBackend = llm or OpenAICompatBackend(s.llm_base_url, s.llm_model)
    queue = InferenceQueue(s.max_concurrent_llm, s.llm_queue_timeout_seconds)
    limiter = RateLimiter()
    authz_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

    app = FastAPI(title="OpenEMR Local AI Chart Assistant", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SecurityHeadersMiddleware, extra={
        "content-security-policy": CSP, "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
        "cache-control": "no-store"})
    if s.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=True,
                           allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type", "X-CSRF-Token"])

    app.state.settings, app.state.store, app.state.sessions = s, store, sessions
    app.state.sync, app.state.queue, app.state.oidc = sync, queue, oidc

    # ───────── error handling: never echo upstream bodies, input values or stack traces (SEC-008) ─────────

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        fields = [".".join(str(p) for p in e["loc"] if p != "body") for e in exc.errors()]
        return JSONResponse({"detail": "Invalid request", "fields": fields}, status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.error("unhandled_error", extra={"exc_type": type(exc).__name__})
        return JSONResponse({"detail": "Internal error", "correlation_id": correlation_id.get()}, status_code=500)

    # ───────── dependencies ─────────

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    async def user_dep(request: Request) -> Session:
        sess = sessions.get(request.cookies.get(COOKIE_NAME))
        if not sess:
            store.audit("anonymous", "auth_failed", "denied", detail={"path": request.url.path})
            raise HTTPException(401, "Authentication required")
        if request.method in ("POST", "DELETE", "PUT", "PATCH"):
            if request.headers.get("x-csrf-token") != sess.csrf:
                store.audit(sess.user_id, "auth_failed", "denied", detail={"reason": "csrf"})
                raise HTTPException(403, "CSRF validation failed")
        is_chat = request.url.path == "/api/chat"
        if not limiter.allow(f"user:{sess.user_id}", s.rate_limit_per_minute) or not limiter.allow(
                f"ip:{client_ip(request)}", s.rate_limit_per_minute * 3) or (
                is_chat and not limiter.allow(f"chat:{sess.user_id}", s.chat_rate_limit_per_minute)):
            raise HTTPException(429, "Too many requests")
        return sess

    def require_role(*roles: str):
        async def dep(sess: Session = Depends(user_dep)) -> Session:
            if sess.role not in roles:
                store.audit(sess.user_id, "authz_denied", "denied", detail={"needed": list(roles)})
                raise HTTPException(403, "Insufficient role")
            return sess
        return dep

    def check_pid(patient_id: str) -> str:
        if not PATIENT_ID_RE.fullmatch(patient_id or ""):
            raise HTTPException(400, "Invalid patient id")
        return patient_id

    async def authorize_patient(sess: Session, patient_id: str) -> dict[str, Any]:
        """Verify the user may read this patient using THEIR delegated token (SRS-MVP-SEC-004)."""
        check_pid(patient_id)
        now = clock()
        if len(authz_cache) > 500:
            for k in [k for k, (exp, _) in authz_cache.items() if now >= exp]:
                authz_cache.pop(k, None)
        key = (sess.user_id, patient_id)
        hit = authz_cache.get(key)
        if hit and now < hit[0]:
            return hit[1]
        try:
            status, res = await emr.read_patient(sess, patient_id)
        except UpstreamError:
            raise HTTPException(503, "Cannot verify patient access right now") from None
        if status == 200 and res.get("resourceType") == "Patient":
            authz_cache[key] = (clock() + s.authz_cache_seconds, res)
            return res
        authz_cache.pop(key, None)
        if status == 404:
            raise HTTPException(404, "Patient not found")
        if status in (401, 403):
            store.audit(sess.user_id, "authz_denied", "denied", patient_id=patient_id)
            raise HTTPException(403, "Access to this patient is not permitted")
        raise HTTPException(503, "Cannot verify patient access right now")

    # ───────── public / auth routes ─────────

    @app.get("/health/live")
    async def live():
        return {"status": "ok"}

    @app.get("/auth/login")
    async def login():
        try:
            return RedirectResponse(await oidc.login_url(), status_code=302)
        except Exception:
            raise HTTPException(503, "Identity provider unavailable") from None

    @app.get("/auth/callback")
    async def callback(request: Request, code: str = "", state: str = ""):
        try:
            if not code or not state:
                raise AuthError("missing code/state")
            sess = await oidc.complete_login(code, state, sessions)
        except AuthError:
            store.audit("anonymous", "auth_failed", "denied", detail={"stage": "callback"})
            return HTMLResponse("<!doctype html><title>Sign-in failed</title><p>Sign-in failed. "
                                "Close this tab and try again.</p>", status_code=401)
        store.audit(sess.user_id, "login", "success", detail={"role": sess.role})
        resp = RedirectResponse("/", status_code=302)
        resp.set_cookie(COOKIE_NAME, sess.sid, httponly=True, secure=s.cookie_secure, samesite="lax",
                        max_age=s.session_absolute_hours * 3600, path="/")
        return resp

    @app.post("/auth/logout")
    async def logout(request: Request, sess: Session = Depends(user_dep)):
        store.audit(sess.user_id, "logout", "success")
        sessions.delete(sess.sid)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE_NAME, path="/")
        return resp

    # ───────── UI ─────────

    static_dir = s.base_dir / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        if not sessions.get(request.cookies.get(COOKIE_NAME)):
            return RedirectResponse("/auth/login", status_code=302)
        return HTMLResponse((static_dir / "index.html").read_text(encoding="utf-8"))

    @app.get("/api/me")
    async def me(sess: Session = Depends(user_dep)):
        return {"user_id": sess.user_id, "display_name": sess.display_name, "role": sess.role,
                "csrf_token": sess.csrf, "session_idle_minutes": s.session_idle_minutes}

    @app.get("/api/health")
    async def health(sess: Session = Depends(user_dep)):
        async def llm_probe() -> dict[str, Any]:
            out: dict[str, Any] = {"ok": False, "model": s.llm_model, "available_models": [], "detail": ""}
            try:
                models = await asyncio.wait_for(backend.list_models(), 4)
                out.update(ok=True, available_models=models)
                m = match_model(models, s.llm_model)
                out["model"] = m or s.llm_model
                out["detail"] = "Connected" if m else ("Connected (no model loaded)" if not models
                                                         else f"Connected (configured model '{s.llm_model}' not listed)")
            except Exception:
                out["detail"] = "LLM runtime unreachable"
            return out

        emr_ok, llm_status = await asyncio.gather(emr.probe(sess), llm_probe())
        cache = s.fastembed_cache_dir
        embed_ready = bool(rag_store._EMBED_OVERRIDE) or (cache.exists() and any(cache.iterdir()))
        return {
            "openemr": {"ok": emr_ok, "detail": "Connected" if emr_ok else "OpenEMR unreachable or access denied"},
            "lmstudio": llm_status,
            "fastembed": {"ok": embed_ready, "model": s.fastembed_model},
            "app_db": {"ok": store.check()},
            "baseline": baseline(),
            "versions": {"app": APP_VERSION, "prompt": PROMPT_VERSION, "embedding_model": s.fastembed_model,
                         "llm_model": llm_status["model"], "max_concurrent_llm": s.max_concurrent_llm},
        }

    # ───────── patients ─────────

    @app.get("/api/patients")
    async def list_patients(q: str = Query(default="", max_length=100), count: int = Query(default=20, ge=1, le=100),
                            sess: Session = Depends(user_dep)):
        try:
            resources = await emr.search_patients(sess, q, count)
        except UpstreamError:
            raise HTTPException(502, "OpenEMR patient search failed") from None
        store.audit(sess.user_id, "patient_search", detail={"has_query": bool(q.strip()), "count": len(resources)})
        patients = [format_patient_card(r) for r in resources]
        return {"patients": patients, "count": len(patients)}

    def _rag_view(status: dict[str, Any]) -> dict[str, Any]:
        state = index_state(status, s)
        return {"indexed": status["indexed"], "chunk_count": status["chunk_count"],
                "last_synced_at": status["last_synced_at"], "stale": state in ("stale", "hard_stale"),
                "index_state": state, "embedding_model": status["embedding_model"], "warnings": status["warnings"]}

    async def _status(patient_id: str, access_class: str) -> dict[str, Any]:
        return await asyncio.to_thread(rag_store.get_index_status, patient_id, access_class)

    async def _ensure_index(sess: Session, patient_id: str) -> dict[str, Any]:
        status = await _status(patient_id, sess.access_class)
        state = index_state(status, s)
        if state in ("missing", "hard_stale"):
            try:
                await sync.sync(sess, patient_id, sess.access_class)
            except PatientNotFound:
                raise HTTPException(404, "Patient not found") from None
            except UpstreamError:
                raise HTTPException(502, "OpenEMR sync failed") from None
            status = await _status(patient_id, sess.access_class)
        elif state == "stale":
            sync.start_background_resync(sess, patient_id, sess.access_class)
        return status

    @app.get("/api/patients/{patient_id}/summary")
    async def patient_summary(patient_id: str, sess: Session = Depends(user_dep)):
        patient_res = await authorize_patient(sess, patient_id)
        status = await _ensure_index(sess, patient_id)
        store.audit(sess.user_id, "patient_view", patient_id=patient_id)
        return {"patient": format_patient_card(patient_res), "counts": status["counts"] or {},
                "summary": status["snapshot"] or "", "rag": _rag_view(status)}

    @app.get("/api/patients/{patient_id}/rag")
    async def patient_rag(patient_id: str, sess: Session = Depends(user_dep)):
        await authorize_patient(sess, patient_id)
        return _rag_view(await _status(patient_id, sess.access_class))

    @app.post("/api/patients/{patient_id}/sync")
    async def patient_sync(patient_id: str, sess: Session = Depends(user_dep)):
        await authorize_patient(sess, patient_id)
        try:
            result = await sync.sync(sess, patient_id, sess.access_class)
        except PatientNotFound:
            raise HTTPException(404, "Patient not found") from None
        except UpstreamError:
            store.audit(sess.user_id, "rag_sync", "error", patient_id=patient_id)
            raise HTTPException(502, "OpenEMR sync failed") from None
        store.audit(sess.user_id, "rag_sync", patient_id=patient_id,
                    detail={"chunks": result["sync"]["total_chunks"], "warnings": len(result["warnings"])})
        return result

    @app.delete("/api/patients/{patient_id}/rag")
    async def patient_rag_delete(patient_id: str, sess: Session = Depends(require_role("Admin"))):
        await authorize_patient(sess, patient_id)
        deleted = await asyncio.to_thread(rag_store.delete_patient_index, patient_id)
        store.audit(sess.user_id, "rag_delete", patient_id=patient_id, detail={"deleted": deleted})
        return {"patient_id": patient_id, "deleted": deleted}

    # ───────── conversations ─────────

    def _owned_conversation(sess: Session, conversation_id: str) -> dict[str, Any]:
        conv = store.get_conversation(conversation_id)
        if not conv or conv["user_id"] != sess.user_id:
            raise HTTPException(404, "Conversation not found")
        return conv

    async def _chart_changed(sess: Session, conv: dict[str, Any]) -> tuple[bool, str | None]:
        status = await _status(conv["patient_id"], sess.access_class)
        cur, last = status.get("snapshot_hash"), conv.get("last_snapshot_hash")
        return bool(cur and last and cur != last), status.get("last_synced_at")

    @app.get("/api/patients/{patient_id}/conversations")
    async def list_conversations(patient_id: str, sess: Session = Depends(user_dep)):
        await authorize_patient(sess, patient_id)
        return {"conversations": store.list_conversations(patient_id, sess.user_id)}

    @app.get("/api/conversations/{conversation_id}")
    async def get_conversation(conversation_id: str, sess: Session = Depends(user_dep)):
        conv = _owned_conversation(sess, conversation_id)
        await authorize_patient(sess, conv["patient_id"])
        msgs = store.get_messages(conversation_id)
        changed, synced = await _chart_changed(sess, conv)
        return {"conversation": conv, "messages": msgs, "chart_changed": changed,
                "last_message_at": msgs[-1]["created_at"] if msgs else None, "index_synced_at": synced}

    @app.get("/api/conversations/{conversation_id}/export")
    async def export_conversation(conversation_id: str, sess: Session = Depends(user_dep)):
        conv = _owned_conversation(sess, conversation_id)
        await authorize_patient(sess, conv["patient_id"])
        store.audit(sess.user_id, "conversation_export", patient_id=conv["patient_id"])
        return {"conversation": conv, "messages": store.get_messages(conversation_id), "app_version": APP_VERSION}

    @app.delete("/api/conversations/{conversation_id}")
    async def delete_conversation(conversation_id: str, sess: Session = Depends(require_role("Admin"))):
        conv = store.get_conversation(conversation_id)
        if not conv:
            raise HTTPException(404, "Conversation not found")
        await authorize_patient(sess, conv["patient_id"])
        store.delete_conversation(conversation_id)
        store.audit(sess.user_id, "conversation_delete", patient_id=conv["patient_id"])
        return {"deleted": True}

    # ───────── problem reports & audit ─────────

    @app.post("/api/messages/{message_id}/report")
    async def report_message(message_id: str, body: ReportRequest, sess: Session = Depends(user_dep)):
        msg = store.get_message(message_id)
        if not msg or msg["owner_id"] != sess.user_id or msg["role"] != "assistant":
            raise HTTPException(404, "Message not found")
        await authorize_patient(sess, msg["patient_id"])
        rid = store.add_problem_report(message_id, sess.user_id, body.category, body.comment, s.problem_comment_max_chars)
        store.audit(sess.user_id, "problem_report", patient_id=msg["patient_id"], detail={"category": body.category})
        return {"report_id": rid}

    @app.get("/api/admin/problem-reports")
    async def problem_reports(status: str | None = None, sess: Session = Depends(require_role("Admin"))):
        return {"reports": store.list_problem_reports(status)}

    @app.get("/api/admin/audit")
    async def audit_log(user_id: str | None = None, patient_id: str | None = None, action: str | None = None,
                        limit: int = Query(default=200, ge=1, le=1000), sess: Session = Depends(require_role("Admin"))):
        return {"events": store.query_audit(user_id, patient_id, action, limit)}

    # ───────── chat ─────────

    @app.post("/api/chat")
    async def chat(payload: ChatRequest, sess: Session = Depends(user_dep)):
        user_text = (payload.message or "").strip()
        if not user_text and payload.messages:
            user_text = next((m.get("content", "") for m in reversed(payload.messages) if m.get("role") == "user"), "").strip()
        if not user_text:
            raise HTTPException(422, "A user message is required")
        pid = check_pid(payload.patient_id) if payload.patient_id else None
        if payload.conversation_id and not pid:
            raise HTTPException(400, "conversation_id requires patient_id")
        patient_res = await authorize_patient(sess, pid) if pid else None
        patient_label = format_patient_card(patient_res)["name"] if patient_res else "None"

        conv: dict[str, Any] | None = None
        history: list[dict[str, str]] = []
        created_here = False
        if pid:
            if payload.conversation_id:
                conv = _owned_conversation(sess, payload.conversation_id)
                if conv["patient_id"] != pid:
                    raise HTTPException(404, "Conversation not found")
                history = [{"role": m["role"], "content": m["content"]} for m in store.get_messages(conv["conversation_id"])]
            else:
                cid = store.create_conversation(pid, sess.user_id, user_text[:60])
                conv, created_here = store.get_conversation(cid), True
        if not history and payload.messages and len(payload.messages) > 1:
            history = [
                {"role": m["role"], "content": m["content"]}
                for m in payload.messages[:-1]
                if m.get("role") in ("user", "assistant") and m.get("content")
            ]
        window, omitted = window_history(history, s.max_context_history_messages)
        store.audit(sess.user_id, "chat_query", patient_id=pid, detail={"rag": payload.use_rag,
                                                                        "chart": payload.include_chart_context})

        async def event_stream():
            content_parts: list[str] = []
            sources: list[dict[str, Any]] | None = None
            findings: list[dict[str, Any]] | None = None
            verification: dict[str, Any] | None = None
            provenance: dict[str, Any] = {}
            persisted = False
            slot = False

            def persist(aborted: bool) -> str | None:
                nonlocal persisted
                if persisted or not conv:
                    return None
                text = "".join(content_parts)
                if not text.strip():
                    if created_here:
                        store.delete_conversation(conv["conversation_id"])
                    persisted = True
                    return None
                persisted = True
                return store.append_exchange(
                    conv["conversation_id"], user_text, text, aborted=aborted, sources=sources, findings=findings,
                    verification=verification, provenance=provenance)

            try:
                changed, last_msg_at = False, None
                if conv and not created_here:
                    changed, _ = await _chart_changed(sess, conv)
                    msgs_prev = store.get_messages(conv["conversation_id"])
                    last_msg_at = msgs_prev[-1]["created_at"] if msgs_prev else None
                if conv:
                    yield _sse({"conversation": {"conversation_id": conv["conversation_id"], "title": conv["title"],
                                                 "omitted_history_count": omitted, "chart_changed": changed,
                                                 "last_message_at": last_msg_at}})

                include = bool(pid and payload.include_chart_context)
                snapshot = snap_hash = data_as_of = None
                hits: list[dict[str, Any]] = []
                authoritative: list[dict[str, Any]] = []
                chart_findings: list[dict[str, Any]] = []
                no_records = False

                if include and payload.use_rag:
                    status = await _status(pid, sess.access_class)
                    state = index_state(status, s)
                    if state in ("missing", "hard_stale"):
                        yield _sse({"status": {"index_state": "indexing", "last_synced_at": status["last_synced_at"]}})
                        await sync.sync(sess, pid, sess.access_class)
                        status = await _status(pid, sess.access_class)
                        if conv and not created_here:
                            changed, _ = await _chart_changed(sess, conv)
                            if changed:
                                yield _sse({"conversation": {"conversation_id": conv["conversation_id"],
                                                             "title": conv["title"], "omitted_history_count": omitted,
                                                             "chart_changed": True, "last_message_at": last_msg_at}})
                    elif state == "stale":
                        sync.start_background_resync(sess, pid, sess.access_class)
                        yield _sse({"status": {"index_state": "stale_refreshing",
                                               "last_synced_at": status["last_synced_at"]}})
                    snapshot, snap_hash, data_as_of = status["snapshot"], status["snapshot_hash"], status["last_synced_at"]
                    chart_findings = status["findings"] or []
                    t_r = time.perf_counter()
                    hits = await asyncio.to_thread(rag_store.hybrid_search, pid, user_text, payload.top_k, sess.access_class)
                    log.info("retrieval", extra={"latency_ms": round((time.perf_counter() - t_r) * 1000, 1)})
                    authoritative = route_query(user_text, status["structured"] or {})
                    no_records = bool(snapshot) and snapshot.endswith("No clinical records found for this patient.") and not hits
                    provenance["index_synced_at"] = data_as_of
                elif include:
                    ctx = await sync.fetch_context(sess, pid)
                    snapshot, snap_hash = ctx["snapshot"], ctx["snapshot_hash"]
                    data_as_of = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    no_records = ctx["no_records"]
                    from pipeline import build_structured, compute_findings
                    chart_findings = compute_findings(ctx["bundle"])
                    authoritative = route_query(user_text, build_structured(ctx["bundle"]))
                    provenance["index_synced_at"] = None

                if include:
                    sources = [{"chunk_id": h["chunk_id"], "resource_type": h["resource_type"],
                                "resource_ids": h["resource_ids"], "effective_date": h["effective_date"],
                                "title": h["title"], "score": h["score"]} for h in hits]
                    yield _sse({"sources": sources})
                    if chart_findings:
                        findings = chart_findings
                        yield _sse({"findings": findings})

                system_prompt = build_system_prompt(patient_label, snapshot, authoritative, chart_findings, hits,
                                                    data_as_of, include, no_records)
                llm_messages = [{"role": "system", "content": system_prompt}, *window,
                                {"role": "user", "content": user_text}]
                provenance.update({
                    "model_id": s.llm_model, "temperature": payload.temperature, "prompt_version": PROMPT_VERSION,
                    "snapshot_hash": snap_hash, "retrieved_chunk_ids": [h["chunk_id"] for h in hits],
                    "access_class": sess.access_class, "app_version": APP_VERSION,
                    "embedding_model": s.fastembed_model, "chart_context": include})

                # bounded LLM queue (OPS-004)
                try:
                    async with aclosing(queue.turn()) as q_iter:
                        async for pos in q_iter:
                            yield _sse({"status": {"queue_position": pos}})
                    slot = True
                except QueueTimeout:
                    persist(False)
                    if created_here and conv:
                        yield _sse({"conversation_deleted": {"conversation_id": conv["conversation_id"]}})
                    yield _sse({"error": "Model busy; please retry", "correlation_id": correlation_id.get()})
                    return

                t_l = time.perf_counter()
                try:
                    async for delta in backend.stream(llm_messages, payload.temperature):
                        content_parts.append(delta)
                        yield _sse({"delta": delta})
                except Exception as exc:
                    log.error("llm_error", extra={"exc_type": type(exc).__name__})
                    persist(True)
                    if created_here and not "".join(content_parts).strip() and conv:
                        yield _sse({"conversation_deleted": {"conversation_id": conv["conversation_id"]}})
                    yield _sse({"error": "The language model failed to respond", "correlation_id": correlation_id.get()})
                    return
                log.info("llm", extra={"latency_ms": round((time.perf_counter() - t_l) * 1000, 1)})

                answer = "".join(content_parts)
                if include and answer.strip():
                    ctx_text = "\n".join([snapshot or "", *(h["text"] for h in hits),
                                          *(a["line"] for a in authoritative),
                                          *(f"{f['name']} {f['value']} {f['range']} {f['date']}" for f in chart_findings)])
                    check = verify_answer(answer, ctx_text)
                    if check["unmatched"]:
                        verification = check
                        yield _sse({"verification": check})
                provenance["llm_runtime_model"] = s.llm_model
                message_id = persist(False)
                yield _sse({"done": True, "message_id": message_id, "ai_disclaimer": True})
            except asyncio.CancelledError:
                persist(True)  # client disconnected: keep the partial answer, marked aborted
                raise
            except GeneratorExit:
                persist(True)
                raise
            except PatientNotFound:
                persist(False)
                if created_here and conv:
                    yield _sse({"conversation_deleted": {"conversation_id": conv["conversation_id"]}})
                yield _sse({"error": "Patient not found", "correlation_id": correlation_id.get()})
            except (UpstreamError, HTTPException):
                persist(False)
                if created_here and conv:
                    yield _sse({"conversation_deleted": {"conversation_id": conv["conversation_id"]}})
                yield _sse({"error": "OpenEMR is unavailable or access was denied", "correlation_id": correlation_id.get()})
            except Exception as exc:
                log.error("chat_error", extra={"exc_type": type(exc).__name__})
                persist(True)
                if created_here and not "".join(content_parts).strip() and conv:
                    yield _sse({"conversation_deleted": {"conversation_id": conv["conversation_id"]}})
                yield _sse({"error": "Unexpected error", "correlation_id": correlation_id.get()})
            finally:
                if slot:
                    queue.release()
                if created_here and not persisted and conv:
                    store.delete_conversation(conv["conversation_id"])

        return StreamingResponse(event_stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # CDS Hooks routes are intentionally NOT mounted (SRS-MVP-CDS-001): /cds-services* -> 404.
    return app
