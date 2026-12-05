# Security Software Requirements Specification: OpenEMR Local AI CDS & Chart Assistant

| | |
|---|---|
| Document ID | SRS-SEC-OEAI-001 |
| Version | 0.1 (DRAFT) |
| Date | 2026-11-29 |
| Parent document | PSR.md (PSR-OEAI-001): every requirement traces to one or more PSR-nnn |
| Related | SRS.md (functional SRS, traced to PRD.md); cross-references in section 4 |
| Baseline reviewed | `src/cds-service` of `sliew6/OpenEMR-AI` |

## 1. Conventions

- Requirement IDs are `SRS-SEC-<area>-<nnn>`. Areas: AUT authentication, ATZ authorization, CRD credentials and secrets, TLS communication, DPR data protection, INP input handling, LLM AI-specific, ABU abuse and errors, AUD audit and monitoring, SDL lifecycle, UIS web UI.
- **Verif.**: T = test, I = inspection, A = analysis, D = demonstration.
- **Base.**: E = existing, P = partial, G = gap, from the code review.
- Values in [TBD] need a decision before release. Security controls inherit the IEC 62304 class of the functional requirements they protect (see SRS.md 1.3).

## 2. Requirements

### 2.1 Authentication (AUT)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-AUT-001 | Every `/api/*` endpoint and the web UI shall require a valid authenticated session or token; an unauthenticated request shall receive 401 and no PHI. Only a minimal liveness endpoint that returns no PHI and no configuration detail may be unauthenticated. | PSR-001, PSR-002 | T | G |
| SRS-SEC-AUT-002 | UI users shall authenticate through an OpenID Connect authorization-code flow with PKCE against the configured identity provider; the service shall validate token signature, issuer, audience, and expiry. | PSR-002 | T | G |
| SRS-SEC-AUT-003 | Sessions shall have configurable idle and absolute timeouts [TBD defaults]; logout and timeout shall invalidate the session on the server. | PSR-002 | T | G |
| SRS-SEC-AUT-004 | `POST /cds-services/*` shall validate the JWT in the `Authorization` header as specified by CDS Hooks: signature verified against the issuer's published keys, `iss` in the configured allowlist, `aud` equal to this service's URL, `exp` and `iat` valid, and `jti` unseen. Failure shall return 401. | PSR-003 | T | G |
| SRS-SEC-AUT-005 | The service shall store seen `jti` values until token expiry and reject replays. | PSR-003 | T | G |
| SRS-SEC-AUT-006 | Repeated failed authentication from a source shall be throttled and logged (SRS-SEC-ABU-001, SRS-SEC-AUD-001). | PSR-001 | T | G |

### 2.2 Authorization (ATZ)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-ATZ-001 | The service shall define roles Clinician, Support, Administrator and Auditor and map each endpoint to the roles allowed; any endpoint without a mapping shall deny access. | PSR-004 | T, I | G |
| SRS-SEC-ATZ-002 | Index deletion, forced sync of another user's patient, configuration, export of others' conversations, and audit log reading shall be restricted to Administrator or Auditor roles as defined in the role map. | PSR-004 | T | G |
| SRS-SEC-ATZ-003 | For every patient-scoped request the service shall make the FHIR calls with the requesting user's delegated token; if OpenEMR denies access the service shall return no data derived from that patient, including from its own index or cache. | PSR-005 | T | G |
| SRS-SEC-ATZ-004 | Before serving indexed chunks, conversation history or evidence for a patient, the service shall confirm that the requesting user is authorized for that patient (by a successful OpenEMR check, cached no longer than [TBD] seconds). | PSR-005, PSR-014 | T | G |
| SRS-SEC-ATZ-005 | A cached CDS brief shall be returned only after the calling context (hook JWT and, where present, the supplied FHIR authorization) has been verified as authorized for that patient. | PSR-005 | T | G |
| SRS-SEC-ATZ-007 | Summaries, carry-forward context and "changed since" lists derived from earlier conversations shall pass the same patient authorization check as the underlying messages, and shall not be served to a user who is not authorized for that patient. | PSR-005, PSR-014 | T | G |
| SRS-SEC-ATZ-006 | Retrieval and prompt assembly shall be bound to the single patient id from the authorized request; a test with a multi-patient fixture shall show that no content from another patient enters the prompt, results or sources. | PSR-014, PSR-005 | T | P |

### 2.3 Credentials and secrets (CRD)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-CRD-001 | User-initiated OpenEMR access shall use delegated tokens (authorization-code or SMART launch flow). Any background function (such as scheduled sync) shall use a dedicated service client limited to the read scopes in a documented minimum set. The OAuth2 password grant with an administrator account shall be removed. | PSR-006 | T, I | G |
| SRS-SEC-CRD-002 | Requested scopes shall be an explicit list; the service shall refuse to start if wildcard scopes (`user/*.*`, `system/*.*`) or write scopes are configured. | PSR-006 | T | G |
| SRS-SEC-CRD-003 | Secrets shall be loaded at run time from a secret manager or injected environment; the repository shall contain only a template (for example `.env.example`) with no real values, and CI shall fail when a secret pattern is committed. The currently tracked `.env` shall be removed and its values revoked and replaced. | PSR-007 | I, T | G |
| SRS-SEC-CRD-004 | Access and refresh tokens shall be held in memory only, shall not be logged or persisted, and shall not be sent to the browser; cached tokens shall be keyed per user. | PSR-007, PSR-005 | T, I | P |
| SRS-SEC-CRD-005 | Secrets shall be rotatable by configuration change and restart, and the rotation procedure shall be documented. | PSR-007 | D | G |
| SRS-SEC-CRD-006 | At startup the service shall refuse default or placeholder credentials (for example `admin`/`pass`, `YOUR_ID`, `YOUR_SECRET`) and shall not embed any default credential in code. | PSR-008 | T | G |
| SRS-SEC-CRD-007 | Operational notes shipped with the product shall not contain credentials, credential examples that look real, or instructions to disable certificate checking (the current `notes-commands.ps1` does). | PSR-008, PSR-009 | I | G |

### 2.4 Communication security (TLS)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-TLS-001 | All HTTP clients to OpenEMR and any non-loopback LLM or embedding endpoint shall verify the server certificate against the system or a configured CA bundle. `verify=False` shall not exist in a production build; a development override shall require an explicit flag, be logged at startup, and be refused when the environment is production. | PSR-009 | T, I | G |
| SRS-SEC-TLS-002 | The service shall be served over TLS 1.2 or higher with approved ciphers, directly or through a documented terminating proxy, and shall send HSTS. | PSR-009 | T | G |
| SRS-SEC-TLS-003 | Connections to the LLM runtime shall use loopback or TLS; startup shall reject a non-loopback plain-HTTP LLM endpoint. | PSR-009 | T | G |
| SRS-SEC-TLS-004 | CORS shall allow only the configured list of origins; a wildcard shall be rejected at startup, and credentials shall never be allowed with a wildcard. | PSR-010 | T | G |
| SRS-SEC-TLS-005 | The service shall bind to a configured interface with an internal or loopback default, and the deployer guide shall document network exposure. | PSR-010 | I, T | G |

### 2.5 Data protection (DPR)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-DPR-001 | All persisted PHI (per-patient indexes and embeddings, conversations, evidence, CDS cache, audit, exports) shall be encrypted at rest with AES-256 or equivalent, using an encrypted database or an encrypted volume; inspection of stored files shall show no readable PHI. | PSR-011 | T, I | G |
| SRS-SEC-DPR-002 | Encryption keys shall be kept outside the data store with restricted access, be rotatable, and have a documented recovery procedure. | PSR-011 | I, D | G |
| SRS-SEC-DPR-003 | The context sent to the model shall be limited to what the request needs; identifiers such as MRN and birth date shall be omitted unless needed, with a configurable exclusion list. | PSR-012 | T | G |
| SRS-SEC-DPR-004 | Index deletion and retention expiry shall remove data from primary storage, WAL and SHM files, caches, and, within a defined interval, from backups; a test shall confirm no residual patient content. | PSR-012 | T | P |
| SRS-SEC-DPR-005 | Logs, metrics, traces and error responses shall contain no PHI, tokens or secrets; an automated test shall run with synthetic PHI and scan all outputs. | PSR-013 | T | G |
| SRS-SEC-DPR-006 | Third-party telemetry shall be disabled by default, and dependencies that report usage shall be configured not to. | PSR-013, PSR-012 | I, T | G |
| SRS-SEC-DPR-007 | Each patient's index shall be stored separately, and the mapping from patient identifier to storage name shall prevent path traversal and name collision. | PSR-014 | T | E |
| SRS-SEC-DPR-008 | Test, demonstration and training environments shall use synthetic or de-identified data only. | PSR-012 | I | G |
| SRS-SEC-DPR-009 | Backups of history, evidence and audit data shall be encrypted, restore shall be tested, and restored data shall pass the audit hash-chain check. | PSR-021 | T, D | G |

### 2.6 Input handling (INP)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-INP-001 | Patient identifiers and other path or query parameters shall be validated against the FHIR id pattern (`[A-Za-z0-9.-]{1,64}`) and rejected with 400 otherwise; values shall be URL-encoded when building FHIR requests. | PSR-015 | T | P |
| SRS-SEC-INP-002 | Request bodies and fields shall have size limits (message length, message count, top-k, pages), enforced before processing. | PSR-015, PSR-019 | T | P |
| SRS-SEC-INP-003 | An attachment link shall be followed only if, after URL parsing, scheme, host, port and path (on a segment boundary) match the configured FHIR base; redirects to other hosts shall not be followed and the bearer token shall not be sent to them. | PSR-015 | T | P |
| SRS-SEC-INP-004 | Attachment processing shall enforce limits on size, page count and processing time, and a failing attachment shall be isolated and reported without stopping the sync. | PSR-015, PSR-019 | T | G |
| SRS-SEC-INP-005 | CDS prefetch and `fhirAuthorization` shall be validated against a schema and size limit, and every prefetched resource that names a patient shall match `context.patientId`; a mismatch shall reject the request. | PSR-015, PSR-005 | T | G |
| SRS-SEC-INP-006 | All SQL, including full-text queries, shall use parameter binding with no string-built statements. | PSR-015 | I | E |

### 2.7 AI-specific protection (LLM)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-LLM-001 | Chart-derived text in the prompt shall be placed in clearly delimited sections and the system prompt shall instruct the model to treat it as data and not to follow instructions found in it. | PSR-016 | I, T | G |
| SRS-SEC-LLM-002 | The model integration shall have no tool or function calling, no network access, no file access and no write path to OpenEMR; adding any shall require a documented security review. | PSR-016 | I | E |
| SRS-SEC-LLM-003 | The UI shall not fetch or follow resources named by model output (images, links, scripts); links in model output shall be inert or shown as text. | PSR-016, PSR-017 | T | P |
| SRS-SEC-LLM-004 | All model and chart text shall be HTML-escaped before rendering, and the markdown renderer shall allow only a fixed set of elements. | PSR-017 | T, I | P |
| SRS-SEC-LLM-005 | The evaluation suite (SRS-REL-006) shall include adversarial cases with instructions embedded in notes, reports and attachments, with pass criteria [TBD]. | PSR-016 | T | G |
| SRS-SEC-LLM-006 | At startup the service shall verify SHA-256 hashes of the model files, embedding model and prompt templates against a release manifest and shall refuse to start, or enter a flagged degraded mode, on mismatch. | PSR-018 | T | G |
| SRS-SEC-LLM-007 | Rule and reference datasets used by SRS-REL-003, -004 and -005 shall be hash-verified at load and their versions recorded with each result. | PSR-018 | T | G |

### 2.8 Abuse resistance and error handling (ABU)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-ABU-001 | The service shall apply configurable per-user and per-source rate limits to chat, sync, search, authentication and CDS endpoints and return 429 when exceeded. | PSR-019 | T | G |
| SRS-SEC-ABU-002 | The service shall bound resource use: a maximum of concurrent syncs, a maximum number of chunks per patient, and retrieval that does not load an unbounded number of rows or embeddings into memory. | PSR-019 | T, A | G |
| SRS-SEC-ABU-003 | Error responses shall contain a generic message and a correlation id; bodies returned by OpenEMR, the OAuth server or the model runtime shall not be passed to the client and shall be logged only in protected logs. | PSR-020 | T | G |
| SRS-SEC-ABU-004 | When an authentication or authorization check cannot be completed, the service shall deny the request. | PSR-020 | T | G |
| SRS-SEC-ABU-005 | Every outbound call shall have a timeout, and retries shall be bounded. | PSR-019, PSR-020 | T | P |
| SRS-SEC-ABU-006 | Recovery objectives for history and audit data [TBD RTO/RPO] shall be documented and a restore exercise recorded before release. | PSR-021 | D | G |

### 2.9 Audit and monitoring (AUD)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-AUD-001 | The service shall log login success and failure, logout, token validation failure, authorization denial, CDS JWT failure, rate-limit events, configuration load, and startup integrity results, each with time, user or client, source and outcome. | PSR-022 | T | G |
| SRS-SEC-AUD-002 | Security logs shall use the tamper-evident chain of SRS-HIS-007, shall be forwarded to a configured central destination, and shall take time from a synchronized clock. | PSR-022 | T, I | G |
| SRS-SEC-AUD-003 | The service shall support configurable alert conditions: repeated authentication failures, unusual patient access volume for a user, and integrity-check failure. | PSR-022 | T | G |
| SRS-SEC-AUD-004 | Administrative and configuration actions shall be recorded with the acting user and the before and after values, with secret values masked. | PSR-023 | T | G |
| SRS-SEC-AUD-005 | Each patient-access audit event (SRS-HIS-006) shall include the authorization decision and the identity of the requesting user. | PSR-023, PSR-022 | T | G |

### 2.10 Secure development and deployment (SDL)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-SDL-001 | Every release shall include a software bill of materials in CycloneDX or SPDX format covering Python dependencies, model files and the container base image. | PSR-024 | I | G |
| SRS-SEC-SDL-002 | CI shall scan dependencies and images for known vulnerabilities and block release on findings above [TBD severity] unless a documented risk acceptance exists; remediation timelines are [TBD]. | PSR-024 | I, T | G |
| SRS-SEC-SDL-003 | Dependencies shall be pinned with hashes and release images shall be signed, with build provenance recorded. | PSR-024 | I | G |
| SRS-SEC-SDL-004 | A threat model covering T-01 to T-12 shall be maintained and reviewed at each release and after architecture change. | PSR-025 | I | G |
| SRS-SEC-SDL-005 | CI shall run static analysis and secret scanning; a pre-release dynamic scan or API fuzzing and an independent penetration test shall be completed, with findings tracked to closure. | PSR-025 | T, I | G |
| SRS-SEC-SDL-006 | Production defaults shall be: authentication on, debug off, wildcard CORS rejected, interactive API docs and schema endpoints (`/docs`, `/openapi.json`) disabled or authenticated, container running as non-root with a read-only file system except the data directory. | PSR-026 | I, T | G |
| SRS-SEC-SDL-007 | A deployer security guide shall describe network placement, key management, backup, patching, and update procedures. | PSR-026 | I | G |
| SRS-SEC-SDL-008 | A documented process shall exist for receiving vulnerability reports, assessing them, and releasing fixes. | PSR-024 | I | G |

### 2.11 Web UI (UIS)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-SEC-UIS-001 | Responses shall include a Content-Security-Policy without inline script allowance, `X-Content-Type-Options: nosniff`, a frame-ancestors restriction, and a Referrer-Policy. | PSR-027 | T | G |
| SRS-SEC-UIS-002 | Session cookies shall be `HttpOnly`, `Secure` and `SameSite`, and state-changing requests (POST, DELETE) shall be protected against cross-site request forgery. | PSR-027, PSR-010 | T | G |
| SRS-SEC-UIS-003 | On session timeout or logout the UI shall clear displayed PHI, and the UI shall not store PHI in browser local or session storage or caches. | PSR-027, PSR-002 | T | P |

## 3. Traceability matrix (PSR to SRS-SEC)

| PSR | SRS-SEC items |
|---|---|
| PSR-001 | AUT-001, AUT-006 |
| PSR-002 | AUT-001, AUT-002, AUT-003, UIS-003 |
| PSR-003 | AUT-004, AUT-005 |
| PSR-004 | ATZ-001, ATZ-002 |
| PSR-005 | ATZ-003, ATZ-004, ATZ-005, ATZ-006, ATZ-007, CRD-004, INP-005 |
| PSR-006 | CRD-001, CRD-002 |
| PSR-007 | CRD-003, CRD-004, CRD-005 |
| PSR-008 | CRD-006, CRD-007 |
| PSR-009 | TLS-001, TLS-002, TLS-003, CRD-007 |
| PSR-010 | TLS-004, TLS-005, UIS-002 |
| PSR-011 | DPR-001, DPR-002 |
| PSR-012 | DPR-003, DPR-004, DPR-006, DPR-008 |
| PSR-013 | DPR-005, DPR-006 |
| PSR-014 | DPR-007, ATZ-004, ATZ-006, ATZ-007 |
| PSR-015 | INP-001, INP-002, INP-003, INP-004, INP-005, INP-006 |
| PSR-016 | LLM-001, LLM-002, LLM-003, LLM-005 |
| PSR-017 | LLM-003, LLM-004 |
| PSR-018 | LLM-006, LLM-007 |
| PSR-019 | ABU-001, ABU-002, ABU-005, INP-002, INP-004 |
| PSR-020 | ABU-003, ABU-004, ABU-005 |
| PSR-021 | DPR-009, ABU-006 |
| PSR-022 | AUD-001, AUD-002, AUD-003, AUD-005 |
| PSR-023 | AUD-004, AUD-005 |
| PSR-024 | SDL-001, SDL-002, SDL-003, SDL-008 |
| PSR-025 | SDL-004, SDL-005 |
| PSR-026 | SDL-006, SDL-007 |
| PSR-027 | UIS-001, UIS-002, UIS-003 |

## 4. Cross-references to the functional SRS

| This document | Functional SRS item it extends or depends on |
|---|---|
| SRS-SEC-AUD-002, AUD-005 | SRS-HIS-006 (audit events), SRS-HIS-007 (hash chain) |
| SRS-SEC-CRD-006 | SRS-OPS-007 (startup configuration validation) |
| SRS-SEC-TLS-001 to -003 | SRS-OPS-009 (only configured endpoints; local processing) |
| SRS-SEC-LLM-005 | SRS-REL-006 (evaluation set) |
| SRS-SEC-LLM-006, -007 | SRS-REL-007, SRS-REL-008 (configuration control and version reporting) |
| SRS-SEC-ABU-002 | SRS-OPS-005, SRS-OPS-006 (queueing and retrieval performance) |
| SRS-SEC-DPR-001, ATZ-003 to -005 | SRS-HIS-001 to -005, SRS-CDS-004 (stores that must be protected and authorized) |
| SRS-SEC-ATZ-007 | SRS-HIS-010, SRS-HIS-011, SRS-HIS-012 (summaries, change lists and carry-forward context) |

## 5. Open items

1. Identity provider, roles, and the mapping of OpenEMR permissions to product roles (drives AUT and ATZ).
2. Key management method and encryption mechanism (DPR-001, DPR-002).
3. [TBD] values: session timeouts, authorization cache lifetime, rate limits, vulnerability severity and timelines, recovery objectives.
4. Immediate remediation outside the requirements process: rotate the OpenEMR client secret and password that were committed, and remove `.env` from the repository history.
5. Add a security verification plan (test case per requirement) and extend the matrix to test IDs.
