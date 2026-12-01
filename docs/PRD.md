# Product Requirements: OpenEMR Local AI CDS & Chart Assistant

| | |
|---|---|
| Document ID | PRD-OEAI-001 |
| Version | 0.1 (DRAFT) |
| Date | 2026-11-29 |
| Companion document | SRS.md (software requirements, traced to this document) |
| Baseline reviewed | `src/cds-service` of `sliew6/OpenEMR-AI` (FastAPI service: `main.py`, `fhir_ingest.py`, `rag_store.py`, `static/index.html`) |

## 1. Purpose

Define what the product must do for its users so that a local, OpenEMR-connected AI assistant can move from a demo to a practical clinical decision support (CDS) tool. Each requirement is uniquely numbered (PR-nnn) and is decomposed into software requirements (SRS-xxx-nnn) in SRS.md.

Security and access-control requirements are deliberately **out of scope** for this document and are to be specified separately (see 3.2). Where a requirement here needs a verified user identity (history, audit), it assumes that identity is provided by that separate specification.

## 2. Intended use and users (draft: requires regulatory review)

**Draft intended use.** The software retrieves a patient's data from OpenEMR and presents (a) a conversational chart-review assistant and (b) CDS Hooks cards that summarize and highlight information in the chart for a licensed clinician, who remains responsible for all clinical decisions. The software does not diagnose, order, prescribe, or alter the medical record without explicit user action.

**Regulatory status: TBD.** Whether the product qualifies as non-device CDS or is device software (SaMD) depends on its final claims, the time-criticality of alerts, and whether the clinician can independently review the basis of each recommendation. That determination, and the software safety classification under IEC 62304, must be made after the ISO 14971 risk analysis (see 7).

**Users**

| ID | User | Needs |
|---|---|---|
| U1 | Treating clinician (physician, NP, PA) | Fast, accurate chart review inside the EHR workflow; evidence for every statement |
| U2 | Clinical support staff (RN, pharmacist) | Chart summaries, handoff briefs, medication and lab review |
| U3 | Clinical informatics / IT administrator | Deploy, monitor, configure, update and validate the system |
| U4 | Quality / compliance reviewer | Reconstruct what the AI said, based on what data, for which patient |

## 3. Scope

### 3.1 In scope
Patient lookup, chart summary, chat assistant with retrieval over the patient's chart, CDS Hooks `patient-view` cards, conversation history and evidence records, data freshness, answer verification, operations and observability.

### 3.2 Out of scope (this document)
Authentication, authorization, transport security, encryption at rest, secret management, and other security controls (to be covered by a separate security requirements specification). Multi-patient analytics, order entry, and write-back to the chart other than PR-016.

## 4. Assumptions and constraints

- A1. OpenEMR is the system of record and exposes FHIR R4 with OAuth2.
- A2. All inference and embedding run locally; no patient data is sent to external AI services (PR-031).
- A3. A verified user identity is supplied by the security specification and is available to this software.
- A4. The LLM is probabilistic: no requirement may rely on its output being correct without independent verification (PR-018, PR-019).
- A5. CDS Hooks clients impose response time limits; the limit is [TBD: confirm with the target EHR client].

## 5. Product requirements

Priority: **M** = must, **S** = should, **C** = could. Baseline: **Existing** = implemented in the reviewed code, **Partial** = implemented in part, **Gap** = not implemented.

### 5.1 Patient selection and context

| ID | Requirement | Rationale | Pri | Baseline |
|---|---|---|---|---|
| PR-001 | A user shall be able to search for and select a patient from OpenEMR by name, and the patient identity (name, date of birth, MRN) shall remain visible throughout the session. | Find the right patient; reduce wrong-patient errors. | M | Partial |
| PR-002 | A user shall be able to see a summary of the chart data that the assistant will use (record counts and key conditions, medications, observations) before and during chat. | Lets the user check what the AI is working from. | M | Existing |
| PR-003 | A user shall be able to turn chart context off, so the assistant answers generally without patient data. | Control over what is sent to the model. | S | Existing |

### 5.2 Chart assistant

| ID | Requirement | Rationale | Pri | Baseline |
|---|---|---|---|---|
| PR-004 | A user shall be able to ask natural-language questions about the selected patient and receive answers grounded in the chart, citing values, units, and dates. | Core capability. | M | Partial |
| PR-005 | When the requested information is not in the available data, the assistant shall say so rather than guess. | Prevents fabricated clinical facts. | M | Partial |
| PR-006 | The product shall offer one-step common tasks: chart summary, abnormal lab review, interaction and care-gap review, handoff brief. | Speed for frequent workflows. | S | Existing |
| PR-007 | A user shall be able to see answers as they are generated, stop generation, and choose how deterministic responses are. | Usability and control. | S | Existing |
| PR-008 | Every answer shall show the chart sources it was based on. | Lets the clinician verify. | M | Partial |

### 5.3 Data coverage, freshness and correctness

| ID | Requirement | Rationale | Pri | Baseline |
|---|---|---|---|---|
| PR-009 | The assistant shall be able to use the complete chart (conditions, medications, observations, allergies, encounters, procedures, reports, and text in attached documents), and the user shall be told when any part could not be retrieved. | Partial charts give misleading answers. | M | Partial |
| PR-010 | Data used by the assistant shall stay current with the EMR, and the user shall see how current it is. | Stale data is a clinical hazard. | M | Gap |
| PR-011 | Precise factual questions (for example "latest A1c") shall be answered from structured chart data rather than by similarity search. | Reliability of lookups. | M | Gap |
| PR-012 | Data that is erroneous, inactive, or old shall be handled explicitly: entered-in-error data excluded, inactive or resolved status shown, old values labeled with their date. | Avoid acting on invalid or outdated data. | M | Gap |

### 5.4 Conversation history and records

| ID | Requirement | Rationale | Pri | Baseline |
|---|---|---|---|---|
| PR-013 | Conversations shall be saved per patient and user and be resumable. | Continuity of work; currently lost on page refresh. | M | Gap |
| PR-014 | For every answer, the system shall retain the evidence needed to reproduce it: the question, context provided, sources, model and prompt versions, and time. | Accountability and investigation. | M | Gap |
| PR-015 | Conversation records shall follow a configurable retention policy and be exportable and deletable accordingly. | Records management. | S | Gap |
| PR-016 | A user shall be able, by explicit confirmation, to file a reviewed AI-assisted note to the patient's chart with its AI provenance. | Closes the loop with the EMR without silent write-back. | C | Gap |
| PR-017 | The system shall keep an audit trail of who accessed which patient, and which AI output was produced or exported. | Compliance review (U4). | M | Gap |
| PR-032 | When a clinician resumes a prior conversation, or starts a new one for the same patient, the assistant shall have the earlier discussion available and shall work from the current chart, and the user shall be shown what has changed in the chart since. | Continuity across visits without mixing old and new data silently. | M | Gap |

### 5.5 Clinical reliability

| ID | Requirement | Rationale | Pri | Baseline |
|---|---|---|---|---|
| PR-018 | Values, units, and dates quoted in AI output shall be checked against the source data, and unverifiable statements shall be flagged. | The LLM can misquote or invent. | M | Gap |
| PR-019 | Abnormal-value flags, interaction checks, and care-gap findings shall come from deterministic, versioned rules or reference data; the AI shall explain them, not originate them unmarked. | Predictable, testable safety-relevant logic. | M | Gap |
| PR-020 | The model, prompts, and embedding configuration shall be version-controlled and evaluated against a reference test set before each release. | Controlled changes; evidence of performance. | M | Gap |
| PR-021 | All AI-generated content shall be labeled as such and as requiring clinician review. | Prevents over-reliance. | M | Gap |

### 5.6 CDS Hooks behavior

| ID | Requirement | Rationale | Pri | Baseline |
|---|---|---|---|---|
| PR-022 | When a clinician opens a patient in a CDS Hooks client, the product shall return a decision card within the client's time limit. | EHR-integrated value. | M | Partial |
| PR-023 | Cards shall appear only when there is something actionable, and repeated identical cards shall be suppressed. | Avoid alert fatigue. | M | Gap |
| PR-024 | Cards shall offer next-step links or actions, and clinician responses (accepted, overridden, reason) shall be captured. | Measure usefulness; close the loop. | S | Gap |
| PR-025 | Card generation shall not depend on a slow model call at chart-open time. | Meet latency expectations. | M | Gap |
| PR-026 | A failure in the AI service shall never block or disrupt the EHR workflow. | Safety of the host workflow. | M | Partial |

### 5.7 Operation

| ID | Requirement | Rationale | Pri | Baseline |
|---|---|---|---|---|
| PR-027 | Administrators shall be able to see the health of OpenEMR connectivity, the language model, and the retrieval index. | Fast diagnosis. | M | Partial |
| PR-028 | The system shall provide logs and metrics sufficient to diagnose problems and measure performance and usage. | Operability. | S | Gap |
| PR-029 | The system shall support multiple concurrent users without corrupting data or silently degrading. | Practical deployment. | M | Gap |
| PR-030 | The system shall be reproducibly deployable, validated at startup, and versioned. | Controlled releases. | M | Gap |
| PR-031 | All inference and embedding shall run on locally configured endpoints, with no patient data sent to external services. | Core product premise. | M | Existing |

## 6. Preliminary hazards (input to ISO 14971; not a risk analysis)

| ID | Hazard (situation → harm) | Addressed by |
|---|---|---|
| HAZ-01 | Wrong patient context shown or used → decision on wrong patient's data | PR-001, PR-002 |
| HAZ-02 | AI misquotes or invents a value or fact → incorrect clinical decision | PR-005, PR-018, PR-019, PR-020 |
| HAZ-03 | Stale or incomplete data used → missed or wrong finding | PR-009, PR-010, PR-012 |
| HAZ-04 | Retrieval misses relevant record → false "not in chart" | PR-009, PR-011 |
| HAZ-05 | Excess or low-value alerts → alert fatigue, real alert ignored | PR-023, PR-024 |
| HAZ-06 | AI service slow or down → EHR workflow blocked or silent loss of expected alert | PR-025, PR-026, PR-027 |
| HAZ-07 | Over-reliance on AI output → unreviewed decisions | PR-021, PR-008 |
| HAZ-08 | Cannot reconstruct what the AI said or used → no accountability | PR-013, PR-014, PR-017 |
| HAZ-09 | Resumed conversation relies on earlier context that no longer matches the chart → decision on outdated information | PR-032, PR-010 |

## 7. Open items

1. Regulatory pathway and final claims (non-device CDS vs. SaMD).
2. IEC 62304 software safety class, after hazard analysis.
3. CDS client response-time limit and target EHR clients.
4. Retention periods for conversations and audit records.
5. Acceptance thresholds for the reference evaluation set (PR-020).
6. Reference datasets for interactions and care gaps (source, licensing, update cadence).
