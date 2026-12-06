# Software Design Description (SDD) — OpenEMR Local AI Chart Assistant, MVP

| | |
|---|---|
| Document | SDD-MVP |
| Version | 0.1 (DRAFT, not approved) |
| Software version described | `APP_VERSION` 0.2.0-mvp, `PROMPT_VERSION` chart-assistant-v1 |
| Implements | `SRS-MVP.md` v0.2 (governed by `PRD-MVP.md` v0.2 and `RMP-MVP.md` v0.1) |
| Lifecycle reference | IEC 62304 §5.3 (architectural design) and §5.4 (detailed design) |
| Authors / reviewers / approval | *To be completed by the manufacturer. Nothing in this document is signed.* |

## 1. Purpose and scope

This document describes how the MVP is built: the structure, the interfaces between parts, the data it stores, and the reasoning behind the main design choices. It is written so a reviewer can trace each risk control and requirement to a design element, and so a maintainer can change the code without breaking those controls.

**Intended use (from PRD-MVP).** A read-only assistant that retrieves, summarizes and cites what is recorded in the selected patient's OpenEMR chart. It does not diagnose, recommend treatment or dosing, assess interactions or care gaps, triage, alert, or write to the chart. The regulatory status is *undetermined* (RMP-MVP §2.4); this SDD does not decide it.

**Out of scope for the MVP:** CDS Hooks / cards, any write to OpenEMR, image or signal analysis, multi-process deployment, hash-chained audit, retention purge, chart diffing.

**Status of evidence.** Design claims below are verified by the 111 automated tests only against a *fake* OpenEMR, a *fake* LLM and a deterministic stand-in embedder. Real-system behaviour is listed as an assumption in §14.

## 2. Design overview and principles

| # | Principle | Where it shows up |
|---|---|---|
| P1 | **Act as the user, never as a service account.** Every FHIR read uses the signed-in clinician's own delegated token. | §5, §7 |
| P2 | **Fail closed.** Bad config, unreachable IdP, unreachable EMR, or an authorization doubt ends in refusal, not a fallback. | §4, §5, §6 |
| P3 | **Read-only by construction.** Only `*.read` scopes are accepted; no code path issues a non-GET to OpenEMR. | §4, §6 |
| P4 | **The model is untrusted and unpredictable; the design does not rely on it for safety.** Scope is restricted by prompt, but verification, provenance, labelling and human review are built around it. | §8, §9 |
| P5 | **Show the basis.** Every answer carries sources, findings and a "data as of" time so the clinician can verify independently (criterion 4 of the CDS exclusion). | §8, §10 |
| P6 | **No PHI in logs or errors.** Upstream bodies and tracebacks are never logged or returned. | §11 |
| P7 | **Partition by access class.** Indexes are separated so users with different OpenEMR rights never share derived data. | §7 |
| P8 | **Everything is testable without the outside world.** The LLM, HTTP layer, embedder and clock are injectable. | §12 |

## 3. System context and deployment

```
 Browser (static UI)  ──HTTPS──►  Reverse proxy (TLS, operator-provided)
                                         │ HTTP
                                         ▼
                           cds-service (FastAPI, ONE process)
                         ┌──────────────┼───────────────────┐
                         ▼              ▼                   ▼
                  OpenEMR (HTTPS)   LLM server (LM Studio,   Local disk  data/
                  OAuth2 + FHIR R4  OpenAI-compatible,       app.db, rag/*.db,
                  user token only   private network only)    fastembed cache
```

- **Single process.** Sessions, rate limiter, authorization cache, per-patient sync locks and the LLM queue live in memory. Running several workers would break all of them; a restart signs every user out. This is a documented limitation, not an accident.
- **TLS** to the browser is terminated by an operator-supplied proxy. The service sets the `Secure` cookie flag and refuses to start in prod with an insecure setup (§4).
- **Start command:** `uvicorn main:create_app --factory`.
- **Container:** `Containerfile` (base image digest to be pinned by the operator); `/app/data` is a volume containing PHI.

## 4. Module decomposition

| Module | Responsibility | Depends on |
|---|---|---|
| `config.py` | Immutable `Settings`, `load_settings(env)`, `validate_settings` (fail-fast), `check_embedding_cache`, version constants | – |
| `obs.py` | JSON logging, `correlation_id` context variable, no tracebacks | – |
| `auth.py` | `SessionStore`, `OidcClient` (PKCE, id_token verification, refresh), `RateLimiter` | `config` |
| `openemr.py` | `OpenEMRClient` (GET with 401-refresh retry), `UpstreamError`, TLS-verified HTTP factory | `config` |
| `fhir_ingest.py` | Pagination, filtering, resource-to-text formatting, chunking, attachment extraction, snapshot build | `rag_store` |
| `rag_store.py` | Per-patient per-class SQLite index: schema, transactional sync, hybrid search, delete | `fastembed`, `numpy` |
| `sync_service.py` | Fetch-and-index orchestration, staleness state, background resync, locks | `openemr`, `fhir_ingest`, `rag_store` |
| `pipeline.py` | `InferenceQueue`, findings, query router, prompt builder, history window, answer verifier, LLM backend | – |
| `app_store.py` | `app.db`: conversations, messages, audit, problem reports | – |
| `main.py` | `create_app` factory, middleware, auth dependencies, endpoints, SSE chat stream | all of the above |
| `static/` | Single-page UI (`index.html`, `styles.css`, `app.js`), no inline code | – |

Dependency direction is one-way (`main` → services → stores). `pipeline.py` and `app_store.py` have no network or OpenEMR knowledge, which keeps them unit-testable.

### 4.1 Startup validation (`validate_settings`)

The service refuses to start (exception, process exits) when any of these hold:

- placeholder or empty OIDC client id/secret;
- a wildcard (`*`) or any `.write` scope in `OPENEMR_SCOPES`;
- `CORS_ORIGINS=*`;
- `CDS_ENABLED=true`;
- in prod: non-HTTPS OpenEMR URL, `DEV_INSECURE_TLS=true`, or `COOKIE_SECURE=false`;
- an `http://` LLM URL whose host is not loopback and is not in `LLM_ALLOWED_PLAINTEXT_HOSTS` *and* resolving to a private address;
- an access-class name that fails the validation pattern;
- in prod, an empty embedding-model cache (`check_embedding_cache`); the service then runs with `HF_HUB_OFFLINE=1`.

Warnings (non-fatal) cover optional scopes that are not granted, so the UI can say which record types are not indexed.

### 4.2 Configuration

All settings come from environment variables (see `.env.example`). Defaults that matter for safety: idle session timeout 30 min, absolute 8 h, rate limit 120 requests/min per user and 20 chat requests/min, authorization cache 60 s, RAG stale after 900 s, hard-stale after 4 h, minimum resync interval 60 s, FHIR page cap 10, attachment cap 5 MB / 50 PDF pages / 10 s, history window 20 messages, one concurrent LLM call with 90 s queue timeout. These are proposals; latency has not been measured (§14).

## 5. Authentication, sessions, authorization

### 5.1 Login flow (Authorization Code + PKCE S256)

```mermaid
sequenceDiagram
  participant B as Browser
  participant S as cds-service
  participant E as OpenEMR (OIDC)
  B->>S: GET /
  S-->>B: 302 /auth/login (no session)
  B->>S: GET /auth/login
  S->>S: new state, nonce, PKCE verifier (kept server-side)
  S-->>B: 302 OpenEMR /authorize (challenge S256)
  B->>E: user signs in and consents
  E-->>B: 302 /auth/callback?code&state
  B->>S: GET /auth/callback
  S->>S: check state (single use)
  S->>E: POST /token (code, verifier, client secret)
  E-->>S: access_token, id_token, refresh_token?
  S->>E: GET jwks
  S->>S: verify id_token: signature, iss, aud, exp, nonce, sub
  S->>S: create session, derive role
  S-->>B: Set-Cookie cds_sid (HttpOnly, Secure, SameSite=Lax), 302 /
```

- Discovery uses `/.well-known/openid-configuration`; if it fails, default endpoint paths are used for `/auth/login`. The **callback fails closed** (401, no session) if the token or JWKS call fails.
- The id_token is checked with PyJWT; the JWKS key is fetched over the CA-verified channel and re-fetched once on unknown `kid`.
- The user id is `preferred_username` if present, otherwise `sub`. **OpenEMR may omit `preferred_username`**; operators must read the real value from `/api/me` before configuring `ADMIN_USER_IDS`.

### 5.2 Sessions (`SessionStore`)

- Server-side only; the cookie holds an opaque random id. Contents: user id, display name, role, access class, delegated access/refresh tokens, expiry, CSRF token, creation and last-seen times.
- Expiry = the earlier of **idle timeout** and **absolute lifetime**. If OpenEMR issues no refresh token, the absolute limit is also capped at the access-token lifetime.
- `ensure_token` refreshes shortly before expiry using the refresh-token grant; refresh failure ends the session.
- Clock is injectable (tests move time without sleeping).
- Logout deletes the session and clears the cookie.

### 5.3 CSRF and request guards

State-changing requests (POST/DELETE) require header `X-CSRF-Token` equal to the session's token (returned by `/api/me`). Unauthenticated API calls return 401. `RateLimiter` is a sliding window keyed by user (and separately for chat); exceeding returns 429.

### 5.4 Roles and access classes

| Role | Source | Can |
|---|---|---|
| Clinician | default for everyone authenticated | use chat on patients they are authorized for; own conversations |
| Support | `SUPPORT_USER_IDS` | same data access as its mapped class; no admin endpoints |
| Admin | `ADMIN_USER_IDS` | read problem reports and audit log; delete conversations; delete a patient index |

`ACCESS_CLASS_MAP` maps role → access class (default class `default`). **Roles that share a class share index files and therefore must have identical OpenEMR read access**; this is an external control that cannot be enforced by this code (RMP).

### 5.5 Per-patient authorization (`authorize_patient`)

Before any patient-scoped read, the service calls FHIR `Patient/{id}` **with the user's token**:

| OpenEMR response | Result |
|---|---|
| 200 | allowed; cached for 60 s (per user + patient) |
| 403 | denied (403), audited as `authz_denied`; not cached |
| 404 | not found (404); not cached |
| other / network error | 503 (fail closed); not cached |

Assumption: OpenEMR enforces per-user/per-patient access on FHIR. If it does not, this check is only as strong as OpenEMR (§14).

## 6. OpenEMR client (`openemr.py`)

- One HTTP factory: CA-verified TLS (`OPENEMR_CA_BUNDLE` for a private CA), redirects disabled, explicit timeouts. `DEV_INSECURE_TLS` is possible only in `dev`.
- `get(session, url)` attaches the user's bearer token; on 401 it forces one token refresh and retries once.
- Only GET is implemented. `UpstreamError` carries a status code only, never the upstream body.
- `search_patients` uses encoded query parameters (no string-built URLs). `probe` backs `/api/health`.

## 7. Data ingestion and the RAG index

### 7.1 Fetch (`fhir_ingest.py`)

- Core resources: Patient, Condition, Observation, MedicationRequest. Optional (scope-dependent): AllergyIntolerance, Encounter, DiagnosticReport, DocumentReference, Procedure. A missing scope yields a **visible warning** instead of a silent gap.
- `fetch_paginated_bundle` follows `next` links up to `FHIR_MAX_PAGES` and returns a `truncated` flag; truncation becomes a warning shown in the UI.
- `filter_entered_in_error` removes resources with `entered-in-error` status, clinicalStatus or verificationStatus.
- Attachments: `is_allowed_binary_url` parses the URL and only allows `Binary/…` under the configured FHIR base (segment-boundary check, no SSRF). Extraction enforces byte, page and time limits; a failure is a per-attachment warning, not an error. The timeout abandons the parse but cannot kill a running thread (known limitation).

### 7.2 Chunking and snapshot

- Each resource is rendered to a text line with its identifiers. Observation lines include value, unit, `range=` and `status=`.
- `_batch_structured_chunks` groups lines into chunks **without splitting a resource** and records every `resource_id` in the chunk; this feeds source citations.
- `build_active_snapshot` produces the "active chart" text used for the prompt; it ends with *"No clinical records found for this patient."* when empty, so absence is stated rather than implied.
- A content hash of the snapshot identifies chart state (used for `chart_changed`, §9.4).

### 7.3 Index storage (`rag_store.py`)

- File per patient and class: `data/rag/patients/<patient_id>.<access_class>.db` (SQLite, WAL). Patient ids must match `^[A-Za-z0-9.-]{1,64}$`; class names are validated; path construction cannot escape the directory.
- Tables: chunks (text, title, content hash, embedding blob, `resource_ids_json`), FTS5 virtual table, and a meta table (snapshot, hash, counts, patient label, warnings, findings, structured data, last-synced time).
- `sync_patient_chunks` runs in **one `BEGIN IMMEDIATE` transaction** under a per-index threading lock, replacing only changed chunks (by content hash); a failed sync leaves the previous index intact.
- Embeddings: fastembed `BAAI/bge-small-en-v1.5`, L2-normalised. `set_embedding_override` swaps in a deterministic embedder for tests.
- `hybrid_search` fuses FTS5 BM25 rank and cosine rank with Reciprocal Rank Fusion; returns top-k (default 6) with `resource_ids`.
- `delete_patient_index` removes the db, `-wal` and `-shm` for **every** class of that patient using an exact-pattern regex, so deleting patient `a` can never delete patient `a.b`.

### 7.4 Sync orchestration (`sync_service.py`)

- `fetch_context` reads FHIR with the user's token; `sync` indexes it under the per-(patient, class) `asyncio.Lock`.
- `index_state` maps age to **fresh / stale / hard_stale / empty** using `RAG_STALE_SECONDS` and `RAG_HARD_STALE_SECONDS`.
- **Stale-while-revalidate:** a stale index answers immediately while `start_background_resync` refreshes it (skipped if the lock is held or within the minimum interval). Hard-stale or empty blocks until a sync completes, and the stream reports `indexing`.
- A new sync is a full read of what the user's token can see; data a user cannot read never enters their class's index.

## 8. Chat pipeline (`pipeline.py` and `main.py`)

### 8.1 Request flow

```mermaid
flowchart TD
  A[POST /api/chat] --> B[auth, CSRF, rate limit]
  B --> C[authorize_patient with user token]
  C --> D[load or create conversation, window history]
  D --> E{index state}
  E -->|fresh| F
  E -->|stale| F[retrieve + background resync]
  E -->|hard stale / empty| G[sync, emit indexing] --> F
  F[hybrid search + QueryRouter + findings] --> H[build prompt]
  H --> I[InferenceQueue turn]
  I --> J[stream LLM deltas]
  J --> K[verify numbers and dates]
  K --> L[persist exchange + provenance, audit]
  L --> M[done]
```

### 8.2 Components

| Component | Design |
|---|---|
| `InferenceQueue` | Bounded semaphore (`MAX_CONCURRENT_LLM`). `turn()` is an async generator that yields queue positions and raises `QueueTimeout` after the timeout; the slot is released in `finally`, including on client disconnect. |
| `QueryRouter` (`route_query`) | Deterministic keyword routing to the last synced structured data (e.g. latest lab value or medication list). Results are labelled with the data-as-of time. It is **not** a live `_sort=-date` query. |
| `FindingsProvider` (`compute_findings`) | Surfaces observations whose interpretation code or reference range marks them abnormal. If units do not match the range, the finding is `not_evaluated` rather than guessed. |
| `PromptBuilder` (`build_system_prompt`) | System text states scope (retrieve and summarize only), refusal of diagnosis/treatment/dosing, how to phrase absence ("not found in the retrieved records"), and that chart text is untrusted data. Chart content sits inside `<chart_context>…</chart_context>`; `_neutralize` strips delimiter look-alikes from chart text so a record cannot close the block (prompt-injection control). |
| `window_history` | Keeps the last N messages; reports `omitted` so the UI can show an "earlier messages not included" banner. |
| `OpenAICompatBackend` | Streams from `/chat/completions` with the configured model; `match_model` resolves the loaded model name; temperature is limited to presets 0.0–0.2. |
| `verify_answer` (PostProcessor) | Extracts numbers and dates from the answer and checks each against the context text (decimals compared with rounding tolerance; dates normalised). Unmatched items are **flagged only**; the answer is never altered or blocked. It cannot detect false statements that contain no number or date. |

### 8.3 SSE contract (`text/event-stream`, one JSON object per `data:` line)

| Event key | Meaning |
|---|---|
| `conversation` | `{conversation_id, title, …}` (sent first; again after an indexing wait) |
| `status` | `{index_state, last_synced_at}` or `{queue_position}` |
| `sources` | list of cited chunks with `resource_ids` (always sent when chart context is on, even if empty) |
| `findings` | abnormal / `not_evaluated` findings |
| `delta` | text fragment of the answer |
| `verification` | unmatched numbers and dates |
| `done` | `{message_id, ai_disclaimer: true}` |
| `error` | generic message plus `correlation_id` (no details) |

### 8.4 Disconnect and failure handling

- Client disconnect (`CancelledError` / `GeneratorExit`) saves whatever text was produced with `aborted=1`, then re-raises; the UI shows "stopped early".
- Model failure, queue timeout, patient not found and OpenEMR failure each map to one fixed `error` string; internal detail is logged under the correlation id only.

## 9. Persistence (`app_store.py`, `data/app.db`)

SQLite, WAL, foreign keys on, parameterized SQL only.

| Table | Key columns | Notes |
|---|---|---|
| `conversations` | `conversation_id`, `patient_id`, `user_id`, `title`, `last_snapshot_hash`, timestamps | indexed by (patient, user, updated) |
| `messages` | `message_id`, `conversation_id` (cascade), `seq`, `role`, `content`, `aborted`, `sources_json`, `findings_json`, `verification_json`, `provenance_json` | provenance records snapshot hash, `PROMPT_VERSION`, model, embedding model, app version, index state and temperature |
| `audit_events` | `seq`, `event_id`, `timestamp`, `user_id`, `patient_id`, `action`, `outcome` (success/denied/error), `detail_json`, `prev_hash`, `row_hash` | hash columns reserved, **not populated** (no tamper evidence in the MVP) |
| `problem_reports` | `report_id`, `message_id`, `user_id`, `category`, `comment`, `status` | category and status constrained; comment length capped |

- `append_exchange` writes the user message and the assistant message in **one transaction**, updating `last_snapshot_hash`; a half-saved turn cannot occur.
- `audit()` accepts only an allowlist of actions: `login, logout, auth_failed, patient_search, patient_view, rag_sync, rag_delete, chat_query, conversation_export, conversation_delete, problem_report, authz_denied`. Detail never contains message text.
- **Ownership:** conversations are visible only to the user who created them (and the patient must still be authorized). Others get 404.
- **Resume and `chart_changed`:** on opening a conversation the service compares `last_snapshot_hash` with the current index snapshot hash; a difference sets `chart_changed` and the UI shows a banner.

## 10. HTTP API

| Method and path | Role | Purpose |
|---|---|---|
| `GET /health/live` | public | liveness only |
| `GET /auth/login`, `/auth/callback`, `POST /auth/logout` | public / session | OIDC flow |
| `GET /` | session (else 302 to login) | UI |
| `GET /api/me` | session | user id, role, CSRF token |
| `GET /api/health` | session | OpenEMR, LLM, store checks, configuration baseline (`versions`, `SOURCE_REVISION`, `IMAGE_DIGEST`, embedding model digest, lock-file sha256) |
| `GET /api/patients?q=` | session | search (audited) |
| `GET /api/patients/{id}/summary` | session + patient authz | header card and data |
| `GET /api/patients/{id}/rag` | session + patient authz | index status |
| `POST /api/patients/{id}/sync` | session + patient authz | force sync (min-interval limited) |
| `DELETE /api/patients/{id}/rag` | Admin | delete all-class index |
| `GET /api/patients/{id}/conversations` | session + patient authz | own saved conversations |
| `GET /api/conversations/{id}` | owner | messages with provenance, `chart_changed` |
| `GET /api/conversations/{id}/export` | owner | export (audited) |
| `DELETE /api/conversations/{id}` | Admin | delete |
| `POST /api/messages/{id}/report` | owner | problem report |
| `GET /api/admin/problem-reports`, `/api/admin/audit` | Admin | review |
| `POST /api/chat` | session + patient authz | SSE chat |

CDS Hooks routes (`/cds-services`) are not registered; they return 404.

## 11. Security design

| Concern | Design |
|---|---|
| Transport | CA-verified TLS to OpenEMR; HTTPS to the browser via proxy; secure cookie |
| Browser | Pure-ASGI middleware adds CSP `default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'`, `X-Content-Type-Options`, `Referrer-Policy`, `Cache-Control: no-store` on API responses. The UI has no inline script, style or handlers. |
| XSS | All model text passes through an escaping markdown renderer; the only `innerHTML` assignment is fed by it (checked by a test). Chart text and model output are treated as hostile. |
| CSRF | Session-bound token header; cookie `SameSite=Lax`; no CORS by default |
| Injection | Parameterized SQL; URL parameters encoded by httpx; patient-id and class-name validation before any file path is built |
| SSRF | Binary URLs constrained to the FHIR base; redirects disabled; LLM host policy at startup |
| Secrets | Env only; `.env` is git-ignored; no secret in logs or `/api/health` |
| Logging | JSON lines with `correlation_id`, user id and route; **no PHI, no message text, no upstream bodies, no tracebacks** |
| Errors | Generic validation and unhandled-exception handlers return fixed messages and the correlation id |
| Data at rest | Not encrypted by the app; OS full-disk encryption and ACLs on `data/` are an external control |

## 12. Frontend design (`static/`)

- Single page; a persistent patient header (name, DOB, MRN), an **AI-generated** badge, and a scope notice remain visible.
- Shows data-as-of time and index state (fresh, stale-refreshing, indexing), the warnings list (missing scopes, truncated fetch, skipped attachments), and the omitted-history banner.
- Chat view renders sources and findings with each answer; unmatched numbers/dates are highlighted. A "Report problem" control posts to the report endpoint. A stop button aborts the stream.
- Switching patient or logging out clears the in-memory thread and all patient state.
- Saved conversations for the selected patient are listed. **Selecting a patient automatically resumes that user's most recent conversation** (a notice says so); a new conversation starts only on an explicit user action ("New Chat" / "New conversation"). Auto-resume never overwrites a thread the user has already started, and refreshing the chart keeps the current conversation, or the unsaved new chat. The chart-changed banner applies to a resumed conversation as usual.
- Talks to the API with `fetch` and reads the SSE stream; sends `X-CSRF-Token` on writes.

## 13. Testability, verification and release gating

- **Injection points:** `create_app(settings, *, llm, http_factory, clock)`, `set_embedding_override`, injectable clocks in `SessionStore`/`RateLimiter`.
- **Fakes** (`tests/fakes.py`): `FakeEMR` (OIDC + FHIR via `httpx.MockTransport`), `FakeLLM`, `fake_embed`.
- **Suite (111 tests):** config/auth 36, data 40, chat 27, UI 3 (real Chromium via Playwright, asserting zero CSP violations), release 2. Requirement-to-test mapping is `tests/trace.yaml`.
- **`scripts/release_gate.py`** reads `tests/trace.yaml`, `soup.yaml`, `reports/eval.json` and `reports/inspection-records.yaml` and writes `reports/traceability.md`. It blocks on: a requirement without a passing record, evals below threshold, SOUP review not current, a hazard control with no evidence. **It reports BLOCKED today by design.**
- **`eval/`**: fixtures for scope refusal, absence phrasing, groundedness and prompt injection, scored heuristically against a live LLM. Must be re-run when `LLM_MODEL`, `PROMPT_VERSION` or `FASTEMBED_MODEL` changes.
- **Configuration baseline:** `/api/health` exposes versions and digests so a deployed build can be matched to the release record.

## 14. Risk-control traceability (summary)

RMP-MVP is the authority; this table shows the design element behind each control family. Hazard identifiers are as defined in RMP-MVP; verify the mapping there before relying on this table.

| Control family | Design elements |
|---|---|
| Wrong patient / wrong-patient display | persistent patient header, per-patient authz, state cleared on switch, patient-id validation |
| Unauthorized access | OIDC + per-patient check with user token, class-partitioned indexes, ownership checks, audit |
| Incorrect or invented values | sources and findings display, `verify_answer` flagging, temperature cap, scope prompt |
| Out-of-scope advice | scope prompt + refusal rules, AI badge and scope notice, problem-report category, eval fixtures |
| Missing or stale data | data-as-of, stale and warning states, truncation and missing-scope warnings, "no records" sentinel |
| Prompt injection via chart | `<chart_context>` delimiters, `_neutralize`, untrusted-data rule, injection eval fixture |
| Availability / overload | bounded queue, timeout, queue-position status, rate limits |
| Loss or leakage of PHI | no-PHI logging, CSP, secure cookies, offline embedding model in prod |
| Unapproved change | SOUP register, lock file, baseline in `/api/health`, release gate |

## 15. Known design limitations and assumptions

1. **Single process only.** In-memory sessions, limiter, authz cache, locks and queue. Horizontal scaling needs a redesign (shared store, distributed locks).
2. **Real-system behaviour is assumed, not observed:** OpenEMR id_token claims, refresh-token issuance, FHIR per-user ACL enforcement, and the real fastembed model were not exercised. The model-behaviour tests use a fake LLM.
3. **Scope refusal depends on the model and prompt.** There is no hard-coded content filter; verification covers numbers and dates only.
4. **Router uses last-synced data**, not live queries, so very recent chart edits appear only after a sync.
5. **Audit log is not tamper-evident** (hash columns reserved). No retention purge, no chart diff.
6. **Attachment parse timeout** abandons but does not terminate a stuck thread.
7. **No encryption at rest** inside the application.
8. **Latency and queue defaults are unmeasured.** `MAX_CONCURRENT_LLM=1` is a conservative guess for a single local GPU.
9. **Role derivation** depends on the user id format OpenEMR emits (`preferred_username` vs `sub`).
10. **Browser coverage:** only Chromium was automated.

## 16. IEC 62304 notes

- **SOUP:** 30 items in `soup.yaml` (Python packages from `requirements.lock`, the embedding model, LM Studio and the LLM, the base image, OpenEMR). Anomaly-review dates are empty and must be completed by the manufacturer.
- **Software safety class:** not decided in this document (RMP-MVP).
- **Unit and integration verification** currently rests on the automated suite; formal unit design notes, integration/system test protocols and the development plan are **not yet written** (RMP-MVP §8 "Gap").
- **Change control:** any change to the prompt, model, embedding model, scopes or access-class mapping is a controlled change that re-triggers the evaluation and release gate.

## 17. Open items for the manufacturer

1. Approve this SDD and assign a document owner.
2. Complete SOUP review dates and digests.
3. Run `eval/run_eval.py` against the release model and have a clinician read the samples.
4. Record signed inspection/demonstration results for requirements verified by I or D.
5. Verify OpenEMR per-user authorization with at least two users of different access.
6. Decide the regulatory position and the software safety class before use with real patient data.
7. Measure latency on target hardware and set the queue defaults.
