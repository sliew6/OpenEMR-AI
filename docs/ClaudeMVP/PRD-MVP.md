# MVP Product Requirements: OpenEMR Local AI Chart Assistant

| | |
|---|---|
| Document ID | PRD-MVP-OEAI-001 |
| Version | 0.2 (MVP, revised after practicality review) |
| Date | 2026-11-30 |
| Derived from | [PRD.md](PRD.md) (`PRD-OEAI-001`), [PSR.md](PSR.md) (`PSR-OEAI-001`), [SRS-SEC.md](SRS-SEC.md) (`SRS-SEC-OEAI-001`) |
| Target Stage | Clinic-deployable MVP (post-POC); regulatory status to be determined (`MVP-RSK-01`) |
| Risk & lifecycle | [RMP-MVP.md](RMP-MVP.md) (`RMP-MVP-OEAI-001`): ISO 14971 risk management plan, preliminary hazard analysis, IEC 62304 lifecycle mapping |
| Companion | [SRS-MVP.md](SRS-MVP.md) (`SRS-MVP-OEAI-001`) |

---

## 1. Purpose & MVP Positioning

This document defines the **Minimum Viable Product (MVP)** needed to move `src/cds-service` from a single-user local proof of concept to a product deployable in small and mid-sized medical clinics running OpenEMR locally (`wslc` or container host).

### MVP Intended Use & Regulatory Boundary
- **Intended use:** A **read-only, local AI chart-review and workflow assistant** for authenticated clinic staff (treating clinicians, nurses, support staff). It retrieves a patient's OpenEMR FHIR R4 records, maintains per-patient persistent conversations, surfaces deterministic FHIR observation flags, and answers natural-language questions with source citations.
- **Design boundary:** The MVP **does not** diagnose, prescribe, recommend treatment or dosing, assess drug interactions or care gaps, assign clinical triage urgency (`critical`), expose a CDS Hooks service, or write back to OpenEMR. The assistant is limited to retrieving, summarizing, and citing what is recorded in the chart, and it is instructed to decline requests outside that scope (`MVP-CHT-05`). All AI outputs are explicitly labeled as AI-assisted and require independent clinician verification.
- **Regulatory status: not determined.** The boundary above is a design intent, not a regulatory conclusion. Whether the product is non-device CDS under FDCA §520(o)(1)(E) (all four criteria must hold, including that the clinician can independently review the basis of any recommendation; published analyses of the January 2026 FDA revision note that recommendations should rest on well-understood, accepted sources and that the guidance does not address generative-AI tools) or is device software must be settled by a documented regulatory assessment (`MVP-RSK-01`) before use with real patient data. Independently of that outcome, the MVP is developed under IEC 62304 and ISO 14971 (§3.7).

---

## 2. Architecture Strategy: Additive MVP Without Rewrites

To add full-PRD capabilities in later releases (`v1.1`, `v2.0`) **without changing the core architecture**, the MVP must establish seven clean structural seams from day one:

| # | MVP Architectural Foundation | Why Needed in MVP | Future Full-PRD Components Added Without Rewrite |
|---|---|---|---|
| **A1** | **Split Durable App DB (`app.db`) from Rebuildable RAG Cache (`patients/<id>.db`)** | Conversations and audit records must survive refreshes, restarts, and `DELETE /api/patients/{id}/rag` cache purges. | Full evidence replay (`PR-014`), retention jobs (`PR-015`), hash-chained audit (`SRS-HIS-007`), chart-diff history (`PR-032`), CDS card cache/feedback (`PR-024`, `PR-025`). |
| **A2** | **Authenticated `UserContext` Dependency on Every Route** | Clinic deployment requires user identity, role checks, and per-user conversations/audit logs. | Per-clinician SMART on FHIR / OIDC delegated tokens (`PSR-005`), fine-grained RBAC (`PSR-004`), multi-clinic tenant isolation. |
| **A3** | **Modular Chat Pipeline (`Router → Findings → Prompt → PostProcessor → Store`)** | Keeps `main.py` clean while supporting structured FHIR lookups alongside hybrid RAG. | Intent-based FHIR code lookup (`PR-011`), drug-interaction & care-gap rule engines (`PR-019`), post-generation numeric verifier (`PR-018`). |
| **A4** | **Versioned SSE Event Contract (`conversation`, `status`, `sources`, `findings`, `delta`, `verification`, `done`, `error`)** | UI already consumes typed SSE payloads; new event types are added without a protocol rewrite. | Rule-engine findings (`PR-019`) and blocking verification (`PR-018` full). |
| **A5** | **Per-Patient Sync Lock + Bounded LLM Queue** | Prevents SQLite write contention and LM Studio saturation when multiple clinic users are active. | Background CDS precomputation worker (`PR-025`) and scheduled `_lastUpdated` sync (`PR-010`) sharing the same queue. |
| **A6** | **CSP-Compliant Static Assets + Containerized Runtime** | Eliminates inline scripts (`index.html` → `app.js`, `styles.css`) and enables reproducible clinic installs. | SMART on FHIR embedded EHR iframe launch, CI/SBOM/image signing (`SRS-SEC-SDL-*`). |
| **A7** | **Risk-Control Traceability (hazard → requirement → verification)** | Every risk control is an identified SRS item with a verification record, so IEC 62304 / ISO 14971 evidence is produced while the code is built, not reconstructed afterwards. | New hazards from v1.1/v2.0 features (CDS Hooks, write-back, rule engines) enter the same risk file and traceability report (`SRS-MVP-RSK-004`). |

---

## 3. MVP Functional Requirements

Legend:
- **MVP Scope:** `MVP-Must` (required to ship), `MVP-Should` (target for v1.0, low risk), `Deferred` (v1.1+ plug-in).
- **POC State:** `Existing`, `Partial`, `Gap` (against current `src/cds-service`).

### 3.1 Patient Selection & Chart Context

| ID | Parent | Requirement (MVP) | POC State | MVP Scope | Extensibility Note |
|---|---|---|---|---|---|
| **MVP-PAT-01** | `PR-001` | Search OpenEMR patients by name; display selected patient's **name, DOB, and MRN** persistently in the chat header; clear active thread view when switching patients. | Partial | `MVP-Must` | Add SMART on FHIR `launch/patient` auto-selection in v1.1 via `UserContext`. |
| **MVP-PAT-02** | `PR-002` | Show record counts and active chart snapshot before and during chat. | Existing | `MVP-Must` | — |
| **MVP-PAT-03** | `PR-003` | Allow toggling chart context off for general non-PHI questions. | Existing | `MVP-Should` | — |

### 3.2 Conversational Assistant & Citations

| ID | Parent | Requirement (MVP) | POC State | MVP Scope | Extensibility Note |
|---|---|---|---|---|---|
| **MVP-CHT-01** | `PR-004`, `PR-005` | Natural-language Q&A grounded in the selected patient's chart; cite values/units/dates and state explicitly when requested data is absent from fetched/indexed records. | Partial | `MVP-Must` | Explicit "no records available" marker when snapshot + retrieval are empty. |
| **MVP-CHT-02** | `PR-006`, `PR-007` | One-click prompt starters (descriptive only; see `MVP-CHT-05`), SSE streaming, user-initiated stop (canceling upstream LLM call on disconnect), and deterministic default temperature (`<= 0.2`). | Partial | `MVP-Must` | Cancel upstream LM Studio stream on client abort. |
| **MVP-CHT-03** | `PR-008` | Attach source citations (`chunk_id`, `resource_type`, `resource_ids`, `effective_date`, `title`) via `sources` SSE event and render them with each assistant reply. | Partial | `MVP-Must` | Fix structured batch chunks so all contained `resource_ids` are recorded (`SRS-DAT-011`). |
| **MVP-CHT-04** | `PR-021` | Visibly label every assistant message as **AI-generated and requiring clinician review**. | Gap | `MVP-Must` | Rendered in UI and stored on message metadata. |
| **MVP-CHT-05** | `PR-005`, `PR-021` | **Scope limit:** the assistant retrieves, summarizes, and cites what is recorded in the chart. It declines diagnosis, treatment/dosing recommendations, drug-interaction or care-gap assessment, and triage urgency, shows a persistent scope notice, and states absence only as "not found in the retrieved records". One-click prompts are descriptive only. | Gap | `MVP-Must` | Risk control for out-of-scope advice and false "not in chart" answers (`HAZ-10`, `HAZ-04`). Interaction/care-gap engines remain v2.0 (`PR-019`). |

### 3.3 Data Coverage, Freshness & Correctness

| ID | Parent | Requirement (MVP) | POC State | MVP Scope | Extensibility Note |
|---|---|---|---|---|---|
| **MVP-DAT-01** | `PR-009` | Support paginated retrieval of core + optional clinical resources (`Condition`, `Observation`, `MedicationRequest`, `AllergyIntolerance`, `Encounter`, `Procedure`, `DiagnosticReport`, `DocumentReference` + `Binary` text/PDF extraction). Surface all missing-scope, pagination-limit, and extraction-failure warnings in the UI. | Partial | `MVP-Must` | Currently warnings are returned by `/sync` but ignored by `index.html`; surface them visibly. |
| **MVP-DAT-02** | `PR-012` | Exclude `entered-in-error` resources from snapshots, chunks, and prompts; include status on inactive/resolved/discontinued items and dates on all items. | Gap | `MVP-Must` | Filter cleanly inside `fhir_ingest.py` normalizers. |
| **MVP-DAT-03** | `PR-010` | Persist `last_synced_at` per patient, display a staleness indicator in the UI when older than a configurable threshold (e.g., 15 min), and refresh stale indexes without blocking the answer: answer from the existing index immediately with a visible "data as of <time>" banner, re-sync in the background (serialized by per-patient sync lock, with a minimum interval between syncs), and block on a sync only when no index exists or the index exceeds a hard staleness ceiling. | Partial | `MVP-Must` | MVP uses TTL + incremental hash sync; `_lastUpdated` delta polling plugs into the same `SyncService` later. |
| **MVP-DAT-04** | `PR-011` | Implement a `QueryRouter` step before RAG: for clear structured lookups (e.g., latest labs/vitals/meds/allergies), ensure the authoritative FHIR/snapshot data is prioritized rather than relying solely on vector similarity. | Gap | `MVP-Should` | MVP can query recent Observation/Med/Condition directly via FHIR; richer intent classifiers plug into `QueryRouter` later. |

### 3.4 Persistent Conversations & Audit (Required in MVP)

| ID | Parent | Requirement (MVP) | POC State | MVP Scope | Extensibility Note |
|---|---|---|---|---|---|
| **MVP-HIS-01** | `PR-013` | Persist conversations and messages in durable `app.db`, scoped by `(patient_id, user_id)` with timestamps and optional `encounter_id`. Users must be able to list, reopen, and resume conversations across page reloads and logins. | Gap | `MVP-Must` | **Core MVP requirement.** Separate from `patients/<id>.db` so RAG rebuilds never delete chat history. |
| **MVP-HIS-02** | `PR-013`, `PR-004` | Handle context-window limits explicitly on resumed threads: keep full history in `app.db`, pass the recent window to the LLM, and notify the user in UI when earlier turns are omitted. | Gap | `MVP-Must` | Summary compaction (`PR-032`) plugs into this history loader later without changing `messages` schema. |
| **MVP-HIS-03** | `PR-014` | Store lightweight provenance metadata per assistant message in `app.db` (`model_id`, `prompt_version`, `snapshot_hash`, `retrieved_chunk_ids`, `index_synced_at`, `app_version`). | Gap | `MVP-Must` | Minimal schema overhead in MVP; allows adding full snapshot/chunk replay blobs later without migration pain. |
| **MVP-HIS-04** | `PR-015` | Allow authenticated export of a patient conversation (JSON) and admin-controlled deletion; retention-policy configuration stored even if automated purge job runs in v1.1. | Gap | `MVP-Should` | — |
| **MVP-HIS-05** | `PR-017` | Record an append-only `audit_events` log (`event_id`, `timestamp`, `user_id`, `patient_id`, `action`, `outcome`) for login/logout, patient view, sync, query, export, delete, and problem report. | Gap | `MVP-Must` | Add nullable `prev_hash`/`row_hash` columns or append-only interface so hash-chaining (`SRS-HIS-007`) drops in later. |
| **MVP-HIS-06** | `PR-032` (partial), `PR-010` | When a conversation is reopened, show each message's timestamp and a banner if the chart snapshot has changed since the conversation's last message (snapshot-hash comparison); earlier answers are never presented as current. | Gap | `MVP-Must` | Risk control for `HAZ-09`. Uses `conversations.last_snapshot_hash`; the full chart-diff list and prior-visit carry-forward stay in v1.1. |

### 3.5 Clinical Reliability & CDS Hooks (MVP Scope)

| ID | Parent | Requirement (MVP) | POC State | MVP Scope | Extensibility Note |
|---|---|---|---|---|---|
| **MVP-REL-01** | `PR-019` | Implement a lightweight `FindingsProvider` that extracts deterministic abnormal flags directly from FHIR `Observation.interpretation` and `Observation.referenceRange` (when present) and passes them to the model/UI. | Gap | `MVP-Should` | Establishes the `FindingsProvider` seam so drug-interaction and care-gap rule engines plug in later. |
| **MVP-REL-02** | `PR-020` | Keep prompts, model IDs, and embedding model IDs versioned in code/config; maintain an automated regression suite (`pytest` with fixed clinical, scope-boundary, and groundedness fixtures) run on every change and gating release. | Partial | `MVP-Must` | Evaluation thresholds are risk-based and set in `RMP-MVP.md` §6. |
| **MVP-REL-03** | `PR-018` (minimal) | Flag-only post-generation check: numeric values and dates in an answer that cannot be found in the supplied chart context are flagged in the UI as "not found in chart context"; the check never blocks or edits the answer and does not certify unflagged text. | Gap | `MVP-Must` | Risk control for `HAZ-02` and `HAZ-13`. Plugs into `PostProcessor` (`A3`) and the `verification` SSE event (`A4`); blocking behavior stays v2.0. |
| **MVP-CDS-01** | `PR-022`, `PR-026` | **CDS Hooks service not exposed in the MVP:** `/cds-services` routes are not mounted (`CDS_ENABLED=false`; enabling is refused at startup). A live local-model call cannot meet a CDS client's response time, and JWT verification, prefetch validation, and a precomputed card cache are v1.1 work. | Gap | `MVP-Must` | Enabling the service (with `PSR-003` JWT verification and the `PR-023`–`PR-025` cache, suppression, and feedback) is deferred to v1.1; see §5. |

### 3.6 Operations & Local Execution

| ID | Parent | Requirement (MVP) | POC State | MVP Scope | Extensibility Note |
|---|---|---|---|---|---|
| **MVP-OPS-01** | `PR-027`, `PR-028` | Extend `/api/health` (authenticated detail vs. minimal unauthenticated `/health/live`) to report OpenEMR, LLM, `fastembed`, and `app.db` status plus software/prompt versions; emit structured JSON logs (no PHI) with request correlation IDs and latency metrics. | Partial | `MVP-Must` | — |
| **MVP-OPS-02** | `PR-029` | Serialize per-patient RAG syncs (`asyncio.Lock` per patient; readers never see partial writes) and bound LLM inference concurrency via an async queue/semaphore with queue-position feedback and clear "busy/timeout" responses. | Gap | `MVP-Must` | Prevents multi-user clinic collisions on SQLite and LM Studio. |
| **MVP-OPS-03** | `PR-030`, `PR-031` | Enforce 100% local LLM + offline cached `fastembed` (`BAAI/bge-small-en-v1.5`, zero runtime downloads); validate config on startup; package as a pinned container (`Containerfile`) alongside OpenEMR (`wslc`/Docker). | Partial | `MVP-Must` | — |

### 3.7 Quality & Risk Management: IEC 62304 / ISO 14971 (Required in MVP)

These activities run alongside the build, scaled to the MVP's size; none is deferred. Work products are in [RMP-MVP.md](RMP-MVP.md). The starting hazards are `HAZ-01`–`HAZ-09` from [PRD.md](PRD.md) §6, extended in RMP-MVP §7.

| ID | Parent | Requirement (MVP) | POC State | MVP Scope | Work Product / Seam |
|---|---|---|---|---|---|
| **MVP-RSK-01** | `PRD §2` | Record intended use, user profile, use environment, and reasonably foreseeable misuse, and document a regulatory assessment (non-device exclusions vs. device software, including the FDA CDS criteria) with an owner and decision date, completed before use with real patient data. | Gap | `MVP-Must` | `RMP-MVP.md` §2 |
| **MVP-RSK-02** | `PRD §6` | Maintain an ISO 14971 risk management file: plan, hazard analysis (including security-originated hazards from the `PSR.md` threats), risk estimation and acceptability criteria, risk controls traced to SRS items with verification evidence, residual-risk evaluation, and a risk management report at release. Update it whenever a requirement, SOUP item, model, or prompt changes. | Gap | `MVP-Must` | `RMP-MVP.md` §3–§7; `A7` |
| **MVP-RSK-03** | `PR-020` | Assign and document the IEC 62304 software safety class (§4.3) with rationale, and run lifecycle activities at the depth the class requires. Planning default until the classification is approved: Class C depth for the safety-critical items listed in RMP-MVP §5. | Gap | `MVP-Must` | `RMP-MVP.md` §5 |
| **MVP-RSK-04** | `PR-020`, `PR-030` | Run the IEC 62304 §5 lifecycle as records: development plan, requirements (these documents), architecture, unit design where the class requires it, unit/integration/system verification with acceptance criteria, and a release record evaluating known residual anomalies. | Partial | `MVP-Must` | `RMP-MVP.md` §8 |
| **MVP-RSK-05** | `PR-020`, `PR-030` | Apply configuration management and change control (§8): version-controlled source, lockfile, prompts, model identifiers, and rule data; each change gets an impact analysis fed back into the risk file (§7.4). | Partial | `MVP-Must` | `RMP-MVP.md` §8; `A6` |
| **MVP-RSK-06** | `PR-030` | Identify and manage SOUP (§5.3.3, §7.1.2, §8.1.2), including the LLM and the embedding model: register, intended use, anomaly review, and risk analysis of failure modes. | Gap | `MVP-Must` | `RMP-MVP.md` §9 |
| **MVP-RSK-07** | `PR-017`, `PR-020` | Operate maintenance and problem resolution (§6, §9) and post-production activities (ISO 14971 §10): an in-app problem report on every assistant message, triage, and periodic risk-file review using the reports. | Gap | `MVP-Must` | `RMP-MVP.md` §3.5; `SRS-MVP-RSK-001` |

---

## 4. Minimal Necessary Security Requirements (Clinic Baseline)

Security controls below represent the **non-negotiable minimum** before deploying with real patient data in a medical clinic:

| ID | Parent | Requirement (MVP Clinic Baseline) | POC Gap Addressed |
|---|---|---|---|
| **MVP-SEC-01** | `PSR-001`, `PSR-002` | **User Authentication:** Require authenticated sessions on all `/api/*` endpoints and the chat UI (except an unauthenticated `/health/live` returning only `{"status": "ok"}`). Support clinic identity login (OIDC / OpenEMR Authorization Code + PKCE or local clinic IdP) with configurable idle/absolute session timeouts. | Replaces wide-open unauthenticated API/UI. |
| **MVP-SEC-02** | `PSR-004`, `PSR-005` | **Role & Patient Access Enforcement:** Define `Clinician`/`Support` vs. `Admin` roles (restrict index deletion, full audit view, and admin config to `Admin`). Authorize patient access before serving `/api/chat`, `/summary`, `/rag`, or `app.db` conversation history using the signed-in user's delegated OpenEMR token; the MVP has no service-account or shared-token FHIR access. | Prevents unauthorized chart/history access. |
| **MVP-SEC-03** | `PSR-006`, `PSR-007`, `PSR-008` | **No Shared Admin or Default Creds:** Remove hardcoded `admin`/`pass` defaults and OAuth2 `password`-grant administrator usage. Startup **refuses to boot** if default/placeholder credentials, wildcard scopes (`user/*.*`, `system/*.*`), or write scopes are configured. Ship only `.env.example` (secrets injected at runtime; clean credential-free ops scripts). | Eliminates committed/default credentials. |
| **MVP-SEC-04** | `PSR-009`, `PSR-010` | **TLS & Network Boundaries:** Remove `verify=False` in production (verify OpenEMR TLS against configured clinic CA bundle; allow explicit `DEV_INSECURE_TLS` flag only in non-prod with startup warning). Serve UI/API behind TLS; restrict CORS to explicit configured origins (reject `*`); accept a plain-HTTP LLM endpoint only on loopback or an explicitly allowlisted private host (`LLM_ALLOWED_PLAINTEXT_HOSTS`, resolving to a loopback/private address) so a containerized service can reach LM Studio on its host, and reject any other plain-HTTP LLM endpoint. | Fixes MITM/self-signed bypass and wildcard CORS. |
| **MVP-SEC-05** | `PSR-011`, `PSR-012`, `PSR-013`, `PSR-021` | **Data-at-Rest & Log Protection:** Deploy on OS-encrypted clinic storage (BitLocker/LUKS) with restricted filesystem permissions; remove all PHI, bearer tokens, and raw upstream OAuth/FHIR error bodies from logs and HTTP error responses; delete `-wal`/`-shm` on patient index purge; include `app.db` in encrypted clinic backups (`backup-openemr-wslc.ps1`). | Protects stored PHI and prevents log/error leaks. |
| **MVP-SEC-06** | `PSR-015`, `PSR-016`, `PSR-017`, `PSR-027` | **Input, AI & Browser Hardening:** Validate `patient_id` (`[A-Za-z0-9.-]{1,64}`), enforce request/attachment size and PDF page/timeout caps, validate `Binary` attachment URLs strictly against `OPENEMR_BASE_URL` (no redirects), isolate chart text in delimited prompt sections (model remains read-only with no tools), split inline JS/CSS out of `index.html` (and replace inline `style` attributes with CSS classes) with strict CSP + `HttpOnly`/`Secure`/`SameSite` cookies + CSRF protection, and clear UI state on logout/timeout. | Blocks SSRF, XSS/CSRF, oversized payloads, and prompt injection impact. |
| **MVP-SEC-07** | `PSR-019`, `PSR-020` | **Abuse Limits & Fail-Closed:** Apply basic per-user/IP rate limits (`429`) to `/api/*`, and deny the request whenever an authentication or authorization check cannot be completed. (CDS Hooks JWT verification, `PSR-003`, is deferred with the CDS service: `MVP-CDS-01`.) | Prevents DoS and fail-open access decisions. |
| **MVP-SEC-08** | `PSR-005`, `PSR-014` | **Access-Partitioned Index:** The shared per-patient RAG index is partitioned by access class so one user's OpenEMR read access can never populate data served to a user with narrower access. The default maps every chart role to one class; the assumption that those roles have identical read access is stated in the deployment guide and tested with two users of differing access. | Prevents cross-role data exposure through the cache. |

---

## 5. Deferred to v1.1+ / v2 (Additive Components — No Rewrite Required)

These items from [PRD.md](PRD.md) and [SRS-SEC.md](SRS-SEC.md) are intentionally excluded from the clinic MVP and plug into the MVP seams defined in Section 2:

| Deferred Item | Target Release | Plugs Into MVP Seam |
|---|---|---|
| Full chart-diff list ("what changed since last visit") & prior-visit carry-forward (`PR-032`; the MVP ships only the chart-changed banner, `MVP-HIS-06`) | v1.1 | `app.db` (`conversations.last_snapshot_hash` + `snapshot_history`) |
| Auto-summarization of long multi-visit threads (`PR-032` / `SRS-HIS-010`) | v1.1 | `app.db` (`messages`) + History loader |
| CDS Hooks service: enabling the routes, JWT verification (`PSR-003`), prefetch validation, precomputed card cache, alert suppression & feedback (`PR-022`–`PR-025`) | v1.1 | `app.db` (`cds_cache`, `cds_feedback`) + LLM Queue (`A5`); deferred requirements in `SRS-MVP.md` §7 |
| Automated retention purge scheduler (`PR-015`) | v1.1 | `app.db` (`conversations`, `audit_events`) |
| Full answer evidence bundle & replay (`PR-014` full) | v1.1 | `app.db` (`message_evidence`) |
| `_lastUpdated` / FHIR incremental delta sync (`PR-010` full) | v1.1 | `SyncService` (`fhir_ingest.py`) |
| Drug-interaction & care-gap rule engines (`PR-019` full) | v2.0 | `FindingsProvider` (`A3`) + `findings` SSE event (`A4`) |
| Blocking/suppressing verifier and card-level enforcement (`PR-018` full; the MVP ships the flag-only check, `MVP-REL-03`) | v2.0 | `PostProcessor` (`A3`) + `verification` SSE event (`A4`) |
| Human-confirmed FHIR `DocumentReference` + `Provenance` write-back (`PR-016`) | v2.0 | Explicit `WriteBackService` (requires opt-in write scope policy change) |
| Hash-chained audit log, DB-level `SQLCipher`/KMS, CycloneDX SBOM + image signing, IEC 62366-1 usability engineering (if the regulatory assessment requires it), external conformity assessment | v2.0 / Enterprise | Additive wrappers on `audit_events`, storage driver, and CI pipeline (IEC 62304 / ISO 14971 work is in the MVP: §3.7) |

---

## 6. MVP Implementation Sequence (Recommended)

1. **Safety & quality foundation (before code):** Complete the regulatory assessment, risk management plan, preliminary hazard analysis, software safety classification, development plan, SOUP register, and traceability tooling in [RMP-MVP.md](RMP-MVP.md) (`MVP-RSK-01`–`MVP-RSK-07`); update the risk file at the end of every step below.
2. **Foundation (`app.db` + `UserContext` + Security Baseline):** Add durable SQLite `app.db` (`conversations`, `messages`, `audit_events`, `problem_reports`), OIDC/session auth, strict config validation, CA-verified TLS, CSP external static JS/CSS, and sanitized error handling.
3. **Core Clinical & RAG Hardening:** Add `entered-in-error` filtering, staleness tracking + per-patient sync lock, UI sync warning display, full `resource_ids` citations, Observation abnormal flags (`FindingsProvider`), scope-limited prompts, stale-while-revalidate sync, flag-only numeric verification, resume-time chart-changed banner, access-class index partitioning, and bounded LLM queue.
4. **Deployment & Verification:** Add `Containerfile` on `openemr-net`, automated `pytest` clinical/security regression suite (multi-patient and cross-access-class isolation, auth deny, prompt-injection, scope-boundary, and groundedness fixtures), a traceability report, risk-file closure for release, and include `app.db` in [backup-openemr-wslc.ps1](file:///c:/LLM_Sandbox/APP_Y/scripts/backup-openemr-wslc.ps1) / [restore-openemr-wslc.ps1](file:///c:/LLM_Sandbox/APP_Y/scripts/restore-openemr-wslc.ps1).

---

## 7. Assumptions & Open Items

1. **Regulatory assessment (`MVP-RSK-01`):** outcome and owner are pending; no use with real patient data until it is documented.
2. **OpenEMR authorization behavior:** confirm on the target OpenEMR version which patient-level restrictions the FHIR API enforces for a delegated user token. The MVP assumes staff roles sharing an access class have identical read access (`MVP-SEC-08`).
3. **FHIR data quality:** confirm that the target OpenEMR populates `Observation.interpretation` and `referenceRange`; if it does not, `MVP-REL-01` yields little and should be reconsidered before shipping.
4. **Latency and defaults:** measure sync time, generation time, and queue behavior on the reference hardware, then confirm `MAX_CONCURRENT_LLM`, `LLM_QUEUE_TIMEOUT_SECONDS`, `RAG_STALE_SECONDS`, and `RAG_HARD_STALE_SECONDS`.
5. **Token lifetimes:** align `SESSION_IDLE_MINUTES` / `SESSION_ABSOLUTE_HOURS` with the delegated token's refresh lifetime.
6. **Risk acceptance:** the severity/probability scales, acceptability criteria, and evaluation thresholds in `RMP-MVP.md` are proposals pending clinical, quality, and regulatory review.
7. **Usability engineering:** decide whether IEC 62366-1 applies (depends on `MVP-RSK-01`).
8. **CDS Hooks (v1.1):** confirm that the target OpenEMR version can call a CDS Hooks service before investing in it.

---

## 8. Revision History (0.1 → 0.2)

| Change | Reason |
|---|---|
| CDS Hooks service not exposed (`MVP-CDS-01`); `MVP-SEC-07` reduced to rate limits and fail-closed | A live local-model call cannot meet a CDS client's response time; cache and JWT work deferred to v1.1 |
| LLM endpoint allowlist (`MVP-SEC-04`) | A containerized service cannot reach a host-loopback LM Studio; the loopback-only rule blocked the planned deployment |
| Inline `style` attributes added to `MVP-SEC-06` | `style-src 'self'` blocks them |
| Stale-while-revalidate sync (`MVP-DAT-03`) | A blocking full re-fetch on the chat path stalls answers |
| Queue defaults (`SRS-MVP-OPS-004`) | A 15 s timeout would mostly return "busy" on local hardware |
| Delegated tokens only (`MVP-SEC-02`) | A service token cannot prove a user's access to a patient |
| Access-partitioned index (`MVP-SEC-08`) | A shared index built under one user's access could be served to another |
| Scope limit and descriptive prompt chips (`MVP-CHT-05`); boundary reworded; regulatory status not asserted | The interaction/care-gap chip contradicted the stated boundary; non-device status is not a conclusion |
| IEC 62304 / ISO 14971 moved into the MVP (`MVP-RSK-01`–`07`, `RMP-MVP.md`) | Decision: not deferred |
| Chart-changed banner (`MVP-HIS-06`) and flag-only numeric verification (`MVP-REL-03`) | The MVP risk file needs controls for its top hazards (`HAZ-09`, `HAZ-02`) |
