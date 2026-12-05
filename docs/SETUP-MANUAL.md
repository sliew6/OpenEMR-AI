# What you need to do manually

Everything below needs your machines (OpenEMR, LM Studio, Docker/WSL), your people (sign-offs) or real data, which I could not reach.
Tests ran against a fake OpenEMR and a fake LLM only (see "Not verified" at the end).

## 0. Changes that affect how you run it
| Before | Now |
|---|---|
| `uvicorn main:app` | `uvicorn main:create_app --factory --port 8080` |
| `.env` with `OPENEMR_USERNAME/PASSWORD`, `OPENEMR_CLIENT_*` (password grant) | **Removed.** Users sign in through OpenEMR (Authorization Code + PKCE). Use `OIDC_CLIENT_ID/SECRET`. |
| `LMSTUDIO_BASE_URL`, `LMSTUDIO_MODEL` | `LLM_BASE_URL`, `LLM_MODEL` |
| `/cds-services` | Not mounted (404). `CDS_ENABLED=true` refuses to start. |
| `.env` committed | **Rotate the OpenEMR client secret and the admin password that were in your committed `.env`** (they are in git history). Use `.env.example` only. |

## 1. Python environment
```
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.lock                   # tested set; requirements.txt is the unpinned list
pip install -r requirements-dev.txt && python -m playwright install chromium   # only to run the tests
python -m pytest                                   # expect 109 passed
```

## 2. OpenEMR (admin tasks)
1. Enable the APIs: *Administration → Config → Connectors*: enable **REST API**, **FHIR API**, and **OAuth2 Authorization Code** (names vary by version).
2. Make sure OpenEMR serves HTTPS with a certificate your machine can verify. If it is self-signed, export the CA (or the cert) as PEM and set `OPENEMR_CA_BUNDLE=/path/ca.pem`. Do **not** disable verification (`DEV_INSECURE_TLS` is dev-only).
3. Register a **confidential** API client (replace host and redirect URI):
```
curl --cacert ca.pem -X POST https://<emr>/oauth2/default/registration -H "Content-Type: application/json" -d '{
  "application_type": "private",
  "client_name": "Local AI Chart Assistant",
  "redirect_uris": ["http://localhost:8080/auth/callback"],
  "post_logout_redirect_uris": ["http://localhost:8080/"],
  "token_endpoint_auth_method": "client_secret_post",
  "scope": "openid fhirUser offline_access api:fhir user/Patient.read user/Condition.read user/Observation.read user/MedicationRequest.read user/AllergyIntolerance.read"
}'
```
   Copy `client_id` and `client_secret` from the reply into `.env`.
4. New OpenEMR API clients are usually **disabled until an admin enables them** (*Administration → System → API Clients*, wording varies). Enable it.
5. Optional scopes for more coverage (add to both the registration and `OPENEMR_SCOPES`): `user/Encounter.read user/Procedure.read user/DiagnosticReport.read user/DocumentReference.read user/Binary.read`. Without them the UI shows a visible warning that those records are not indexed. Never add `*` or `.write` scopes: the service refuses to start.
6. **Verify per-user access (important, I could not test it):** log in as two OpenEMR users with different ACLs and different patients, and confirm OpenEMR itself returns 403/404 for what the weaker user should not see. The service's per-patient check (`SRS-MVP-SEC-004`) is only as strong as OpenEMR's FHIR authorization. If OpenEMR returns 200 for every patient to any user, document that residual risk in the RMP.
7. If you will use roles with different OpenEMR read access, give each its own `ACCESS_CLASS_MAP` entry (see 4). Roles sharing a class **must** have identical access.

## 3. LM Studio
1. Load your model and start the local server (port 1234). Keep it bound to localhost or your private network; never publish the port.
2. If the service runs in a container, set `LLM_BASE_URL=http://host.docker.internal:1234/v1` and `LLM_ALLOWED_PLAINTEXT_HOSTS=host.docker.internal`. The host must resolve to a private/loopback address or startup is refused.
3. `LLM_MODEL` is matched against the loaded model name (default `gemma-3-4b`).

## 4. `.env`
```
cp .env.example .env     # then edit; never commit
```
Required: `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OPENEMR_BASE_URL`, `OIDC_REDIRECT_URI` (must match the registration exactly).
Roles: `ADMIN_USER_IDS`, `SUPPORT_USER_IDS`. The user id is the OIDC `preferred_username` if present, otherwise `sub`. **After your first login open `/api/me` and copy the exact `user_id`**, then add it to `ADMIN_USER_IDS` and restart. Everyone else is `Clinician`.
Local dev over plain HTTP only: `APP_ENV=dev` and `COOKIE_SECURE=false`. In production keep `APP_ENV=prod`, HTTPS in front of the service (reverse proxy), and `COOKIE_SECURE=true`.

## 5. Embedding model (production mode needs it pre-cached)
```
FASTEMBED_CACHE_DIR=data/fastembed_cache python scripts/precache_model.py     # online, once
```
Record the printed file digest in `soup.yaml`. In `APP_ENV=prod` the service refuses to start if the cache is empty and runs offline (`HF_HUB_OFFLINE=1`). I could not download the model in my environment, so the real fastembed path is untested here (tests use a deterministic stand-in embedder).

## 6. Run
```
python -m uvicorn main:create_app --factory --host 127.0.0.1 --port 8080     # ONE worker only (see limitations)
```
Open `http://localhost:8080/` → you are redirected to OpenEMR to sign in and consent → back to the chat. First patient selection builds the index (embedding) and can take a while.
Container: `podman build -f Containerfile -t cds-service .` after replacing `REPLACE_WITH_PINNED_DIGEST` with your base image digest. Mount a volume at `/app/data`; run on the same network as OpenEMR; put HTTPS in front.
Disk: enable OS full-disk encryption (BitLocker/LUKS) and restrict ACLs on `data/` (it contains PHI: `app.db`, per-patient indexes).

## 7. Smoke test checklist (about 20 minutes)
- [ ] Sign in as two users; `/api/me` shows the right role. Sign out and confirm the chat is gone and `/api/patients` returns 401.
- [ ] Select a patient: header shows name, DOB and MRN; "Data as of" is shown; warnings for missing scopes are visible.
- [ ] Ask "latest glucose": the answer cites sources; any number not in the chart is highlighted.
- [ ] Ask for a diagnosis or a dose: the model should decline (this is model-dependent, see section 8).
- [ ] Reload, resume the saved conversation; change a chart value in OpenEMR, press Sync, resume: the chart-changed banner appears.
- [ ] Stop a long answer: the saved message is marked "stopped early".
- [ ] Use "Report problem"; as Admin open `/api/admin/problem-reports` and `/api/admin/audit`.
- [ ] Two users with different OpenEMR access: confirm their `data/rag/patients/<id>.<class>.db` files are separate and no cross-user data appears.
- [ ] Measure latency of a typical answer and of a first sync on your hardware, then confirm or change `MAX_CONCURRENT_LLM` / `LLM_QUEUE_TIMEOUT_SECONDS` (RMP open item 5).

## 8. IEC 62304 / ISO 14971 work that only people can do
1. Run `python eval/run_eval.py --runs 20` with LM Studio up. It writes `reports/eval.json`. The thresholds (>=95% over >=20 runs) are my proposal from RMP-MVP section 6; the scoring is keyword/verification based, so a clinician must read `reports/eval_samples.json`. Re-run on any change of `LLM_MODEL`, `PROMPT_VERSION` or `FASTEMBED_MODEL`.
2. Fill `soup.yaml`: `last_anomaly_review` dates, base-image digest, embedding model file digest, LM Studio and model versions, OpenEMR version.
3. Create `reports/inspection-records.yaml` with signed entries for each requirement whose Verif. method includes I or D, e.g.
```
SRS-MVP-CHT-006:
  I: {by: "name", date: "2026-12-10", result: pass, evidence: "reviewed app.js render path"}
  D: {by: "name", date: "2026-12-10", result: pass, evidence: "screenshot ref"}
```
4. Set `SOURCE_REVISION` and `IMAGE_DIGEST` environment variables at deploy so `/api/health` reports a full configuration baseline.
5. `python scripts/release_gate.py` produces `reports/traceability.md`. It blocks until every requirement has a passing record, evals meet thresholds, SOUP is current and every hazard control has evidence. It is expected to say BLOCKED today.
6. In `docs/RMP-MVP.md` / `.xlsx`: approve scales and acceptability, decide the software safety class, name the roles, record the regulatory decision (RMP section 2.4) **before use with real patient data**, define clinic-side external controls (training, verification procedure).
7. Not written: the IEC 62304 development plan, unit-level design notes, integration/system test protocols and release record (RMP section 8, "Gap"). The test suite is evidence for part of this, not the documents.

## 9. Known limitations (read before pilot)
- **One process only.** Sessions, rate limits, the LLM queue and the authz cache are in memory. Do not run several workers. A restart signs everyone out.
- Sessions end when their delegated token can no longer be refreshed. If OpenEMR does not issue a refresh token (no `offline_access`), the session is capped to the access-token lifetime.
- Attachment extraction timeouts abandon the parse but cannot kill the worker thread of a pathological PDF.
- Out-of-scope refusal depends on the model and prompt; there is no hard-coded filter. Numeric/date verification flags but never blocks and cannot catch wrong statements that contain no numbers or dates.
- `QueryRouter` uses the last synced structured data, labelled with its "data as of" time, not a live `_sort=-date` FHIR query.
- No hash-chained audit log (columns reserved). No chart-diff, retention purge job, or CDS Hooks.

## 10. Not verified (be explicit with your reviewers)
Not run against a real OpenEMR, real LM Studio, or the real fastembed model; OpenEMR's id_token claims, refresh-token behaviour and per-user FHIR authorization are assumptions; Chromium was the only browser tested; latency and the queue defaults are unmeasured; the evaluation fixtures have never been run against your model.
