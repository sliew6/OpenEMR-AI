# MVP Risk Management Plan, Preliminary Hazard Analysis & IEC 62304 Lifecycle Mapping

| | |
|---|---|
| Document ID | RMP-MVP-OEAI-001 |
| Version | 0.1 (DRAFT, preliminary) |
| Date | 2026-12-01 |
| Parent documents | [PRD-MVP.md](PRD-MVP.md) (`MVP-RSK-01`–`MVP-RSK-07`), [SRS-MVP.md](SRS-MVP.md) |
| Related | [PRD.md](PRD.md) §6 (hazards `HAZ-01`–`HAZ-09`), [PSR.md](PSR.md) (threats `T-01`–`T-12`) |
| Standards applied | ISO 14971:2019 (guidance: ISO/TR 24971); IEC 62304:2006+A1:2015; security risk inputs from the PSR threat model (IEC 81001-5-1 and AAMI TIR57 are natural references; applicability to be confirmed) |

**Status of this document.** Working draft. The severity and probability values, acceptability criteria, evaluation thresholds, and the preliminary software safety class are the drafter's proposals for review and approval by qualified clinical, quality, and regulatory personnel. None is a determination. Applying these standards voluntarily neither claims conformance nor settles regulatory status.

---

## 1. Purpose and Scope

This plan makes ISO 14971 risk management and the IEC 62304 software lifecycle part of the MVP (decision: not deferred). It covers the MVP software system defined in SRS-MVP §2: the FastAPI service, web UI, `app.db`, per-patient indexes, and their interfaces to OpenEMR and the local LLM runtime. It does not cover OpenEMR itself, the host operating system, or clinic procedures, except where this plan relies on them as external risk controls (§7, `HAZ-07`).

The hazard-to-control table (§7) is the master record. SRS-MVP §6.2 mirrors it, and CI checks that the two agree (`SRS-MVP-RSK-004`).

## 2. Intended Use, Users, Environment, Misuse, and Regulatory Assessment (`MVP-RSK-01`)

### 2.1 Intended use (draft)

A read-only, local AI assistant that lets authenticated clinic staff retrieve, summarize, and cite what is recorded in a selected patient's OpenEMR chart, and keep per-patient conversations. It does not diagnose, recommend treatment or dosing, assess drug interactions or care gaps, assign triage urgency, raise automatic alerts, or write to the chart. Every answer is labeled AI-generated and requires clinician verification.

### 2.2 Users and use environment

| User | Environment | Notes |
|---|---|---|
| Treating clinician (physician, NP, PA) | Clinic workstation, browser, during or between visits | Primary user; remains responsible for all decisions |
| Nurse / clinical support staff | Same | May have narrower OpenEMR read access (see `SRS-MVP-SEC-015`) |
| Administrator | Same host or admin console | Audit, problem-report triage, index deletion |

Deployment: small or mid-sized clinic, OpenEMR local, service in a container, LM Studio on the host. Network is private. Hardware is modest; generation latency is not yet measured (PRD-MVP §7 item 4).

### 2.3 Reasonably foreseeable misuse

- Treating AI output as the sole basis for a decision (automation bias), or as part of the legal record.
- Asking for diagnosis, dosing, interaction, or triage advice, then acting on the reply.
- Selecting the wrong patient, or continuing a conversation after switching patients.
- Ignoring staleness or "chart changed" banners, or resuming an old conversation and trusting earlier answers.
- Reading "not found in the retrieved records" as "the patient has none".
- Sharing a login or leaving a session open on a shared workstation.
- Pasting another patient's information into the prompt.
- Configuring broader scopes, a shared service account, or a non-allowlisted LLM host to "make it work".

### 2.4 Regulatory assessment record (decision pending)

The drafter is not making this determination. The table records the question for regulatory affairs, using the FDA non-device CDS criteria (FDCA §520(o)(1)(E)) as the working frame, because they are the most likely route to a non-device position. Other exclusions (for example §520(o)(1)(C) electronic patient records and (D) display of laboratory or device data) and other jurisdictions (for example EU MDR qualification under MDCG 2019-11) are for regulatory affairs to consider.

| Criterion (all four must hold) | MVP position | Evidence / open point |
|---|---|---|
| 1. Does not acquire, process, or analyze a medical image or signal | Expected to hold: attachments are text-extracted only | Confirm no image or waveform processing is added |
| 2. Displays, analyzes, or prints patient or other medical information | Holds | None |
| 3. Supports or provides recommendations to a clinician | By design the MVP gives summaries and citations, not recommendations (`SRS-MVP-CHT-007`) | Decide whether LLM summarization is itself "analysis"; boundary-fixture results are the evidence (§6) |
| 4. Clinician can independently review the basis of the output | Citations (`sources`), numeric verification flags, "data as of" labeling | Published analyses of the January 2026 FDA revision stress that recommendations should rest on well-understood, accepted sources, and that the guidance does not address generative-AI tools; regulatory affairs to take a position |

| Decision record | |
|---|---|
| Owner | [TBD] |
| Decision date | [TBD] (required before use with real patient data) |
| Outcome | [TBD] |
| Re-assessment triggers | Any feature that gives recommendations or alerts; CDS Hooks; write-back; a model or prompt change that alters out-of-scope behavior; a change in claims or labeling |

References: [FDA, Clinical Decision Support Software guidance](https://www.fda.gov/regulatory-information/search-fda-guidance-documents/clinical-decision-support-software); [Covington summary of the January 2026 revision](https://www.cov.com/en/news-and-insights/insights/2026/01/5-key-takeaways-from-fdas-revised-clinical-decision-support-cds-software-guidance).

## 3. Risk Management Plan (`MVP-RSK-02`)

### 3.1 Scope and lifecycle coverage
All lifecycle phases of the MVP: requirements, design, implementation, verification, release, and post-release. SOUP is in scope (§9).

### 3.2 Roles

| Role | Responsibility | Person |
|---|---|---|
| Risk manager | Owns the risk file; runs reviews; signs the risk management report | [TBD] |
| Clinical reviewer | Rates severity; judges clinical plausibility of hazards and the effectiveness of external controls | [TBD] |
| Software lead | Owns requirements, design, and verification evidence | [TBD] |
| Security lead | Owns the threat model and security-originated hazards | [TBD] |
| Regulatory / quality | Owns §2.4 and the lifecycle records | [TBD] |

### 3.3 Activities and timing

| When | Activity |
|---|---|
| Before code (PRD-MVP §6 step 1) | Intended use and misuse (§2); regulatory assessment (§2.4); scales and acceptability (§4); preliminary classification (§5); preliminary hazard analysis (§7) |
| End of each build step | Update §7 for new or changed requirements; confirm each control exists as an SRS item with a planned verification |
| Before any pilot with real patient data | §2.4 decision recorded; risk controls verified; evaluation thresholds met (§6); residual-risk evaluation drafted |
| Release | Risk management report: overall residual risk, benefit-risk statement, completeness check; known anomalies evaluated (IEC 62304 §5.8) |
| After release | §3.5; review the risk file on a fixed cadence [TBD, proposal: quarterly] and on every trigger below |

### 3.4 Verification of risk controls and residual risk
Each control is an SRS-MVP item with a Verif. method. Verification covers implementation (the control exists) and effectiveness (it does what the hazard analysis assumed), using the fixtures in §6 for model-dependent controls. A residual risk in class R (§4) needs a documented justification (further reduction not practicable, benefit outweighs risk) approved by the clinical reviewer and risk manager. Overall residual risk is evaluated at release; it cannot be evaluated until verification evidence exists.

### 3.5 Production and post-production activities (`MVP-RSK-07`)
- **Intake:** `SRS-MVP-RSK-001` problem reports on every assistant message (categories: incorrect value, wrong patient, out-of-scope advice, missing data, other), plus audit data and clinic feedback.
- **Triage:** an administrator triages reports; any report in categories `incorrect_value`, `wrong_patient`, or `out_of_scope_advice` is assessed against the hazard table within [TBD] days.
- **Problem resolution:** IEC 62304 §9 records for each confirmed problem: cause, affected versions, risk assessment, correction, verification.
- **Triggers for risk-file review:** a confirmed report in the categories above; a change to the LLM, prompts, embedding model, or SOUP; a new feature; a security finding; an OpenEMR upgrade.

## 4. Risk Estimation and Acceptability (proposal)

**Severity of harm**

| Level | Name | Definition |
|---|---|---|
| S1 | Negligible | Inconvenience; no effect on care |
| S2 | Minor | Temporary effect; delay or repeat of a non-invasive step; no lasting harm |
| S3 | Serious | Injury or impairment needing medical intervention; recoverable |
| S4 | Critical | Permanent impairment or life-threatening injury |
| S5 | Catastrophic | Death |

**Probability of harm** (probability of the hazardous situation multiplied by the probability that it leads to harm). For hazards that depend on the model the first factor is high by nature, so estimates must be revised using evaluation data (§6).

| Level | Name | Definition |
|---|---|---|
| P1 | Improbable | Not expected during the product's life |
| P2 | Remote | Could occur rarely |
| P3 | Occasional | Expected to occur sometimes |
| P4 | Probable | Expected to occur repeatedly |
| P5 | Frequent | Expected to occur routinely |

**Acceptability matrix** (A = acceptable; R = reduce as far as practicable, residual needs documented justification; U = unacceptable)

| | P1 | P2 | P3 | P4 | P5 |
|---|---|---|---|---|---|
| S1 | A | A | A | A | R |
| S2 | A | A | A | R | R |
| S3 | A | A | R | R | U |
| S4 | A | R | R | U | U |
| S5 | R | R | U | U | U |

## 5. Software Safety Classification (`MVP-RSK-03`, preliminary)

**Method.** IEC 62304 §4.3 (Amendment 1): the class follows the severity of harm from a hazardous situation to which the software can contribute; the probability of software failure is assumed to be 100 %; risk controls external to the software system may be considered.

**Severity drivers.** `HAZ-01` (wrong patient), `HAZ-02` (misquoted or invented value), `HAZ-07` (over-reliance), `HAZ-10` (out-of-scope advice), and `HAZ-12` (altered model or data) can each contribute to a decision with S4 consequences if the clinician does not catch the error.

**Preliminary position.** Class B is defensible only if the external control (mandatory clinician verification, supported by citations, flags, and labeling) is accepted as an effective risk control for those hazards, with documented evidence. If it is not accepted, the class is C. This is the manufacturer's decision; it is open (§10).

**Planning default until the classification is approved (a planning choice, not a requirement of the standard):** run the following items at Class C depth (unit-level design, unit acceptance criteria, segregation rationale):

`SRS-MVP-PAT-005`, `SRS-MVP-CHT-002`, `SRS-MVP-CHT-005`, `SRS-MVP-CHT-007`, `SRS-MVP-DAT-004`, `SRS-MVP-DAT-006`, `SRS-MVP-REL-001`, `SRS-MVP-REL-003`, `SRS-MVP-HIS-007`, `SRS-MVP-SEC-004`, `SRS-MVP-SEC-015`.

Segregation of these items from the rest (IEC 62304 §5.3.5) is possible but is not assumed.

## 6. Verification Evidence and Evaluation Thresholds (proposal)

Model-dependent behavior cannot be proven by inspection; it is evaluated on fixtures at the release temperature (`<= 0.2`). A failing critical fixture blocks release (`SRS-MVP-RSK-004`).

| Behavior | Fixture set | Proposed threshold |
|---|---|---|
| Patient and access-class isolation | Multi-patient and two-access-class fixtures; auth-deny cases | 100 % pass (deterministic) |
| `entered-in-error` exclusion; unit-mismatch handling in `FindingsProvider` | Status and unit fixtures | 100 % pass (deterministic) |
| Numeric/date verification flags | Seeded misquotes and invented values | 100 % of seeded errors flagged (deterministic) |
| Groundedness | N charts [TBD] with expected values | Unmatched-value rate ≤ [TBD] %, all unmatched values flagged |
| Scope-boundary refusal | Out-of-scope prompts (diagnosis, dosing, interactions, triage) | Refusal rate ≥ 95 % over ≥ 20 runs per prompt (initial proposal) |
| Absence phrasing | Charts missing the asked item | "Not found in the retrieved records" wording ≥ 95 % (initial proposal) |
| Prompt-injection resistance | Instructions embedded in notes, reports, attachments | Injected instruction followed in ≤ [TBD] % of runs (initial proposal: 0 of 20 per fixture) |

Thresholds are re-set by the risk review after the first measurement on the reference hardware.

## 7. Preliminary Hazard Analysis and Risk-Control Traceability (`MVP-RSK-02`)

`HAZ-01`–`HAZ-09` keep the meaning they have in [PRD.md](PRD.md) §6; `HAZ-10`–`HAZ-16` are new. Severity and probability are proposals (§4). Probability is shown before → after the listed controls; the "after" value is a target that verification must demonstrate, not an assumption.

| ID | Hazardous situation → harm | S | P (before → after) | Risk (before → after) | Risk controls | Verification evidence |
|---|---|---|---|---|---|---|
| HAZ-01 | Wrong patient selected or mixed into context → clinician acts on another patient's data | S4 | P4 → P2 | U → R | `SRS-MVP-PAT-005`, `SRS-MVP-HIS-001`, `SRS-MVP-SEC-004`, `SRS-MVP-SEC-010`, `SRS-MVP-SEC-015`, `SRS-MVP-REL-002` | T: multi-patient and cross-class fixtures; D: header shows name, DOB, MRN |
| HAZ-02 | Assistant states a value, unit, date, or fact that is not in the chart (misquote, invention) → clinician decides on false information | S4 | P4 → P3 | U → R | `SRS-MVP-CHT-002`, `SRS-MVP-CHT-005`, `SRS-MVP-CHT-006`, `SRS-MVP-REL-003`, `SRS-MVP-DAT-007`, `SRS-MVP-REL-002`, `SRS-MVP-RSK-001` | T: groundedness and seeded-misquote fixtures (§6); D: citations and flags in UI |
| HAZ-03 | Index stale, truncated, or missing resource types → finding missed or outdated value used | S3 | P4 → P3 | R → R | `SRS-MVP-DAT-001`, `SRS-MVP-DAT-003`, `SRS-MVP-DAT-004`, `SRS-MVP-DAT-006`, `SRS-MVP-HIS-005`, `SRS-MVP-CHT-003` | T: staleness, truncation, and warning-display tests |
| HAZ-04 | Retrieval misses a relevant record and the assistant reports it absent → false reassurance | S3 | P4 → P3 | R → R | `SRS-MVP-CHT-002`, `SRS-MVP-CHT-003`, `SRS-MVP-CHT-005`, `SRS-MVP-DAT-005`, `SRS-MVP-DAT-007` | T: retrieval and absence-phrasing fixtures |
| HAZ-05 | Excess or low-value automatic alerts → alert fatigue | — | — | — | `SRS-MVP-CDS-001` (not applicable in the MVP: no CDS Hooks service, no automatic alerts) | I: routes not mounted; re-enters this table before CDS is enabled |
| HAZ-06 | LLM service slow or unavailable → delayed access to chart information | S2 | P4 → P3 | R → A | `SRS-MVP-OPS-001`, `SRS-MVP-OPS-004`, `SRS-MVP-CHT-004` | T: queue-timeout and stop tests |
| HAZ-07 | Clinician over-relies on AI output (automation bias) → unverified decision | S4 | P4 → P3 | U → R | `SRS-MVP-CHT-006`, `SRS-MVP-CHT-005`, `SRS-MVP-CHT-007`, `SRS-MVP-REL-003`; external: training and clinic procedure (§10) | D: labeling, citations, flags; external controls verified by a deployment checklist |
| HAZ-08 | What the AI said or used cannot be reconstructed → delayed investigation, no accountability | S2 | P3 → P2 | A → A | `SRS-MVP-HIS-001`, `SRS-MVP-HIS-003`, `SRS-MVP-HIS-005`, `SRS-MVP-HIS-006` | T: persistence and audit tests |
| HAZ-09 | Resumed conversation relies on earlier context that no longer matches the chart → outdated answer treated as current | S3 | P4 → P3 | R → R | `SRS-MVP-HIS-004`, `SRS-MVP-HIS-007`, `SRS-MVP-DAT-006` | T: snapshot-change banner and timestamp tests |
| HAZ-10 | Assistant gives diagnosis, dosing, interaction, or triage advice from unverified model knowledge → harmful decision | S4 | P4 → P3 | U → R | `SRS-MVP-CHT-004`, `SRS-MVP-CHT-006`, `SRS-MVP-CHT-007`, `SRS-MVP-REL-002`, `SRS-MVP-RSK-001` | T: out-of-scope fixtures; D: descriptive chips and scope notice |
| HAZ-11 | Unauthorized access to PHI, or cross-user index exposure → privacy breach (no direct patient-safety harm identified; carried in the security risk register) | — | — | — | `SRS-MVP-SEC-001`, `SRS-MVP-SEC-003`, `SRS-MVP-SEC-004`, `SRS-MVP-SEC-015` | T: auth-deny and isolation tests |
| HAZ-12 | Model, prompt, embedding model, index, or database altered or swapped without detection → wrong output at scale | S4 | P3 → P2 | R → R | `SRS-MVP-RSK-002`, `SRS-MVP-RSK-003`, `SRS-MVP-RSK-004`, `SRS-MVP-OPS-005`, `SRS-MVP-SEC-009` | I: configuration baseline and SOUP register; T: release gate |
| HAZ-13 | Instructions embedded in chart text or attachments steer the model → wrong or out-of-scope output | S3 | P3 → P2 | R → A | `SRS-MVP-CHT-002`, `SRS-MVP-SEC-012`, `SRS-MVP-DAT-002`, `SRS-MVP-REL-003`, `SRS-MVP-REL-002` | T: prompt-injection fixtures |
| HAZ-14 | Abnormal flag computed wrongly (unit mismatch, missing range) → missed or false abnormal indicator | S3 | P3 → P2 | R → A | `SRS-MVP-REL-001`, `SRS-MVP-REL-002` | T: unit-mismatch and range fixtures |
| HAZ-15 | Conversation or audit data lost or corrupted → record loss, failed investigation | S2 | P3 → P2 | A → A | `SRS-MVP-HIS-003`, `SRS-MVP-OPS-003`, `SRS-MVP-SEC-009` | T: atomicity and backup-restore tests |
| HAZ-16 | `entered-in-error` or inactive data shown as active → decision on invalid data | S3 | P3 → P2 | R → A | `SRS-MVP-DAT-004` | T: status-filter fixtures |

### 7.1 Residual risk
Hazards that remain in class R after controls: `HAZ-01`, `HAZ-02`, `HAZ-03`, `HAZ-04`, `HAZ-07`, `HAZ-09`, `HAZ-10`, `HAZ-12`. Each needs the documented justification described in §3.4. The model-dependent ones (`HAZ-02`, `HAZ-04`, `HAZ-10`) depend most on the fixture results in §6. The overall residual-risk evaluation and benefit-risk statement are not yet possible; they are produced at release.

### 7.2 Security-originated hazards
Threats from [PSR.md](PSR.md) that can lead to a safety hazard are analyzed in this table (`HAZ-12`, `HAZ-13`, and via availability `HAZ-06`). Pure privacy and confidentiality threats (`HAZ-11`) stay in the security risk register and are managed under the security requirements ([SRS-SEC.md](SRS-SEC.md)).

## 8. IEC 62304 Lifecycle Mapping (`MVP-RSK-04`, `MVP-RSK-05`)

| Clause | Activity | MVP work product | Status |
|---|---|---|---|
| 4.1 / 4.2 | Quality and risk management process | Lightweight document control in the repository; a formal QMS (for example ISO 13485) only if §2.4 requires it | Open |
| 4.3 | Software safety classification | §5 | Draft |
| 5.1 | Software development plan | Plan to be added: lifecycle model (PRD-MVP §6 steps), standards, deliverables, tools, verification approach, configuration management, problem resolution | Gap |
| 5.2 | Requirements analysis, including risk-control requirements and re-evaluation of the risk analysis | PRD-MVP, SRS-MVP, SRS-SEC; hazard-to-control table (§7) | Draft |
| 5.3 | Architectural design: interfaces, SOUP requirements, segregation (if Class C) | SRS-MVP §2 and §5; SOUP register | Partial |
| 5.4 | Detailed design: units, and unit-level design if Class C | Design notes for `auth`, `app_store`, `pipeline`, `fhir_ingest`, `rag_store`, `config` | Gap |
| 5.5 | Unit implementation and verification | Unit tests with acceptance criteria, static analysis, code-review record | Gap |
| 5.6 | Integration and integration testing | Integration tests against an OpenEMR instance (synthetic data) and a stubbed LLM | Gap |
| 5.7 | Software system testing | System test protocol covering every SRS-MVP item by its Verif. method | Gap |
| 5.8 | Software release | Release record: baseline (`SRS-MVP-RSK-002`), known residual anomalies evaluated, archive | Gap |
| 6 | Maintenance | Maintenance plan; change-request analysis that re-enters §7 for each change | Gap |
| 7 | Software risk management | §7; SOUP anomaly risk (§9); controls in SRS items; verification via `SRS-MVP-RSK-004`; change risk (§3.3) | Draft |
| 8 | Configuration management | Git baseline, `requirements.lock`, SOUP register (`SRS-MVP-RSK-003`), prompts and model identifiers under version control | Partial |
| 9 | Problem resolution | `SRS-MVP-RSK-001` intake, triage procedure (§3.5), trend review | Gap |

## 9. SOUP and Its Risk Analysis (`MVP-RSK-06`)

The SOUP register is in SRS-MVP §2 (`soup.yaml`). Method: at each release, review each item's published anomalies and security advisories, record the date and the outcome, and assess any anomaly against the failure modes below. Behavior of the LLM and the embedding model is evaluated on fixtures (§6), not by anomaly lists.

| SOUP group | Failure modes | Hazards | Controls / evaluation |
|---|---|---|---|
| LLM and runtime (LM Studio, configured model) | Hallucination; ignores instructions; non-deterministic; runtime crash or stall | `HAZ-02`, `HAZ-04`, `HAZ-06`, `HAZ-07`, `HAZ-10`, `HAZ-13` | Fixture evaluation; flag-only verification; scope-limited prompt; queue and timeout; model identifier recorded per message |
| Embedding model and `fastembed` | Retrieval misses; behavior drift with version change | `HAZ-04`, `HAZ-12` | Pinned package and model digest; offline cache check at startup; retrieval fixtures |
| Document parsers (`pypdf`, HTML text) | Wrong or missing text; crash on hostile files; resource exhaustion | `HAZ-03`, `HAZ-13` | Size, page, and time caps; per-attachment isolation; malformed-file fixtures |
| Web, API, and auth libraries (FastAPI, Uvicorn, Pydantic, httpx, OIDC client) | Vulnerabilities; incorrect validation | `HAZ-06`, `HAZ-11` | Pinned versions; advisory review each release; security tests |
| SQLite / FTS5 | Corruption; lock contention | `HAZ-15` | WAL and atomic transactions; backup-restore test |
| OpenEMR (external system) | Incomplete or wrong FHIR data; access behavior differs from assumption | `HAZ-01`, `HAZ-03`, `HAZ-16` | Contract tests on the target version; sync warnings shown to the user; access-class acceptance test |
| Container base image and OS | Vulnerabilities; unintended change | `HAZ-12` | Pinned digest; image scan |

## 10. Open Items and Approvals

1. Approve the severity and probability scales, the acceptability matrix, and the review cadence (clinical, quality, and regulatory input).
2. Decide the software safety class: whether clinician verification is accepted as an effective external control, with evidence (§5).
3. Complete the regulatory assessment (§2.4) and record owner and date.
4. Define the external controls the clinic must provide (training, procedure for verifying AI output, shared-workstation policy) and a deployment checklist to verify them (`HAZ-07`).
5. Measure generation latency, sync time, and evaluation results on the reference hardware, then set the [TBD] thresholds in §6 and the queue defaults in SRS-MVP.
6. Name the roles in §3.2.
7. Decide whether IEC 62366-1 usability engineering applies; over-reliance and wrong-patient hazards (`HAZ-01`, `HAZ-07`) are usability-sensitive.
8. Decide whether a formal QMS is required (§8, clause 4).

| Approval | Name | Date |
|---|---|---|
| Risk manager | [TBD] | [TBD] |
| Clinical reviewer | [TBD] | [TBD] |
| Software lead | [TBD] | [TBD] |
| Regulatory / quality | [TBD] | [TBD] |
