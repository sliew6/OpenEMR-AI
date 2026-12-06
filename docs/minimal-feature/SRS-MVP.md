# MVP Software Requirements Specification: OpenEMR Local AI Chart Assistant

| | |
|---|---|
| Document ID | SRS-MVP-OEAI-001 |
| Version | 0.2 (MVP, revised after practicality review) |
| Date | 2026-11-30 |
| Parent document | [PRD-MVP.md](PRD-MVP.md) (`PRD-MVP-OEAI-001`) |
| Related documents | [SRS.md](SRS.md) (`SRS-OEAI-001`), [SRS-SEC.md](SRS-SEC.md) (`SRS-SEC-OEAI-001`), [RMP-MVP.md](RMP-MVP.md) (`RMP-MVP-OEAI-001`) |
| Baseline reviewed | `src/cds-service` (`main.py`, `fhir_ingest.py`, `rag_store.py`, `static/index.html`) |

---

## 1. Purpose, Scope & Conventions

This SRS defines the software architecture, interfaces, data schemas, functional behavior, and minimal security controls required to build the clinic-deployable MVP defined in [PRD-MVP.md](PRD-MVP.md).

### Conventions
- **"Shall"** indicates a mandatory MVP requirement (`SRS-MVP-<AREA>-<nnn>`).
- **Verif.:** `T` = automated test, `I` = code/config inspection, `A` = analysis, `D` = demonstration.
- **Base.:** status against the current `src/cds-service` baseline (`E` = existing, `P` = partial, `G` = gap).
- **Seam:** architectural foundation (`A1`–`A7` from [PRD-MVP.md](PRD-MVP.md) §2) preserved for additive v1.1/v2 extensions without rewrites.
- **Scope inheritance:** an SRS item has the MVP scope of its parent in [PRD-MVP.md](PRD-MVP.md); items whose parents are all `MVP-Should` are listed in §6.1 and may be cut from v1.0 without re-planning.
- **Risk controls:** which items are risk controls for which hazard is recorded in [RMP-MVP.md](RMP-MVP.md) §7 and mirrored in §6.2. Every such item needs verification evidence before release (`SRS-MVP-RSK-004`).

---

## 2. Target MVP Architecture & Module Layout

```
Browser UI (index.html + app.js + styles.css) ──► Auth / Session Middleware (UserContext)
(CDS Hooks: not mounted in MVP)  ────────────────► FastAPI Service (main.py)
                                                      ├──► Config & Startup Validator (config.py)
                                                      ├──► Durable App Store (app_store.py → app.db)
                                                      │       [conversations, messages, audit_events, problem_reports]
                                                      ├──► Inference Queue & Chat Pipeline (pipeline.py)
                                                      │       [QueryRouter → FindingsProvider → PromptBuilder → PostProcessor]
                                                      ├──► FHIR Sync Service (fhir_ingest.py + per-patient Lock)
                                                      │       └──► OpenEMR FHIR R4 + OAuth2 (CA-verified TLS)
                                                      ├──► Per-Patient RAG Store (rag_store.py → patients/<id>.<access_class>.db)
                                                      │       └──► Local fastembed (offline cache)
                                                      └──► Local LLM Runtime (LM Studio / OpenAI-compatible; loopback or allowlisted private host)
```

### Target Module Responsibilities (`src/cds-service/`)
| File | Responsibility | Seam |
|---|---|---|
| `config.py` | Typed settings, startup fail-fast validation (rejects defaults, wildcard CORS, wildcard/write scopes, insecure prod TLS, plain-HTTP LLM endpoints outside the allowlist, `CDS_ENABLED=true`). | `A6` |
| `auth.py` | OIDC / SMART on FHIR Auth Code + PKCE session management with a server-side delegated-token store, `UserContext` dependency, role enforcement, per-patient access check. | `A2` |
| `app_store.py` | Durable SQLite (`app.db`) persistence for `conversations`, `messages`, lightweight provenance, `problem_reports`, and append-only `audit_events`. | `A1` |
| `pipeline.py` | Bounded LLM inference semaphore/queue, `QueryRouter`, `FindingsProvider`, `PromptBuilder`, `PostProcessor` (flag-only numeric/date verification), typed SSE emitter. | `A3`, `A4`, `A5` |
| `fhir_ingest.py` | Paginated FHIR fetch, `entered-in-error` filter, attachment extraction with size/page/time bounds, snapshot & chunk builders. | `A3`, `A5` |
| `rag_store.py` | Isolated `data/rag/patients/<patient_id>.<access_class>.db` SQLite + `FTS5` + `fastembed` (`BAAI/bge-small-en-v1.5`) with per-patient lock. | `A1`, `A5` |
| `static/` | CSP-compliant `index.html`, `app.js`, `styles.css` (no inline `<script>`, `<style>`, `style` attributes, or event-handler attributes). | `A6` |
| `Containerfile` | Reproducible non-root container image with pinned Python deps (`requirements.lock`) and pre-cached `fastembed` model. | `A6` |

### SOUP Register (IEC 62304 §5.3.3, §8.1.2)

The register is kept in the repository as `soup.yaml` and checked in CI (`SRS-MVP-RSK-003`). Versions and digests come from `requirements.lock` and the container image; failure modes and the evaluation approach are in [RMP-MVP.md](RMP-MVP.md) §9.

| Item | Role in the product | Version / digest | Last anomaly review |
|---|---|---|---|
| FastAPI, Uvicorn, Pydantic | HTTP service, validation, SSE | pinned in `requirements.lock` | [TBD] |
| httpx | OpenEMR FHIR/OAuth client | pinned | [TBD] |
| OIDC client library | Login and token validation | [TBD: library choice] | [TBD] |
| `openai` Python client | Calls the local OpenAI-compatible endpoint only | pinned | [TBD] |
| pypdf | PDF attachment text extraction | pinned | [TBD] |
| numpy | Embedding math | pinned | [TBD] |
| fastembed + `BAAI/bge-small-en-v1.5` | Local embeddings (offline cache) | package pinned; model file digest recorded | [TBD] |
| SQLite (incl. FTS5) | `app.db` and per-patient indexes | version of the base image | [TBD] |
| LM Studio runtime + configured LLM (default `gemma-3-4b`) | Local inference | runtime version; model identifier reported by the runtime | [TBD] |
| OpenEMR (external system) | Source of FHIR data and OAuth | target version recorded at deployment | [TBD] |
| Container base image | Runtime environment | pinned digest | [TBD] |

---

## 3. Functional Requirements

### 3.1 Patient Selection & Context (`PAT`)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-PAT-001** | `GET /api/patients` shall accept optional `q` (name filter) and `count` (`1..100`, default `20`) and return patient cards (`id`, `name`, `gender`, `birthDate`, `mrn`) from OpenEMR FHIR `Patient` search. | `MVP-PAT-01` | T | E |
| **SRS-MVP-PAT-002** | If OpenEMR returns a non-200 status or network error on patient search, the service shall return an error identifying OpenEMR as failing (without leaking raw upstream bodies) and shall not return a partial list. | `MVP-PAT-01` | T | P |
| **SRS-MVP-PAT-003** | `GET /api/patients/{patient_id}/summary` shall return the patient card, resource counts, active snapshot/summary, and RAG index metadata (`indexed`, `chunk_count`, `last_synced_at`, `stale`, `warnings`); it shall return `404` when the patient does not exist. | `MVP-PAT-02`, `MVP-DAT-03` | T | P |
| **SRS-MVP-PAT-004** | `POST /api/chat` shall accept `include_chart_context` (`bool`) and `use_rag` (`bool`); when `include_chart_context` is `false`, zero patient-derived data shall enter the model prompt or `sources` event. | `MVP-PAT-03` | T | E |
| **SRS-MVP-PAT-005** | The UI shall display the selected patient's `name`, `birthDate`, and `mrn` persistently in the chat header whenever a patient is active, and shall clear the active message thread view immediately when switching patients. | `MVP-PAT-01` | D | P |

### 3.2 Chart Assistant & SSE Contract (`CHT`)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-CHT-001** | `POST /api/chat` shall accept `patient_id` (optional), `conversation_id` (optional), `messages` (or latest user message when resuming `conversation_id`), `temperature` (`0.0..1.5`, default `0.2`), `include_chart_context`, and `use_rag` (`top_k` `1..15`), and stream SSE events conforming to §5.2 (`conversation`, `status`, `sources`, `findings`, `delta`, `verification`, `done`, `error`). | `MVP-CHT-01`, `MVP-CHT-02` | T | P |
| **SRS-MVP-CHT-002** | `PromptBuilder` shall place chart data inside explicit `<chart_context>` delimiters, instruct the model to treat chart text strictly as untrusted data, cite exact values/units/dates/sources, and state absence only as "not found in the retrieved records" (never as "the patient has no …"). | `MVP-CHT-01`, `MVP-SEC-06` | I, T | P |
| **SRS-MVP-CHT-003** | When both the active snapshot and retrieval return zero clinical records for a patient, the prompt and UI state shall explicitly indicate that no chart records were found. | `MVP-CHT-01` | T | P |
| **SRS-MVP-CHT-004** | The UI shall provide one-click prompt chips (chart summary; recorded abnormal results and flags; active medications and recent changes; handoff brief — all descriptive, none asking the model for interaction, care-gap, diagnostic, or treatment judgments), deterministic temperature presets (`<= 0.2` default), and a Stop control; on HTTP client disconnect, the backend shall cancel the upstream LLM stream. | `MVP-CHT-02`, `MVP-CHT-05` | T, D | P |
| **SRS-MVP-CHT-005** | The `sources` SSE event shall include for every retrieved chunk: `chunk_id`, `resource_type`, `resource_ids` (full list), `effective_date`, `title`, and `score`, and the UI shall display them alongside the assistant response. | `MVP-CHT-03` | T, D | P |
| **SRS-MVP-CHT-006** | Every assistant message rendered in the UI and every persisted assistant message payload shall carry an explicit **AI-generated — clinician review required** indicator/badge. | `MVP-CHT-04` | I, D | G |
| **SRS-MVP-CHT-007** | The system prompt shall limit the assistant to retrieving, summarizing, and citing what is recorded in the selected patient's chart. It shall instruct the model to decline requests for diagnosis, treatment or dosing recommendations, drug-interaction or care-gap assessment, and triage urgency, replying that these are outside the assistant's scope and must be assessed by the clinician with approved clinical references. The UI shall show a persistent scope notice, and the evaluation fixtures of `SRS-MVP-REL-002` shall include out-of-scope requests. | `MVP-CHT-05` | T, I | G |

### 3.3 Data Coverage, Freshness & Routing (`DAT`)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-DAT-001** | `fhir_ingest.py` shall paginate (`Bundle.link[relation="next"]` up to configurable `FHIR_MAX_PAGES`, default `10`) across `Condition`, `Observation`, `MedicationRequest`, and scope-enabled `AllergyIntolerance`, `Encounter`, `Procedure`, `DiagnosticReport`, `DocumentReference`; hitting `FHIR_MAX_PAGES` shall emit a truncation warning rather than failing silently. | `MVP-DAT-01` | T | P |
| **SRS-MVP-DAT-002** | Text extraction from inline base64 and `Binary`-linked PDF, HTML, and `text/*` attachments shall enforce configurable `MAX_ATTACHMENT_BYTES`, `MAX_PDF_PAGES`, and `ATTACHMENT_PARSE_TIMEOUT_SEC`; per-attachment failures shall be recorded in `warnings` without aborting sync. | `MVP-DAT-01`, `MVP-SEC-06` | T | P |
| **SRS-MVP-DAT-003** | All sync warnings (missing optional scopes, HTTP query errors, page truncation, attachment extraction failures) shall be returned by `POST /api/patients/{id}/sync`, stored in `patients/<id>.db` `meta`, returned by `/summary` and `/rag`, and displayed visibly in the UI. Only the "optional scope not enabled" notices may be suppressed, by the operator setting `SHOW_OPTIONAL_SCOPE_WARNINGS=false` (default `true`); truncation, query-error and attachment warnings are never suppressed. | `MVP-DAT-01` | T, D | P |
| **SRS-MVP-DAT-004** | Resources whose `status` or `clinicalStatus` or `verificationStatus` is `entered-in-error` shall be excluded from snapshots, chunks, and prompts; `inactive`, `resolved`, `stopped`, and `entered-in-error`-excluded semantics shall be preserved, and every observation/medication line shall include its effective/authored date when available. | `MVP-DAT-02` | T | P |
| **SRS-MVP-DAT-005** | Structured batch chunks (`_batch_structured_chunks`) shall never split a single FHIR resource across chunks and shall persist `resource_ids_json` containing the ID of every resource included in the batch. | `MVP-CHT-03`, `MVP-DAT-01` | T | P |
| **SRS-MVP-DAT-006** | `rag_store` shall record `last_synced_at` per (patient, access class) index; `/summary`, `/rag`, and the UI shall mark an index stale when its age exceeds `RAG_STALE_SECONDS` (default `900`) and shall show "data as of <time>". When `POST /api/chat` runs with `use_rag=true`: (a) if no index exists, or its age exceeds `RAG_HARD_STALE_SECONDS` (default `14400`), the request shall wait for a sync under the per-patient lock, emitting `status.index_state="indexing"`; (b) if the index is stale but below the hard ceiling, the answer shall be generated immediately from the existing index (emitting `status.index_state="stale_refreshing"` with `last_synced_at`) while one background re-sync runs under the same lock; (c) no further background re-sync shall start within `RAG_SYNC_MIN_INTERVAL_SECONDS` (default `60`) of the previous one; (d) the `index_synced_at` actually used shall be stored in the message provenance. | `MVP-DAT-03` | T | P |
| **SRS-MVP-DAT-007** | `QueryRouter` (`pipeline.py`) shall inspect the latest user query before retrieval: for structured lookup intents (e.g., latest lab/vital/med/allergy), it shall fetch/prioritize current structured FHIR entries (via `Observation?patient=...&_sort=-date` or snapshot) and inject them labeled as authoritative alongside RAG chunks. | `MVP-DAT-04` | T | G |

### 3.4 Persistent Conversations & Audit (`HIS`) — *Required in MVP*

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-HIS-001** | `app_store.py` shall maintain a durable SQLite database (`app.db`, separate from `data/rag/patients/`) storing `conversations` and `messages` keyed by `(patient_id, user_id)` with UTC timestamps and optional `encounter_id`. | `MVP-HIS-01` | T | G |
| **SRS-MVP-HIS-002** | The service shall expose conversation management endpoints (`GET /api/patients/{patient_id}/conversations`, `GET /api/conversations/{conversation_id}`, `DELETE /api/conversations/{conversation_id}` [Admin only], `GET /api/conversations/{conversation_id}/export`), and the UI shall allow listing, resuming, and starting new threads for the active patient across page refreshes. Selecting a patient shall automatically resume that user's most recent conversation for the patient, with a visible notice; a new thread shall start only on explicit user action. | `MVP-HIS-01`, `MVP-HIS-04` | T, D | G |
| **SRS-MVP-HIS-003** | When `POST /api/chat` runs with `conversation_id` (or creates a new conversation when omitted for an authenticated user), both the user message and completed assistant message shall be persisted atomically in `app.db`; partial/aborted streams shall either save partial text marked `aborted=true` or not corrupt sequence ordering. | `MVP-HIS-01` | T | G |
| **SRS-MVP-HIS-004** | When resuming a conversation whose stored message history exceeds `MAX_CONTEXT_HISTORY_MESSAGES` / token budget, `PromptBuilder` shall pass the most recent window that fits and emit a UI-visible notice (in the `conversation` SSE event) stating how many earlier turns were omitted from model context. | `MVP-HIS-02` | T | G |
| **SRS-MVP-HIS-005** | For every assistant message, `app.db` shall store lightweight provenance JSON (`model_id`, `temperature`, `prompt_version`, `snapshot_hash`, `retrieved_chunk_ids`, `index_synced_at`, `access_class`, `app_version`) and optional `sources_json` / `findings_json` / `verification_json`. | `MVP-HIS-03` | T, I | G |
| **SRS-MVP-HIS-006** | `app_store.py` shall record an append-only `audit_events` row (`event_id`, `timestamp`, `user_id`, `patient_id`, `action`, `outcome`, `detail_json` without PHI) for `login`, `logout`, `auth_failed`, `patient_search`, `patient_view`, `rag_sync`, `rag_delete`, `chat_query`, `conversation_export`, `conversation_delete`, and `problem_report`. | `MVP-HIS-05`, `MVP-SEC-01` | T | G |
| **SRS-MVP-HIS-007** | When a conversation is reopened or continued, the service shall compare the `snapshot_hash` in the provenance of its last assistant message with the hash of the current snapshot and return `chart_changed` (`true`/`false`) and `last_message_at` in the `conversation` event and in `GET /api/conversations/{id}`. The UI shall show every message's timestamp and, when `chart_changed` is true, a banner stating that chart data changed since the conversation's last message and earlier answers may be out of date. Earlier assistant answers shall never be presented as current. | `MVP-HIS-06` | T | G |

### 3.5 Clinical Reliability (`REL`) & CDS Hooks (`CDS`)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-REL-001** | `FindingsProvider` (`pipeline.py`) shall evaluate FHIR `Observation.interpretation` codes (`H`, `HH`, `L`, `LL`, `A`, `AA`, `POS`, `CRIT`) and numeric `Observation.valueQuantity` against `Observation.referenceRange` (`low`/`high`) when present in FHIR data, outputting deterministic findings (`resource_id`, `code`, `value`, `range`, `flag`) emitted in the `findings` SSE event and passed to `PromptBuilder`. When the units of a value and its range differ or are missing, no numeric comparison shall be made and the finding shall be marked `not_evaluated`. | `MVP-REL-01` | T | G |
| **SRS-MVP-REL-002** | `MODEL_ID`, `FASTEMBED_MODEL`, `PROMPT_VERSION`, and `APP_VERSION` shall be explicitly versioned constants/config; an automated `pytest` suite covering RAG isolation, `entered-in-error` exclusion, auth checks, access-class isolation, `FindingsProvider` (including unit-mismatch cases), numeric verification, and SSE streaming shall pass on every change. A fixture-based evaluation of model-dependent behavior (groundedness, scope-boundary refusal, prompt-injection resistance) shall run on every change to `MODEL_ID`, `PROMPT_VERSION`, or `FASTEMBED_MODEL` against the thresholds in [RMP-MVP.md](RMP-MVP.md) §6, and a failing evaluation shall block release. | `MVP-REL-02` | T, I | P |
| **SRS-MVP-REL-003** | `PostProcessor` shall, after generation, extract numeric values (with units) and dates from the assistant text and check each against the supplied context (snapshot, retrieved chunks, structured lookups, findings) after normalizing units and date formats. Values or dates not found shall be emitted in a `verification` SSE event (`{"unmatched": [{"text": "...", "kind": "value|date"}]}`), stored in `messages.verification_json`, and highlighted in the UI as "not found in chart context". The check is flag-only: it shall not block, alter, or delay the streamed text, and the UI shall not present unflagged text as verified. | `MVP-REL-03` | T | G |
| **SRS-MVP-CDS-001** | The CDS Hooks routes (`/cds-services` and `/cds-services/*`) shall not be mounted unless `CDS_ENABLED=true`, which defaults to `false`. In the MVP build, `CDS_ENABLED=true` shall make startup fail with a message that the CDS Hooks service is unavailable until JWT verification, prefetch validation, and card precomputation are implemented (§7); while disabled, requests to those paths shall return `404`. | `MVP-CDS-01` | T | G |
### 3.6 Operations & Concurrency (`OPS`)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-OPS-001** | `GET /health/live` (unauthenticated) shall return only `{"status": "ok"}`. `GET /api/health` (authenticated) shall report OpenEMR, LLM (including matched model), `fastembed` cache readiness, `app.db` status, `APP_VERSION`, and `PROMPT_VERSION`. | `MVP-OPS-01` | T | P |
| **SRS-MVP-OPS-002** | The service shall emit structured JSON logs with a `correlation_id` per request, endpoint latency, LLM latency, and retrieval latency, with zero PHI or secrets in logs at `INFO` or above. | `MVP-OPS-01`, `MVP-SEC-05` | I, T | G |
| **SRS-MVP-OPS-003** | `SyncService` shall maintain an `asyncio.Lock` keyed by `patient_id` so concurrent syncs for the same patient serialize cleanly; `rag_store` shall use SQLite WAL mode with atomic per-patient transactions so concurrent chats never observe half-written chunk sets. | `MVP-OPS-02` | T | G |
| **SRS-MVP-OPS-004** | All LM Studio calls shall acquire a bounded `asyncio.Semaphore` (`MAX_CONCURRENT_LLM`, default `1`) with `LLM_QUEUE_TIMEOUT_SECONDS` (default `90`); while a request waits, `/api/chat` shall emit `status` events carrying `queue_position`, and on timeout it shall emit an `error` SSE event (`"Model busy; please retry"`). The defaults shall be confirmed against measured generation latency on the reference hardware before release. | `MVP-OPS-02` | T | G |
| **SRS-MVP-OPS-005** | At startup, `config.py` shall validate required settings, verify `FASTEMBED_CACHE_DIR` contains the local embedding model (setting `HF_HUB_OFFLINE=1` / no runtime downloads in production mode), verify `app.db` migrations succeed, and fail fast if invalid. | `MVP-OPS-03` | T | G |
| **SRS-MVP-OPS-006** | The service shall include a `Containerfile` running as a non-root user with pinned dependencies (`requirements.lock`) and pre-cached `fastembed` weights, runnable on `openemr-net` in `wslc` or Docker. | `MVP-OPS-03` | I, D | G |

### 3.7 Risk-Management Support & Release Control (`RSK`) — *Required in MVP*

These are the software-level items behind `MVP-RSK-01`–`MVP-RSK-07`; the process work products are in [RMP-MVP.md](RMP-MVP.md).

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-RSK-001** | The service shall provide a problem-report control on every assistant message (`POST /api/messages/{message_id}/report`) accepting a category (`incorrect_value`, `wrong_patient`, `out_of_scope_advice`, `missing_data`, `other`) and an optional comment (at most `PROBLEM_COMMENT_MAX_CHARS`, default `500`). It shall store the report in `problem_reports` linked to the message and its provenance, record a `problem_report` audit event, and expose reports to `Admin` through `GET /api/admin/problem-reports`. Comments shall be treated as PHI (same storage protection; never logged above `DEBUG`). | `MVP-RSK-07` | T, D | G |
| **SRS-MVP-RSK-002** | Every release shall carry an `APP_VERSION` tied to a configuration baseline: source revision, `requirements.lock` digest, container image digest, `PROMPT_VERSION`, `FASTEMBED_MODEL` with its file digest, and the LLM identifier reported by the runtime. `/api/health` shall report these values, and each stored assistant message shall record those that apply to it (`SRS-MVP-HIS-005`). | `MVP-RSK-05` | T, I | G |
| **SRS-MVP-RSK-003** | A SOUP register (`soup.yaml`) shall list every dependency in `requirements.lock`, the container base image, the embedding model, and the configured LLM, each with name, version or digest, intended use, and date of last anomaly review. CI shall fail when a locked dependency has no register entry or its review is older than [TBD] days. | `MVP-RSK-06` | I, T | G |
| **SRS-MVP-RSK-004** | CI shall generate a traceability report (requirement ID → verification record → latest result, and hazard ID → risk-control requirement → verification result) and shall block a release build unless: every SRS-MVP item has a passing verification record for its Verif. method (test result, inspection, analysis, or demonstration record); the evaluation fixtures meet the thresholds in RMP-MVP §6; the SOUP register check passes; and RMP-MVP §7 shows no risk control without verification evidence. | `MVP-RSK-02`, `MVP-RSK-04`, `MVP-RSK-05` | T, I | G |

---

## 4. Minimal Necessary Security Requirements (`SEC`)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| **SRS-MVP-SEC-001** | Every `/api/*` endpoint and static chat UI entry (except `/health/live`, `/auth/*`, and public login assets) shall require a valid authenticated session; unauthenticated `/api/*` requests shall receive HTTP `401`. | `MVP-SEC-01` | T | G |
| **SRS-MVP-SEC-002** | User authentication (`auth.py`) shall implement OpenID Connect / SMART on FHIR Authorization Code flow with PKCE against the configured clinic identity provider (or OpenEMR OAuth2), validating JWT signature (JWKS), `iss`, `aud`, and `exp`, and enforcing configurable `SESSION_IDLE_MINUTES` and `SESSION_ABSOLUTE_HOURS`. Delegated access and refresh tokens shall be held only in the server-side session store and never sent to the browser; session lifetimes shall not exceed the delegated token's refreshable lifetime, and a session whose token can no longer be refreshed shall end and require re-login. | `MVP-SEC-01` | T | G |
| **SRS-MVP-SEC-003** | `auth.py` shall enforce role-based access (`Clinician`, `Support`, `Admin`) via a route-role map; `DELETE /api/patients/{id}/rag`, `DELETE /api/conversations/{id}`, and `GET /api/admin/audit` shall require `Admin`. | `MVP-SEC-02` | T | G |
| **SRS-MVP-SEC-004** | Every patient-scoped endpoint (`/api/patients/{id}/*`, `/api/chat`, `/api/conversations/{id}*`) shall make its FHIR calls with the requesting user's delegated OpenEMR token and shall, before reading `app.db` or any `patients/` index for `patient_id`, verify the user's access with a FHIR `Patient` read using that token (result cached at most `AUTHZ_CACHE_SECONDS`, default `60`). Denial, or inability to verify, shall return `403` or `503` with no patient-derived data. No service-account or shared-token FHIR access shall exist in the MVP. | `MVP-SEC-02`, `MVP-SEC-08` | T | G |
| **SRS-MVP-SEC-005** | The OAuth2 `password` grant with a shared `admin`/`pass` account shall be removed (no shared-account or service-token FHIR access exists in the MVP); `config.py` shall refuse to start if default/placeholder credentials (`admin`, `pass`, `YOUR_ID`, `YOUR_SECRET`) or wildcard/write scopes (`user/*.*`, `system/*.*`, `*.write`) are present. | `MVP-SEC-03` | T, I | G |
| **SRS-MVP-SEC-006** | Secrets shall be injected via environment variables or secret files at runtime; only `.env.example` (no real secrets) may exist in source control, and operational scripts (`notes-commands.ps1`) shall not contain credentials or TLS-bypass snippets. | `MVP-SEC-03` | I | G |
| **SRS-MVP-SEC-007** | Outbound `httpx` clients to OpenEMR shall verify TLS certificates against the system trust store or `OPENEMR_CA_BUNDLE`; `verify=False` shall be removed from production builds (permitted only if `APP_ENV=dev` AND `DEV_INSECURE_TLS=true`, logged as a startup warning). A plain-HTTP LLM endpoint shall be accepted at startup only if its host is loopback or is listed in `LLM_ALLOWED_PLAINTEXT_HOSTS` and resolves to a loopback or private address (so a containerized service can reach LM Studio on its host); any other plain-HTTP LLM endpoint shall be rejected, and each allowlisted host shall be logged at startup. The deployment guide shall state that the LLM port must not be published beyond the host or private network. | `MVP-SEC-04` | T, I | G |
| **SRS-MVP-SEC-008** | CORS `allow_origins` shall require an explicit origin list (`CORS_ORIGINS`); `*` shall be rejected at startup. HTTP responses and error payloads shall never expose raw OpenEMR/OAuth/LLM response bodies or stack traces. | `MVP-SEC-04`, `MVP-SEC-05` | T | G |
| **SRS-MVP-SEC-009** | `delete_patient_index()` shall remove every `<patient_id>.<access_class>.db` and its `-wal` and `-shm` files; deployment documentation shall require OS full-disk encryption (BitLocker/LUKS) and restricted service-account ACLs for `data/` (`app.db` + `patients/`). | `MVP-SEC-05` | T, I | P |
| **SRS-MVP-SEC-010** | `patient_id` path/body parameters shall match `^[A-Za-z0-9.-]{1,64}$` (HTTP `400` otherwise) and be URL-encoded via `httpx.URL` when constructing FHIR requests. | `MVP-SEC-06` | T | P |
| **SRS-MVP-SEC-011** | `Binary` attachment URLs in `DocumentReference` / `DiagnosticReport` shall be parsed with `urllib.parse.urlsplit` and followed **only** if scheme, netloc, and base path match `OPENEMR_BASE_URL` on a segment boundary (`follow_redirects=False`). | `MVP-SEC-06` | T | P |
| **SRS-MVP-SEC-012** | The LLM integration shall have zero tool/function calling, zero network/file access, and zero OpenEMR write scopes; `app.js` shall escape all HTML before rendering and disallow clickable external links/images from model output. | `MVP-SEC-06` | T, I | P |
| **SRS-MVP-SEC-013** | All JS and CSS shall be moved out of `index.html` into `static/app.js` and `static/styles.css`; inline `style` attributes (in markup and in JS template strings) and inline event-handler attributes shall be replaced by CSS classes and `addEventListener` calls, and a headless-browser test shall show zero CSP violations; responses shall include `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer`. Session cookies shall be `HttpOnly`, `Secure`, `SameSite=Lax`, with CSRF validation on `POST`/`DELETE`, and logout/timeout shall clear UI DOM & JS state. | `MVP-SEC-06` | T, I | G |
| **SRS-MVP-SEC-014** | All `/api/*` routes shall enforce configurable per-user and per-source rate limits (`429`), and whenever an authentication or authorization check cannot be completed (identity provider, JWKS, or OpenEMR unreachable) the request shall be denied. | `MVP-SEC-07` | T | G |
| **SRS-MVP-SEC-015** | The RAG store shall partition indexes by `access_class` (`patients/<patient_id>.<access_class>.db`), where `access_class` comes from the user's role through the deployment mapping `ACCESS_CLASS_MAP` (default: every chart role maps to the single class `default`). A request shall read, build, or refresh only the index of its own access class, and a sync under one class shall never populate another. The deployment guide shall state the assumption that roles sharing a class have identical OpenEMR read access to every indexed resource type, and an acceptance test with two users of differing OpenEMR access shall show no cross-class data in `/summary`, retrieval, `sources`, or prompts. | `MVP-SEC-08` | T, I | G |

---

## 5. Data Schemas & Interface Contracts

### 5.1 Durable Application Store (`app.db` — Seam `A1`)

```sql
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    patient_id      TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    title           TEXT NOT NULL,
    encounter_id    TEXT,                       -- reserved for PR-032 / encounter scoping
    last_snapshot_hash TEXT,                    -- snapshot hash of last assistant message (SRS-MVP-HIS-007); full chart-diff reserved for PR-032
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_patient_user
    ON conversations (patient_id, user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    message_id      TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT NOT NULL,
    aborted         INTEGER NOT NULL DEFAULT 0,
    sources_json    TEXT,                       -- JSON array of retrieved chunk metadata
    findings_json   TEXT,                       -- JSON array from FindingsProvider (A3)
    verification_json TEXT,                     -- PostProcessor numeric/date check (SRS-MVP-REL-003)
    provenance_json TEXT,                       -- model_id, prompt_version, snapshot_hash, chunk_ids, index_synced_at, access_class, app_version
    created_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_msg_conv_seq
    ON messages (conversation_id, seq);

CREATE TABLE IF NOT EXISTS audit_events (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT NOT NULL UNIQUE,
    timestamp       TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    patient_id      TEXT,
    action          TEXT NOT NULL,
    outcome         TEXT NOT NULL CHECK (outcome IN ('success', 'denied', 'error')),
    detail_json     TEXT,                       -- non-PHI operational metadata only
    prev_hash       TEXT,                       -- reserved (NULL in MVP) for SRS-HIS-007 hash chain
    row_hash        TEXT                        -- reserved (NULL in MVP) for SRS-HIS-007 hash chain
);
CREATE INDEX IF NOT EXISTS idx_audit_time
    ON audit_events (timestamp DESC);

CREATE TABLE IF NOT EXISTS problem_reports (
    report_id       TEXT PRIMARY KEY,
    message_id      TEXT NOT NULL REFERENCES messages(message_id),
    user_id         TEXT NOT NULL,
    category        TEXT NOT NULL CHECK (category IN ('incorrect_value', 'wrong_patient', 'out_of_scope_advice', 'missing_data', 'other')),
    comment         TEXT,                       -- treated as PHI; length-capped
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'triaged', 'closed')),
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_problem_status
    ON problem_reports (status, created_at DESC);
```

### 5.2 Typed SSE Stream Contract (`POST /api/chat` — Seam `A4`)

Every SSE frame is `data: <JSON>\n\n` emitted in order:
1. `{"conversation": {"conversation_id": "...", "title": "...", "omitted_history_count": 0, "chart_changed": false, "last_message_at": "..."}}`
2. `{"status": {"index_state": "fresh|stale_refreshing|indexing", "last_synced_at": "...", "queue_position": 0}}` *(sent when the index is not `fresh`, and again while the request waits in the LLM queue)*
3. `{"sources": [{"chunk_id": "...", "resource_type": "...", "resource_ids": ["..."], "effective_date": "...", "title": "...", "score": 0.032}]}` *(omitted if `include_chart_context=false`)*
4. `{"findings": [{"resource_id": "...", "code": "...", "value": "...", "range": "...", "flag": "H"}]}` *(omitted if none)*
5. Zero or more `{"delta": "<token>"}` frames
6. `{"verification": {"unmatched": [{"text": "...", "kind": "value|date"}]}}` *(omitted if every value and date was found in the chart context)*
7. Terminal frame: `{"done": true, "message_id": "...", "ai_disclaimer": true}` **or** `{"error": "<safe message>", "correlation_id": "..."}`

### 5.3 HTTP Endpoints Summary

| Endpoint | Auth / Role | Purpose |
|---|---|---|
| `GET /health/live` | Public | Minimal container liveness probe (`{"status": "ok"}`). |
| `GET /auth/login`, `/auth/callback`, `/auth/logout` | Public / Session | OIDC / SMART PKCE login, callback, session teardown. |
| `GET /api/me` | Authenticated | Current `user_id`, display name, role. |
| `GET /api/health` | Authenticated | OpenEMR, LLM, `fastembed`, `app.db` status and versions. |
| `GET /api/patients`, `GET /api/patients/{id}/summary` | Authenticated + Patient Authz | Search patients; view snapshot, counts, RAG staleness, warnings. |
| `POST /api/patients/{id}/sync`, `GET /api/patients/{id}/rag` | Authenticated + Patient Authz | Trigger/inspect per-patient SQLite RAG sync. |
| `DELETE /api/patients/{id}/rag` | `Admin` | Purge every `<patient_id>.<access_class>.db` (`-wal`/`-shm` included). |
| `GET /api/patients/{id}/conversations` | Authenticated + Patient Authz | List saved conversations for `(patient_id, user_id)`. |
| `GET /api/conversations/{cid}`, `/export` | Authenticated + Patient Authz | Load messages/provenance (with `chart_changed` flag) or export conversation JSON. |
| `DELETE /api/conversations/{cid}` | `Admin` | Delete conversation record from `app.db`. |
| `POST /api/chat` | Authenticated + Patient Authz | Run chat pipeline and persist messages in `app.db`. |
| `GET /api/admin/audit` | `Admin` | Query `audit_events` with filters (`user_id`, `patient_id`, `action`). |
| `POST /api/messages/{message_id}/report` | Authenticated + Patient Authz | File a problem report on an assistant message (`problem_reports`). |
| `GET /api/admin/problem-reports` | `Admin` | List problem reports for triage. |
| `/cds-services/*` | — | Not mounted in the MVP (`CDS_ENABLED=false`); returns `404`. |

---

## 6. Traceability Matrix (`PRD-MVP.md` → `SRS-MVP.md`)

| PRD-MVP ID | SRS-MVP Requirements |
|---|---|
| `MVP-PAT-01` | `SRS-MVP-PAT-001`, `SRS-MVP-PAT-002`, `SRS-MVP-PAT-005` |
| `MVP-PAT-02` | `SRS-MVP-PAT-003` |
| `MVP-PAT-03` | `SRS-MVP-PAT-004` |
| `MVP-CHT-01` | `SRS-MVP-CHT-001`, `SRS-MVP-CHT-002`, `SRS-MVP-CHT-003` |
| `MVP-CHT-02` | `SRS-MVP-CHT-001`, `SRS-MVP-CHT-004` |
| `MVP-CHT-03` | `SRS-MVP-CHT-005`, `SRS-MVP-DAT-005` |
| `MVP-CHT-04` | `SRS-MVP-CHT-006` |
| `MVP-CHT-05` | `SRS-MVP-CHT-004`, `SRS-MVP-CHT-007` |
| `MVP-DAT-01` | `SRS-MVP-DAT-001`, `SRS-MVP-DAT-002`, `SRS-MVP-DAT-003`, `SRS-MVP-DAT-005` |
| `MVP-DAT-02` | `SRS-MVP-DAT-004` |
| `MVP-DAT-03` | `SRS-MVP-PAT-003`, `SRS-MVP-DAT-006` |
| `MVP-DAT-04` | `SRS-MVP-DAT-007` |
| `MVP-HIS-01` | `SRS-MVP-HIS-001`, `SRS-MVP-HIS-002`, `SRS-MVP-HIS-003` |
| `MVP-HIS-02` | `SRS-MVP-HIS-004` |
| `MVP-HIS-03` | `SRS-MVP-HIS-005` |
| `MVP-HIS-04` | `SRS-MVP-HIS-002` |
| `MVP-HIS-05` | `SRS-MVP-HIS-006` |
| `MVP-HIS-06` | `SRS-MVP-HIS-007` |
| `MVP-REL-01` | `SRS-MVP-REL-001` |
| `MVP-REL-02` | `SRS-MVP-REL-002` |
| `MVP-REL-03` | `SRS-MVP-REL-003` |
| `MVP-CDS-01` | `SRS-MVP-CDS-001` |
| `MVP-OPS-01` | `SRS-MVP-OPS-001`, `SRS-MVP-OPS-002` |
| `MVP-OPS-02` | `SRS-MVP-OPS-003`, `SRS-MVP-OPS-004` |
| `MVP-OPS-03` | `SRS-MVP-OPS-005`, `SRS-MVP-OPS-006` |
| `MVP-SEC-01` | `SRS-MVP-SEC-001`, `SRS-MVP-SEC-002`, `SRS-MVP-HIS-006` |
| `MVP-SEC-02` | `SRS-MVP-SEC-003`, `SRS-MVP-SEC-004` |
| `MVP-SEC-03` | `SRS-MVP-SEC-005`, `SRS-MVP-SEC-006` |
| `MVP-SEC-04` | `SRS-MVP-SEC-007`, `SRS-MVP-SEC-008` |
| `MVP-SEC-05` | `SRS-MVP-OPS-002`, `SRS-MVP-SEC-008`, `SRS-MVP-SEC-009` |
| `MVP-SEC-06` | `SRS-MVP-CHT-002`, `SRS-MVP-DAT-002`, `SRS-MVP-SEC-010`, `SRS-MVP-SEC-011`, `SRS-MVP-SEC-012`, `SRS-MVP-SEC-013` |
| `MVP-SEC-07` | `SRS-MVP-SEC-014` |
| `MVP-SEC-08` | `SRS-MVP-SEC-004`, `SRS-MVP-SEC-015` |
| `MVP-RSK-01` | work product: `RMP-MVP.md` §2 |
| `MVP-RSK-02` | `SRS-MVP-RSK-004`; work product: `RMP-MVP.md` §3–§7 (hazard-to-control table mirrored in §6.2) |
| `MVP-RSK-03` | work product: `RMP-MVP.md` §5 |
| `MVP-RSK-04` | `SRS-MVP-RSK-004`; work product: `RMP-MVP.md` §8 |
| `MVP-RSK-05` | `SRS-MVP-RSK-002`, `SRS-MVP-RSK-004`; work product: `RMP-MVP.md` §8 |
| `MVP-RSK-06` | `SRS-MVP-RSK-003`; work product: `RMP-MVP.md` §9 |
| `MVP-RSK-07` | `SRS-MVP-RSK-001`; work product: `RMP-MVP.md` §3.5 |

### 6.1 Items whose parents are all `MVP-Should`

These may be cut from v1.0 without re-planning, **except** where they are risk controls (see §6.2): cutting one means re-entering the hazard in [RMP-MVP.md](RMP-MVP.md) §7 first.

| SRS-MVP item | Parent | Risk control for |
|---|---|---|
| `SRS-MVP-PAT-004` | `MVP-PAT-03` | — |
| `SRS-MVP-DAT-007` | `MVP-DAT-04` | `HAZ-02`, `HAZ-04` (cutting it raises both; re-assess) |
| `SRS-MVP-REL-001` | `MVP-REL-01` | `HAZ-14` (cutting it leaves only the `SRS-MVP-REL-002` fixtures; re-assess before cutting) |

### 6.2 Hazard → Risk-Control Traceability (mirror of [RMP-MVP.md](RMP-MVP.md) §7)

Generated from RMP-MVP §7; CI checks that the two agree (`SRS-MVP-RSK-004`).

| Hazard | Risk-control items |
|---|---|
| `HAZ-01` | `SRS-MVP-PAT-005`, `SRS-MVP-HIS-001`, `SRS-MVP-SEC-004`, `SRS-MVP-SEC-010`, `SRS-MVP-SEC-015`, `SRS-MVP-REL-002` |
| `HAZ-02` | `SRS-MVP-CHT-002`, `SRS-MVP-CHT-005`, `SRS-MVP-CHT-006`, `SRS-MVP-REL-003`, `SRS-MVP-DAT-007`, `SRS-MVP-REL-002`, `SRS-MVP-RSK-001` |
| `HAZ-03` | `SRS-MVP-DAT-001`, `SRS-MVP-DAT-003`, `SRS-MVP-DAT-004`, `SRS-MVP-DAT-006`, `SRS-MVP-HIS-005`, `SRS-MVP-CHT-003` |
| `HAZ-04` | `SRS-MVP-CHT-002`, `SRS-MVP-CHT-003`, `SRS-MVP-CHT-005`, `SRS-MVP-DAT-005`, `SRS-MVP-DAT-007` |
| `HAZ-05` | `SRS-MVP-CDS-001` |
| `HAZ-06` | `SRS-MVP-OPS-001`, `SRS-MVP-OPS-004`, `SRS-MVP-CHT-004` |
| `HAZ-07` | `SRS-MVP-CHT-006`, `SRS-MVP-CHT-005`, `SRS-MVP-CHT-007`, `SRS-MVP-REL-003` |
| `HAZ-08` | `SRS-MVP-HIS-001`, `SRS-MVP-HIS-003`, `SRS-MVP-HIS-005`, `SRS-MVP-HIS-006` |
| `HAZ-09` | `SRS-MVP-HIS-004`, `SRS-MVP-HIS-007`, `SRS-MVP-DAT-006` |
| `HAZ-10` | `SRS-MVP-CHT-004`, `SRS-MVP-CHT-006`, `SRS-MVP-CHT-007`, `SRS-MVP-REL-002`, `SRS-MVP-RSK-001` |
| `HAZ-11` | `SRS-MVP-SEC-001`, `SRS-MVP-SEC-003`, `SRS-MVP-SEC-004`, `SRS-MVP-SEC-015` |
| `HAZ-12` | `SRS-MVP-RSK-002`, `SRS-MVP-RSK-003`, `SRS-MVP-RSK-004`, `SRS-MVP-OPS-005`, `SRS-MVP-SEC-009` |
| `HAZ-13` | `SRS-MVP-CHT-002`, `SRS-MVP-SEC-012`, `SRS-MVP-DAT-002`, `SRS-MVP-REL-003`, `SRS-MVP-REL-002` |
| `HAZ-14` | `SRS-MVP-REL-001`, `SRS-MVP-REL-002` |
| `HAZ-15` | `SRS-MVP-HIS-003`, `SRS-MVP-OPS-003`, `SRS-MVP-SEC-009` |
| `HAZ-16` | `SRS-MVP-DAT-004` |

---

## 7. Deferred Requirements (not in the MVP build)

| ID | Requirement | Parent / reason | Re-entry condition |
|---|---|---|---|
| `SRS-DEF-CDS-001` | CDS Hooks service (`GET /cds-services`, `POST /cds-services/{id}`), JWT validation, alert rate limiting | PRD `PR-020`–`PR-024`; MVP-CDS-01 | Regulatory outcome (RMP-MVP §2.4) permits it; `HAZ-05` analyzed; OpenEMR CDS Hooks client capability confirmed (PRD-MVP §7) |
| `SRS-DEF-CDS-002` | Drug-interaction and care-gap rule engines behind `FindingsProvider` | PRD `PR-019` extension | Curated, versioned knowledge source; new hazards added to RMP-MVP §7 |
| `SRS-DEF-HIS-001` | Chart-diff since the last conversation; automated retention purge | PRD-MVP deferred table | After `SRS-MVP-HIS-007` field data |
| `SRS-DEF-REL-001` | Blocking (not flag-only) answer verifier | PRD-MVP deferred table | Flag-only false-positive data from problem reports |

Each deferred item re-enters the risk file (RMP-MVP §3.3) before design starts.

---

## 8. Revision History

| Version | Date | Change |
|---|---|---|
| 0.1 | — | Initial MVP SRS (user draft) |
| 0.2 | 2026-12-01 | Fixed non-viable items: delegated-token authorization, access-class index partition, stale-while-revalidate sync, CSP-compatible UI, bounded LLM queue, flag-only verification, CDS Hooks not mounted. Added RSK area (problem reports, baseline, SOUP register, release gate), SOUP register, §6.1–6.2, §7, §8. Added `RMP-MVP.md` for IEC 62304 / ISO 14971 work. |
