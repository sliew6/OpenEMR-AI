# Software Requirements Specification: OpenEMR Local AI CDS & Chart Assistant

| | |
|---|---|
| Document ID | SRS-OEAI-001 |
| Version | 0.1 (DRAFT) |
| Date | 2026-11-29 |
| Parent document | PRD.md (PRD-OEAI-001): every requirement below traces to one or more PR-nnn |
| Baseline reviewed | `src/cds-service` of `sliew6/OpenEMR-AI` |

## 1. Introduction

### 1.1 Purpose and scope
This SRS specifies the software behavior needed to satisfy PRD.md. Security controls are out of scope (separate specification). Requirements marked [TBD] need a decision before release.

### 1.2 Conventions
- "Shall" marks a mandatory requirement. Each has a unique ID `SRS-<area>-<nnn>`.
- **Verif.**: T = test, I = inspection, A = analysis, D = demonstration.
- **Base.**: baseline status from the code review: E = existing, P = partial, G = gap.

### 1.3 Software safety classification
IEC 62304 class: **TBD**, to be set from the ISO 14971 analysis (PRD section 6). Until then, requirements in REL, DAT, and CDS areas are treated as potentially safety-related and should receive class B/C rigor by default.

## 2. System overview

```
Browser UI ──► FastAPI service ──► OpenEMR (FHIR R4 + OAuth2)
CDS Hooks client ─►   │  ├─► Local LLM (OpenAI-compatible API, e.g. LM Studio)
                      │  ├─► Local embedder (fastembed)
                      │  └─► Per-patient SQLite index (chunks, embeddings, FTS5)
                      └─► [New] History/audit store, rules & reference data, cache
```

### 2.1 SOUP (software of unknown provenance), initial list
FastAPI, Uvicorn, Pydantic, httpx, OpenAI Python client (used against a local endpoint), pypdf, numpy, fastembed with model BAAI/bge-small-en-v1.5, SQLite (FTS5), LM Studio and the configured language model (default `gemma-3-4b`), OpenEMR. Each requires version pinning, known-anomaly review, and a documented intended role (SRS-OPS-008).

### 2.2 Existing interfaces
| Interface | Description |
|---|---|
| `GET /api/health` | OpenEMR and LLM connectivity |
| `GET /api/patients`, `GET /api/patients/{id}/summary` | Patient search; chart summary |
| `POST /api/patients/{id}/sync`, `GET/DELETE /api/patients/{id}/rag` | Index build, status, delete |
| `POST /api/chat` | SSE chat (`sources`, `delta`, `done`, `error`) |
| `GET /cds-services`, `POST /cds-services/ai-patient-brief` | CDS Hooks discovery and `patient-view` service |

## 3. Specific requirements

### 3.1 Patient selection and context (PAT)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-PAT-001 | `GET /api/patients` shall accept an optional name filter and a count (1 to 100) and return patient cards (id, name, gender, birthDate, MRN) obtained from the OpenEMR FHIR Patient search. | PR-001 | T | E |
| SRS-PAT-002 | If OpenEMR returns a non-success response to a patient search, the service shall return an error that identifies OpenEMR as the failing component and shall not return a partial list. | PR-001 | T | E |
| SRS-PAT-003 | `GET /api/patients/{id}/summary` shall return the patient card, record counts per resource type, and a text summary of conditions, medications and observations; it shall return 404 when the patient does not exist. | PR-002 | T | E |
| SRS-PAT-004 | `POST /api/chat` shall accept `include_chart_context` and `use_rag`; when `include_chart_context` is false, no patient-derived data shall be included in the model prompt. | PR-003 | T | E |
| SRS-PAT-005 | The UI shall display the selected patient's name, date of birth and MRN persistently on the chat screen, and shall clear the displayed conversation when the selected patient changes. | PR-001, PR-002 | D | P |

### 3.2 Chart assistant (CHT)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-CHT-001 | `POST /api/chat` shall accept a message list, patient id, temperature (0.0 to 1.5) and top-k (1 to 15), and shall stream events `sources`, `delta`, `done`, and `error` over SSE. | PR-004 | T | E |
| SRS-CHT-002 | The system prompt shall instruct the model to use only the supplied chart context, to cite values, units, dates and source labels, and to state when requested information is not available. | PR-004, PR-005 | I, T | E |
| SRS-CHT-003 | When the snapshot and retrieval return no records, the prompt shall state explicitly that no records are available, and the answer shall be marked as not chart-based. | PR-005 | T | P |
| SRS-CHT-004 | The UI shall provide one-step prompts for chart summary, abnormal labs, interactions and care gaps, and handoff brief. | PR-006 | D | E |
| SRS-CHT-005 | The UI shall allow the user to stop a response in progress, and on client disconnect the service shall cancel the upstream inference request. | PR-007 | T | P |
| SRS-CHT-006 | The UI shall let the user choose the response temperature from a defined set of values; the default shall not exceed 0.2. | PR-007 | D | E |
| SRS-CHT-007 | The `sources` event shall list, for every retrieved chunk, its id, resource type, resource ids, effective date and title, and the UI shall display them with the answer. | PR-008, PR-014 | T, D | P |
| SRS-CHT-008 | Every assistant message in the UI shall be visibly labeled AI-generated and requiring clinician review. | PR-021 | I | G |
| SRS-CHT-009 | If the conversation sent to the model is truncated to a maximum message count, the service shall tell the user that earlier messages were omitted. | PR-004, PR-032 | T | G |

### 3.3 Data coverage, freshness and correctness (DAT)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-DAT-001 | Sync shall retrieve, with pagination, Condition, Observation, MedicationRequest, AllergyIntolerance, Encounter, Procedure, DiagnosticReport and DocumentReference resources for the patient. If a configurable page limit is reached, sync shall record a warning that data was truncated; it shall not truncate silently (the current limit of 10 pages applies silently). | PR-009 | T | P |
| SRS-DAT-002 | The non-indexed (live) chat path shall use the same resource coverage as sync, or shall be removed. | PR-009 | T | G |
| SRS-DAT-003 | Sync shall extract text from inline and `Binary`-linked PDF, HTML and text attachments, and shall record each extraction failure as a warning tied to the resource id. | PR-009 | T | P |
| SRS-DAT-004 | Warnings from sync (missing scopes, failed queries, extraction failures, truncation) shall be returned by the sync endpoint, stored with the index, and displayed in the UI. | PR-009 | T | P |
| SRS-DAT-005 | The service shall store the last sync time for each patient index, and the UI shall show it together with a staleness indicator when it exceeds a configurable age. | PR-010 | T | P |
| SRS-DAT-006 | The service shall refresh a patient's index when the EMR data has changed, using a FHIR Subscription or a `_lastUpdated` check, before answering when the index is older than a configurable threshold. | PR-010 | T | G |
| SRS-DAT-007 | Re-sync shall be incremental using a content hash per chunk, re-embedding only chunks whose content changed and removing chunks whose source no longer exists. | PR-010 | T | E |
| SRS-DAT-008 | The service shall classify each question as a structured lookup (for example latest value of a named measurement) or a narrative question; for structured lookups it shall query FHIR by code and date order and supply the result to the model marked as authoritative. | PR-011 | T | G |
| SRS-DAT-009 | Resources with status `entered-in-error` shall be excluded from the index, snapshot and prompts; the status of inactive, resolved or discontinued items shall be included in their text. | PR-012 | T | G |
| SRS-DAT-010 | Every observation and medication in the model context shall include its date, and values older than a configurable age shall be labeled as such. | PR-012 | T | P |
| SRS-DAT-011 | A structured chunk shall never split a single resource, and its metadata shall list the ids of all resources it contains (the current record keeps only the first id). | PR-009, PR-008 | I, T | P |

### 3.4 Conversation history, records and audit (HIS)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-HIS-001 | The service shall persist each conversation and its messages with timestamps, user id and patient id. | PR-013 | T | G |
| SRS-HIS-002 | The service shall provide endpoints to list a patient's conversations for the requesting user and to open and continue a conversation. | PR-013 | T | G |
| SRS-HIS-003 | For every assistant message the service shall store: model id and parameters, system prompt version, the snapshot text, the ids and content hashes of retrieved chunks, embedding model, index sync time, and software version. | PR-014 | T, I | G |
| SRS-HIS-004 | Stored conversation and evidence records shall be append-only; a correction shall be a new record that references the original. | PR-014 | T | G |
| SRS-HIS-005 | The service shall apply a configurable retention period to conversation records, delete records that pass it, and allow export of a conversation as a structured file. | PR-015 | T | G |
| SRS-HIS-006 | The service shall record an audit event for patient selection, sync, index deletion, chat query, answer generated, CDS card generated, export, and deletion, each with user id, time, patient id and outcome. | PR-017 | T | G |
| SRS-HIS-007 | The audit log shall be append-only with a sequence number and a hash chain so that gaps or changes can be detected. | PR-017 | T, A | G |
| SRS-HIS-008 | After explicit user confirmation of the final text, the service shall be able to create a FHIR DocumentReference in OpenEMR with a Provenance resource identifying the AI model and the confirming user; nothing shall be written to the chart without that confirmation. | PR-016 | T | G |
| SRS-HIS-009 | The service shall store an optional encounter id and encounter date with each conversation, and the conversation list endpoint shall allow filtering by patient, encounter and date range. | PR-032, PR-013 | T | G |
| SRS-HIS-010 | When a conversation is resumed, the service shall send the full stored message history to the model. When the history exceeds the model's context budget, older turns shall be replaced by a stored, user-visible summary that references the original messages, which shall remain unchanged in the record. | PR-032 | T | G |
| SRS-HIS-011 | When a conversation is resumed, or a new one is opened for the same patient, the service shall rebuild the chart snapshot and retrieval from current data (re-syncing per SRS-DAT-006) and shall show the user a "changed since last conversation" list of new, discontinued and changed conditions, medications and observations. Earlier messages shall be labeled with the date of the data they used. | PR-032, PR-010 | T | G |
| SRS-HIS-012 | The service shall be able to offer a carry-forward summary of a patient's prior conversations (findings, open questions, decisions), shown to the user for review before it is added to a new conversation, with each item attributed to its source conversation and date. | PR-032 | T, D | G |

### 3.5 Clinical reliability (REL)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-REL-001 | After generation, the service shall extract numeric values, units and dates from the answer and compare them with the supplied context, and the UI shall flag any that are not found. | PR-018 | T | G |
| SRS-REL-002 | The same check shall be applied to CDS card text; a card containing values that cannot be verified shall be suppressed or downgraded to `info` with an explicit note. | PR-018, PR-022 | T | G |
| SRS-REL-003 | Abnormal-value flags shall be computed in code from Observation interpretation and reference ranges, or from a configurable versioned range table when ranges are absent, and passed to the model as precomputed findings with their source resource ids. | PR-019 | T | G |
| SRS-REL-004 | Interaction checks shall use a versioned reference dataset; each finding shall record the dataset version. Any interaction statement the model produces that is absent from the rule output shall be labeled "model-suggested, unverified". | PR-019 | T | G |
| SRS-REL-005 | Care-gap rules shall be configurable, versioned and evaluated in code against the chart data. | PR-019 | T | G |
| SRS-REL-006 | A reference evaluation set of chart scenarios with expected findings shall exist, with an automated run that reports groundedness, omission and false-flag rates; release acceptance thresholds are [TBD, set from risk analysis]. | PR-020 | T, A | G |
| SRS-REL-007 | The model id, quantization, system prompt templates, embedding model and rule versions shall be under configuration control; a change to any of them shall require a passing evaluation run (SRS-REL-006) before release. | PR-020 | I | G |
| SRS-REL-008 | The health endpoint shall report the active model, embedding model, prompt version and rule dataset versions. | PR-020 | T | G |
| SRS-REL-009 | If the model returns an invalid structured card, the service shall retry once, and if it is still invalid shall return no card and log the failure. | PR-004, PR-026 | T | P |

### 3.6 CDS Hooks (CDS)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-CDS-001 | `GET /cds-services` shall return service definitions conforming to the CDS Hooks specification (id, hook, title, description, prefetch). | PR-022 | T | E |
| SRS-CDS-002 | `POST /cds-services/{id}` shall return cards conforming to the specification, with a summary of at most 140 characters, an indicator of `info`, `warning` or `critical`, a source, and a detail text. | PR-022 | T | E |
| SRS-CDS-003 | The service shall respond within a configurable time budget [TBD: from client limit]; if the budget would be exceeded it shall return the cached card (SRS-CDS-004) or an empty card list. | PR-022, PR-025 | T | G |
| SRS-CDS-004 | The service shall precompute and cache a brief per patient, keyed by a hash of the chart content plus the model, prompt and rule versions, refreshed on sync or on a schedule; the hook shall serve the cache and shall not wait for a model call. | PR-025 | T | G |
| SRS-CDS-005 | A card shall be returned only when at least one finding meets a configurable threshold; otherwise the response shall be an empty card list. An identical card for the same patient and user shall not repeat within a configurable window unless the underlying data changed. | PR-023 | T | G |
| SRS-CDS-006 | The `critical` indicator shall be assigned only from deterministic rule output (SRS-REL-003, -004, -005); model-only findings shall not exceed `warning`. | PR-023, PR-019 | T | G |
| SRS-CDS-007 | Cards shall include a link that opens the chat assistant for that patient, and shall include suggestions where a rule defines one. | PR-024 | D | G |
| SRS-CDS-008 | The service shall implement the CDS Hooks feedback endpoint and store each response (accepted or overridden, with reason) with the card id. | PR-024 | T | G |
| SRS-CDS-009 | On any internal failure (OpenEMR error, LLM unreachable, timeout, invalid output) the hook shall return a successful response with an empty card list and shall log the failure; it shall not return a server error to the client. | PR-026 | T | P |
| SRS-CDS-010 | The service shall validate the prefetch data (resource types and required fields); when it is missing or incomplete it shall fetch the missing resources from OpenEMR using the supplied FHIR authorization, and shall ignore malformed entries. | PR-022 | T | P |
| SRS-CDS-011 | Every card shall state in its source or detail that it is AI-assisted and requires clinician review. | PR-021 | I | G |

### 3.7 Operation (OPS)

| ID | Requirement | Traces to | Verif. | Base. |
|---|---|---|---|---|
| SRS-OPS-001 | `GET /api/health` shall report the status and error detail of OpenEMR, the LLM (including the loaded model), the embedding model, and the history store. | PR-027 | T | P |
| SRS-OPS-002 | The service shall write structured logs with a correlation id per request; patient content shall not appear in logs above DEBUG level. | PR-028 | I, T | G |
| SRS-OPS-003 | The service shall expose metrics: request latency per endpoint, LLM latency, retrieval latency, error rates, cards returned, and cache hit rate. | PR-028 | T | G |
| SRS-OPS-004 | Sync for one patient shall be serialized; chat during a sync shall use the last consistent index and shall not read a partially written one. | PR-029 | T | G |
| SRS-OPS-005 | LLM calls shall pass through a bounded queue with a configurable concurrency limit and queue timeout; users shall be shown a waiting or busy message instead of an unexplained delay. | PR-029 | T | G |
| SRS-OPS-006 | Retrieval over an index of up to [TBD] chunks shall complete within [TBD] at the 95th percentile on the reference hardware (the current implementation loads all chunks per query). | PR-029 | T, A | G |
| SRS-OPS-007 | The service shall validate configuration at startup and refuse to start when required settings are missing or still hold placeholder or default values. | PR-030 | T | G |
| SRS-OPS-008 | The software shall be released as a container with pinned dependency versions, a SOUP list, and an automated test suite that runs on every change. | PR-030 | I | G |
| SRS-OPS-009 | The service shall make no network connections other than to the configured OpenEMR and LLM endpoints, and the embedding model shall run from a local cache without downloading at run time. | PR-031 | T, A | P |
| SRS-OPS-010 | The software shall carry a version identifier that is reported by the health endpoint and recorded with every stored answer and audit event. | PR-030 | T | G |

## 4. Data requirements (new stores)

| Store | Minimum content |
|---|---|
| Conversation | conversation id, patient id, user id, created time; messages (role, text, time) |
| Evidence | message id, model and parameters, prompt version, snapshot text, chunk ids and hashes, embedding model, index sync time, software version |
| Audit | sequence, previous hash, hash, event type, user id, patient id, time, outcome |
| CDS cache and feedback | patient id, chart hash, versions, card payload, time; card id, response, reason |
| Rules and reference data | dataset name, version, source, effective date |

## 5. Traceability matrix (PRD to SRS)

| PR | SRS items |
|---|---|
| PR-001 | SRS-PAT-001, SRS-PAT-002, SRS-PAT-005 |
| PR-002 | SRS-PAT-003, SRS-PAT-005 |
| PR-003 | SRS-PAT-004 |
| PR-004 | SRS-CHT-001, SRS-CHT-002, SRS-CHT-009, SRS-REL-009 |
| PR-005 | SRS-CHT-002, SRS-CHT-003 |
| PR-006 | SRS-CHT-004 |
| PR-007 | SRS-CHT-005, SRS-CHT-006 |
| PR-008 | SRS-CHT-007, SRS-DAT-011 |
| PR-009 | SRS-DAT-001, SRS-DAT-002, SRS-DAT-003, SRS-DAT-004, SRS-DAT-011 |
| PR-010 | SRS-DAT-005, SRS-DAT-006, SRS-DAT-007, SRS-HIS-011 |
| PR-011 | SRS-DAT-008 |
| PR-012 | SRS-DAT-009, SRS-DAT-010 |
| PR-013 | SRS-HIS-001, SRS-HIS-002, SRS-HIS-009 |
| PR-014 | SRS-HIS-003, SRS-HIS-004, SRS-CHT-007 |
| PR-015 | SRS-HIS-005 |
| PR-016 | SRS-HIS-008 |
| PR-017 | SRS-HIS-006, SRS-HIS-007 |
| PR-018 | SRS-REL-001, SRS-REL-002 |
| PR-019 | SRS-REL-003, SRS-REL-004, SRS-REL-005, SRS-CDS-006 |
| PR-020 | SRS-REL-006, SRS-REL-007, SRS-REL-008 |
| PR-021 | SRS-CHT-008, SRS-CDS-011 |
| PR-022 | SRS-CDS-001, SRS-CDS-002, SRS-CDS-003, SRS-CDS-010, SRS-REL-002 |
| PR-023 | SRS-CDS-005, SRS-CDS-006 |
| PR-024 | SRS-CDS-007, SRS-CDS-008 |
| PR-025 | SRS-CDS-003, SRS-CDS-004 |
| PR-026 | SRS-CDS-009, SRS-REL-009 |
| PR-027 | SRS-OPS-001 |
| PR-028 | SRS-OPS-002, SRS-OPS-003 |
| PR-029 | SRS-OPS-004, SRS-OPS-005, SRS-OPS-006 |
| PR-030 | SRS-OPS-007, SRS-OPS-008, SRS-OPS-010 |
| PR-031 | SRS-OPS-009 |
| PR-032 | SRS-HIS-009, SRS-HIS-010, SRS-HIS-011, SRS-HIS-012, SRS-CHT-009 |

## 6. Open items

1. IEC 62304 class and the final hazard-control mapping once ISO 14971 analysis exists (PRD HAZ-01 to HAZ-08).
2. [TBD] values: CDS time budget, retrieval performance limits, evaluation thresholds, retention periods.
3. Choice of interaction and care-gap reference sources.
4. The security specification must supply: user identity (needed by HIS and audit requirements), access control, transport and storage protection, and secret handling.
5. Add a verification plan (test cases per SRS item) and extend this matrix to test IDs.
