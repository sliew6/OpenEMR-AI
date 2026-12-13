# OpenEMR Local AI Chart Assistant

A demo project for a local-first, **read-only** chart assistant for [OpenEMR](https://www.open-emr.org/). A clinician signs in through OpenEMR, selects a patient, and asks questions about that patient's chart. The service reads the chart through OpenEMR's FHIR R4 API **with the signed-in user's own token**, indexes it with hybrid retrieval, and answers with a locally hosted LLM. Inference runs on your machine, so no patient data is sent to a cloud model.

> **Research and education only. Not for clinical use.** This is not a medical device and has not been validated for accuracy or safety. The model can miss or misstate chart facts. Use it only with synthetic or de-identified data. The regulatory status of the intended use is **undetermined** (see [`RMP-MVP.md`](docs/minimal-feature/RMP-MVP.md) §2.4). Much of the code is generated using LLM. The software is provided as is, without warranty.

> **Not yet tested against real systems.** The 109 automated tests run against a fake OpenEMR, a fake LLM and a stand-in embedder. OpenEMR's real OIDC claims, refresh-token behaviour, per-user FHIR access control, the real embedding model and LM Studio have not been exercised end to end. See [`SETUP-MANUAL.md`](docs/SETUP-MANUAL.md) §10.

## What it does

The MVP retrieves, summarizes and cites what is recorded in the selected patient's chart. It does **not** diagnose, recommend treatment or dosing, assess interactions or care gaps, triage, raise alerts, or write to the chart.

- **Per-user sign-in.** OIDC Authorization Code + PKCE against OpenEMR. Server-side sessions with idle and absolute timeouts, CSRF protection and role-based access (Clinician, Support, Admin). The old shared service account and password grant are gone.
- **Per-patient authorization.** Before any patient data is read, the service checks `Patient/{id}` with the user's own token. Denials and failures close the request (403/404/503).
- **Chart-grounded chat.** Streaming answers from a local model via [LM Studio](https://lmstudio.ai/). The prompt limits scope, says how to state that something is not in the chart, and treats chart text as untrusted data.
- **Per-patient hybrid RAG, partitioned by access class.** SQLite with FTS5/BM25 plus dense embeddings (`BAAI/bge-small-en-v1.5` via [fastembed](https://github.com/qdrant/fastembed)), fused with Reciprocal Rank Fusion. Users with different OpenEMR rights never share an index.
- **Stale-while-revalidate sync.** A stale index answers immediately and refreshes in the background. Chunks are hashed so a re-sync only embeds what changed.
- **Broad FHIR coverage.** Conditions, observations, medications (core scopes) plus allergies, encounters, procedures, diagnostic reports and document references when the scopes allow. Entered-in-error records are filtered out. Missing scopes, truncated pagination and skipped attachments appear as visible warnings.
- **Show-your-basis UI.** Every answer lists its sources, abnormal findings (from interpretation codes and reference ranges), the "data as of" time, and an AI-generated badge. Numbers and dates in an answer that do not appear in the retrieved context are highlighted. They are flagged, never blocked or altered.
- **Saved conversations.** Resume a previous conversation, with provenance (model, prompt version, snapshot) stored per answer. A banner appears when the chart changed since the conversation was saved.
- **Audit and problem reports.** Allow-listed audit events and a problem-report control. Admins can review both.
- **Hardened by default.** Fail-fast startup validation, CA-verified TLS, strict CSP with no inline script or style, JSON logs with correlation IDs and no PHI.
- **CDS Hooks removed.** The `/cds-services` routes are not mounted, and the service refuses to start with `CDS_ENABLED=true`. See the PRD for the reasoning.

## Architecture

```
 Browser (static UI) --HTTPS--> reverse proxy (operator-provided TLS)
                                      |
                                      v
                       FastAPI service, ONE process  (:8080)
                       create_app factory in main.py
                          |                      |
          OIDC + FHIR R4  |                      |  OpenAI-compatible API
          user token only |                      |
                          v                      v
                   +-----------+          +-------------+
                   |  OpenEMR  |          |  LM Studio  |
                   |  (:8443)  |          |  (:1234)    |
                   +-----------+          +-------------+

   config.py        settings and fail-fast validation
   auth.py          OIDC client, sessions, CSRF, rate limiter
   openemr.py       FHIR client using the user's token
   fhir_ingest.py   fetch, filter, chunk, attachments, snapshot
   rag_store.py     per-patient, per-access-class SQLite index
   sync_service.py  fetch-and-index orchestration, staleness
   pipeline.py      LLM queue, router, findings, prompt, verification
   app_store.py     conversations, messages, audit, problem reports
```

Chat request flow:

1. The UI posts the question, patient ID and optional conversation ID to `/api/chat`.
2. The service authenticates the session, checks CSRF and rate limits, then authorizes the patient with the user's token.
3. It loads or creates the conversation and windows the history.
4. If the index is empty or hard-stale it syncs first; if stale it answers and refreshes in the background.
5. A hybrid search, the query router and the findings provider build the context. The prompt wraps chart text in delimiters.
6. The request waits its turn in a bounded LLM queue, and the answer streams back over server-sent events: `conversation`, `status`, `sources`, `findings`, `delta`, `verification`, `done`.
7. The exchange is saved atomically with provenance, and the action is audited.

For the full design, see [`SDD-MVP.md`](docs/minimal-feature/SDD-MVP.md).

## Repository layout

```
src/cds-service/
  main.py, config.py, auth.py, openemr.py, fhir_ingest.py, rag_store.py,
  sync_service.py, pipeline.py, app_store.py, obs.py     service code
  static/                 single-page UI (index.html, styles.css, app.js)
  tests/                  109 automated tests, fakes, trace.yaml (requirements to tests)
  eval/                   model-behaviour fixtures and runner (needs a live LLM)
  scripts/                precache_model.py, release_gate.py
  
  soup.yaml               software-of-unknown-provenance register
  requirements.lock       pinned dependencies (requirements.txt is the unpinned list)
  Containerfile, .env.example
  README.md, SETUP-MANUAL.md
scripts/                  Windows helper scripts for the OpenEMR containers and the LM Studio stack
docs/                     PRD-MVP, SRS-MVP, RMP-MVP (.md and .xlsx), SDD-MVP, README, SETUP-MANUAL
```

The PowerShell scripts under `scripts/` predate the MVP. If you use `start-ai-chat.ps1`, update it for the new start command and variable names below.

## Requirements

- Python 3.11 or newer
- [LM Studio](https://lmstudio.ai/) with a chat model downloaded
- OpenEMR with the REST and FHIR APIs and OAuth2 enabled, loaded with **synthetic** data and served over HTTPS (a private CA is supported)
- Python packages from `requirements.lock`
- Chromium via Playwright, only if you run the browser test
- Windows with PowerShell, only if you use the helper scripts. The service itself is plain Python.

## Setup

The checklist in [`SETUP-MANUAL.md`](docs/SETUP-MANUAL.md) is authoritative. In short:

```bash
cd src/cds-service
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.lock
cp .env.example .env                                 # then edit; never commit .env
```

1. **Register a confidential API client in OpenEMR** (Authorization Code, read-only scopes) and enable it in the admin UI. The registration request is in the manual.
2. **Fill in `.env`.** Required: `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OPENEMR_BASE_URL`, `OIDC_REDIRECT_URI` (must match the registration exactly). For a private CA set `OPENEMR_CA_BUNDLE`; do not disable TLS checks.
3. **Start LM Studio's server** with a model loaded. Set `LLM_BASE_URL` and `LLM_MODEL`.
4. **Pre-cache the embedding model** (needed for `APP_ENV=prod`, which runs offline):
   ```bash
   python scripts/precache_model.py
   ```
5. **Run** with a single worker:
   ```bash
   python -m uvicorn main:create_app --factory --host 127.0.0.1 --port 8080
   ```
6. Open <http://localhost:8080>, sign in through OpenEMR, and select a patient. After your first login, read your `user_id` from `/api/me` and put it in `ADMIN_USER_IDS` if you need the Admin role.

For plain-HTTP local development only, use `APP_ENV=dev` and `COOKIE_SECURE=false`.

### Upgrading from the earlier prototype

| Before | Now |
|---|---|
| `uvicorn main:app` | `uvicorn main:create_app --factory` |
| `OPENEMR_USERNAME` / `OPENEMR_PASSWORD` / `OPENEMR_CLIENT_*` (password grant) | removed; use `OIDC_CLIENT_ID` / `OIDC_CLIENT_SECRET` |
| `LMSTUDIO_BASE_URL` / `LMSTUDIO_MODEL` | `LLM_BASE_URL` / `LLM_MODEL` |
| `/cds-services` | not mounted |
| default port 8000 | default port 8080 in `.env.example` |

## API overview

| Method | Path | Role | Purpose |
|---|---|---|---|
| GET | `/health/live` | public | Liveness |
| GET | `/auth/login`, `/auth/callback` | public | OIDC sign-in |
| POST | `/auth/logout` | session | Sign out |
| GET | `/` | session | Chat UI (redirects to login without a session) |
| GET | `/api/me` | session | User id, role, CSRF token |
| GET | `/api/health` | session | OpenEMR, LLM and store checks, plus the configuration baseline |
| GET | `/api/patients?q=` | session | Search patients |
| GET | `/api/patients/{id}/summary` | session + patient authz | Chart summary |
| GET / POST | `/api/patients/{id}/rag`, `/sync` | session + patient authz | Index status / refresh |
| DELETE | `/api/patients/{id}/rag` | Admin | Delete the patient's indexes |
| GET | `/api/patients/{id}/conversations` | session + patient authz | Your saved conversations |
| GET | `/api/conversations/{id}`, `/export` | owner | Resume / export |
| DELETE | `/api/conversations/{id}` | Admin | Delete a conversation |
| POST | `/api/messages/{id}/report` | owner | Report a problem with an answer |
| GET | `/api/admin/problem-reports`, `/api/admin/audit` | Admin | Review |
| POST | `/api/chat` | session + patient authz | Streaming chat (server-sent events) |

Write requests need the `X-CSRF-Token` header.

## Testing and release gating

```bash
pip install -r requirements-dev.txt && python -m playwright install chromium
python -m pytest                       # 109 tests, no network needed
python eval/run_eval.py --runs 20      # needs LM Studio; writes reports/eval.json
python scripts/release_gate.py         # writes reports/traceability.md
```

`tests/trace.yaml` maps requirements to tests. `release_gate.py` is **expected to report BLOCKED** until a person supplies signed inspection records, the evaluation results, completed SOUP reviews and the remaining risk-file approvals. The evaluation scoring is heuristic, so a clinician must read the sample outputs. Re-run it whenever the model, prompt version or embedding model changes.

## Documentation

All documents in `docs/` are **unreviewed, unsigned drafts**. They illustrate an IEC 62304 / ISO 14971 approach and are not a claim of compliance.

| Document | Content |
|---|---|
| [`PRD-MVP.md`](docs/minimal-feature/PRD-MVP.md) | Product requirements, scope and intended use |
| [`SRS-MVP.md`](docs/minimal-feature/SRS-MVP.md) | Software requirements |
| [`SDD-MVP.md`](docs/minimal-feature/SDD-MVP.md) | Software design |
| [`RMP-MVP.md`](docs/minimal-feature/RMP-MVP.md) | Risk management plan, hazards, controls and open decisions |
| [`RMP-MVP.xlsx`](docs/minimal-feature/RMP-MVP.xlsx) | Risk Analysis worksheet |
| [`Threat-Analysis-MVP.md`](docs/minimal-feature/Threat-Analysis-MVP.md) | Cybersecurity Threat Model |
| [`Threat-Analysis-MVP.xlsx`](docs/minimal-feature/Threat-Analysis-MVP.xlsx) | Cybersecurity Threat Analysis worksheet |

## Limitations and security notes

- **Single process only.** Sessions, rate limits, the LLM queue and the authorization cache are in memory. Do not run several workers. A restart signs everyone out.
- **Access control depends on OpenEMR.** The per-patient check is only as strong as OpenEMR's FHIR authorization. Verify it with two users of different access. Roles that share an access class must have identical read access.
- **The model is not trusted.** Staying in scope depends on the prompt and the model, not on a hard filter. Verification covers numbers and dates only and cannot catch a wrong statement that contains neither.
- **Router data is as of the last sync.** It is not a live query.
- **Patient data is stored unencrypted by the app** in `data/app.db` and the per-patient indexes. Use full-disk encryption and restrict access to `data/`.
- **The audit log is not tamper-evident.** The hash columns are reserved but unused.
- **Attachment parsing timeouts** abandon the parse but cannot kill a stuck thread.
- **Latency and the queue defaults are unmeasured.**
- **Only Chromium** is covered by the browser test.
- **Not yet written:** the IEC 62304 development plan, unit-level design notes, integration and system test protocols, and the release record.

To report a vulnerability, see `SECURITY.md` once it is added. Do not open a public issue containing patient data or credentials.
## Screenshot
<img width="1911" height="840" alt="image" src="https://github.com/user-attachments/assets/1dc77ccc-c168-4715-bc74-14c483cf4da8" />


## License and third-party software

Add your own license for this code (Apache-2.0 or MIT are common choices). OpenEMR is a separate project under the GPL; this repository contains none of its code and only communicates with it through its public API. The LLM you load in LM Studio and the embedding model each carry their own licenses, and no model weights are included. Dependency licenses and versions are tracked in `src/cds-service/soup.yaml`. This project is not affiliated with or endorsed by OpenEMR.
