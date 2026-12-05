# OpenEMR Local AI Chart Assistant (MVP build)

Read-only chart assistant on OpenEMR FHIR R4 with a local LLM and per-patient RAG. Implements `docs/SRS-MVP.md`
(governed by `docs/PRD-MVP.md` and the risk file `docs/RMP-MVP.md` / `.xlsx`). **Start with `SETUP-MANUAL.md`.**

| File | Role |
|---|---|
| `config.py` | Settings and fail-fast startup validation |
| `auth.py`, `openemr.py` | OIDC Auth Code + PKCE, server-side sessions, CSRF, roles, rate limits; FHIR client using the user's token |
| `app_store.py` | `app.db`: conversations, messages + provenance, audit, problem reports |
| `pipeline.py` | LLM queue, QueryRouter, FindingsProvider, PromptBuilder, flag-only verification |
| `fhir_ingest.py`, `rag_store.py`, `sync_service.py` | Fetch/filter/chunk, per-patient per-access-class index, stale-while-revalidate sync |
| `main.py` | App factory and endpoints (`uvicorn main:create_app --factory`) |
| `static/` | CSP-safe UI (no inline script/style/handlers) |
| `tests/`, `eval/`, `scripts/release_gate.py` | 109 automated tests; model-behaviour fixtures; traceability and release gate |

Intended use: retrieve, summarize and cite what is recorded in the selected patient's chart. It does not diagnose, recommend treatment or dosing, assess interactions or care gaps, triage, alert, or write to the chart. Regulatory status is not determined (RMP-MVP section 2.4).
