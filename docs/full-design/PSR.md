# Product Security Requirements: OpenEMR Local AI CDS & Chart Assistant

| | |
|---|---|
| Document ID | PSR-OEAI-001 |
| Version | 0.1 (DRAFT) |
| Date | 2026-11-29 |
| Companion documents | PRD.md (product requirements), SRS.md (functional SRS), SRS-SEC.md (security SRS, traced to this document) |
| Baseline reviewed | `src/cds-service` of `sliew6/OpenEMR-AI` |

## 1. Purpose and scope

Define the security requirements the product must meet to handle protected health information (PHI) and to participate in a clinical workflow. Each requirement is numbered PSR-nnn and is decomposed into software requirements SRS-SEC-xxx-nnn in SRS-SEC.md.

This document covers the product (the FastAPI service, its web UI, its stores, and its interfaces to OpenEMR, the language model and CDS Hooks clients). Security of OpenEMR itself, the host operating system, and the physical environment is the deployer's responsibility, but requirements below state what the product expects from them.

Reference frameworks (applicability to be confirmed with regulatory and privacy staff, not a compliance claim): HIPAA Security Rule technical safeguards (45 CFR 164.312), IEC 81001-5-1 (security activities in the health software life cycle), FDA premarket cybersecurity expectations if the product is determined to be a device, OWASP ASVS and OWASP Top 10 for LLM Applications.

## 2. Assets, actors, trust boundaries

**Assets:** PHI (chart data from OpenEMR, per-patient indexes and embeddings, conversation history, cards, exports); OpenEMR credentials and tokens; audit records; model files, prompts and rule datasets (integrity of clinical behavior); service availability.

**Actors:** clinicians and staff (authenticated users); administrators; CDS Hooks clients (EHR); OpenEMR; the local LLM runtime; and adversaries: unauthenticated network actors, malicious web pages visiting a user's browser, malicious or compromised content inside chart documents, insiders with excess access, compromised dependencies.

**Trust boundaries:** browser ⇄ service; CDS client ⇄ service; service ⇄ OpenEMR; service ⇄ LLM and embedder; service ⇄ local storage; chart content ⇄ model prompt.

## 3. Current-state findings (from code review)

These explain the Baseline column below. They are observations of the reviewed commit, not a full security assessment.

1. No authentication or authorization on any endpoint, including sync and index deletion.
2. OpenEMR access uses a single shared account through the OAuth2 password grant, with default `admin` / `pass` in code and a tracked `.env` containing client secret and password variables (values not examined).
3. TLS certificate verification is disabled for OpenEMR calls (`verify=False`), and a helper script documents a trust-all policy.
4. CORS allows any origin.
5. PHI persisted unencrypted in per-patient SQLite files.
6. Upstream error bodies (including OAuth responses) are returned to callers.
7. `patient_id` is placed directly into FHIR request URLs without validation; CDS prefetch data is used without checking that it belongs to the patient in the hook context.
8. The attachment URL check uses a string prefix comparison.
9. Chart text is passed to the model without prompt-injection mitigation (the model has no tools, which limits impact). Existing positives: HTML-escaping in the UI, parameterized SQL, and a safe patient-id-to-filename mapping.

## 4. Threats addressed

| ID | Threat | Addressed by |
|---|---|---|
| T-01 | Unauthenticated or unauthorized caller reads PHI or triggers actions through the API | PSR-001, PSR-002, PSR-004, PSR-005 |
| T-02 | Credential leakage (repository, logs) or abuse of a shared administrator account | PSR-006, PSR-007, PSR-008 |
| T-03 | Interception or spoofing of traffic to OpenEMR, the LLM or the service | PSR-009 |
| T-04 | Malicious web page uses the user's browser to call the local API | PSR-010, PSR-027, PSR-001 |
| T-05 | PHI exposed from files, backups, logs or error messages | PSR-011, PSR-012, PSR-013, PSR-021 |
| T-06 | Injection through identifiers, URLs, attachments or hook payloads | PSR-015 |
| T-07 | Instructions hidden in chart documents manipulate model output or leak data via output | PSR-016, PSR-017 |
| T-08 | Tampered model, prompt, rule data or dependency alters clinical behavior | PSR-018, PSR-024 |
| T-09 | Denial of service or resource exhaustion | PSR-019, PSR-020 |
| T-10 | Forged CDS Hooks request | PSR-003 |
| T-11 | Misuse goes unnoticed or cannot be attributed | PSR-022, PSR-023 |
| T-12 | One patient's data appears in another patient's context, index or cache | PSR-005, PSR-014 |

## 5. Product security requirements

Priority: **M** = must, **S** = should, **C** = could. Baseline: **Existing**, **Partial**, **Gap**.

### 5.1 Identity and access

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-001 | Every user of the UI and API shall be uniquely identified and authenticated before any function that touches PHI. | M | Gap |
| PSR-002 | Authentication shall use the organization's identity provider (OpenID Connect / SMART on FHIR) rather than local passwords, with defined session limits. | M | Gap |
| PSR-003 | CDS Hooks requests shall be accepted only from trusted, authenticated EHR clients, and replayed or forged requests shall be rejected. | M | Gap |
| PSR-004 | Access shall be role-based and default-deny, with administrative functions separated from clinical use. | M | Gap |
| PSR-005 | A user shall be able to reach only the patients and data they are authorized to see in OpenEMR; the product shall never widen access beyond the user's own authorization, including through its indexes, caches and history. | M | Gap |

### 5.2 Integration credentials and secrets

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-006 | The product shall access OpenEMR with delegated, minimal, read-only scopes, and shall not rely on a shared administrator account. | M | Gap |
| PSR-007 | Secrets shall be kept in managed secret storage, never in source control, logs, error messages or the browser, and shall be rotatable without code changes. | M | Gap |
| PSR-008 | No default or placeholder credential shall be usable in any deployment. | M | Gap |

### 5.3 Communication security

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-009 | All communication carrying PHI shall be encrypted and the identity of the peer verified. | M | Gap |
| PSR-010 | The service shall be reachable only from intended networks and browser origins. | M | Gap |

### 5.4 Data protection

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-011 | PHI at rest (indexes, embeddings, history, evidence, caches, audit, exports) shall be encrypted, with managed keys. | M | Gap |
| PSR-012 | PHI use shall follow minimum necessary, be retained only as long as needed, and be securely deleted on expiry or request. | M | Partial |
| PSR-013 | Logs, metrics, traces and error messages shall not disclose PHI, tokens or secrets. | M | Gap |
| PSR-014 | Data of different patients shall be isolated in storage, retrieval and prompts. | M | Partial |
| PSR-021 | History and audit data shall be backed up, restorable and integrity-protected. | S | Gap |

### 5.5 Input handling and AI-specific protection

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-015 | All external input (parameters, bodies, hook payloads, attachment links and files) shall be validated and shall not be able to alter queries, paths or the patient context. | M | Partial |
| PSR-016 | Chart and attachment content shall be treated as untrusted when given to the model, and the model shall have no ability to act, call tools, reach the network, or access other patients' data. | M | Partial |
| PSR-017 | Model output shall be treated as untrusted when rendered, stored or forwarded. | M | Partial |
| PSR-018 | The integrity and provenance of model files, embedding models, prompts, and rule datasets shall be verified. | M | Gap |

### 5.6 Resilience and error handling

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-019 | The service shall resist abuse and overload through rate limits, size limits and bounded resource use. | M | Gap |
| PSR-020 | Failures shall fail closed for access decisions, and error responses shall not reveal internals. | M | Gap |

### 5.7 Audit and monitoring

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-022 | Security-relevant events shall be recorded tamper-evidently and be available for monitoring and alerting. | M | Gap |
| PSR-023 | Administrative and configuration changes shall be attributable to a user. | M | Gap |

### 5.8 Secure development and deployment

| ID | Requirement | Pri | Baseline |
|---|---|---|---|
| PSR-024 | The product shall maintain a software bill of materials, scan for vulnerabilities, and patch within defined timelines, including a process for vulnerability reports. | M | Gap |
| PSR-025 | A threat model shall be maintained and security testing performed before each release and after significant change. | M | Gap |
| PSR-026 | The product shall be secure by default and ship with deployer security guidance. | M | Gap |
| PSR-027 | The web UI shall apply browser security controls against cross-site, framing and script-injection attacks, and shall not leave PHI exposed after a session ends. | M | Partial |

## 6. Relationship to the functional documents

| Related item | Relationship |
|---|---|
| PR-017, SRS-HIS-006, SRS-HIS-007 (audit of access and AI output) | The functional audit trail is the base; PSR-022/023 extend it to security events. Both need the verified identity from PSR-001. |
| PR-031, SRS-OPS-009 (no data leaves local endpoints) | PSR-009 and PSR-013 add encryption in transit and log hygiene. |
| SRS-OPS-007 (startup configuration validation) | PSR-008 adds credential and TLS checks to it. |
| SRS-REL-006 (evaluation set) | PSR-016 adds adversarial prompt-injection cases to it. |

## 7. Open items

1. Choice of identity provider and SMART launch model; which EHR clients will call the CDS hook, and their key distribution (JWKS).
2. Role definitions and the mapping of OpenEMR permissions to product roles.
3. Key management approach (HSM, KMS, OS keystore) and encryption method.
4. Session limits, retention periods, backup objectives (RTO/RPO), vulnerability remediation timelines, rate-limit values.
5. Regulatory determination (device or not), which sets the depth of premarket cybersecurity documentation.
6. Formal threat model and penetration test, which may add or change threats T-01 to T-12.
