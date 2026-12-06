# Setup guide

How to get the OpenEMR Local AI Chart Assistant running on your own machine.

> **Research and education only. Not for clinical use.** Use it only with synthetic or de-identified data, against an OpenEMR you control. It has not been validated for accuracy or safety and is not a medical device.

## What you need
- Python 3.11 or newer
- A running **OpenEMR** you administer, with the REST and FHIR APIs and OAuth2 enabled, served over HTTPS and loaded with **synthetic** patients
- **[LM Studio](https://lmstudio.ai/)** with a chat model downloaded
- A web browser, and about 1 GB of disk for the embedding model and indexes

You will create three things yourself: an API client in your OpenEMR, a `.env` file with its credentials, and a local copy of the embedding model. Nothing is shared or pre-configured.

## 1. Install
```bash
cd src/cds-service
python -m venv .venv
. .venv/bin/activate                  # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.lock
```
Optional, to run the tests: `python -m pip install -r requirements-dev.txt && python -m playwright install chromium && python -m pytest` (111 tests, no network needed).

## 2. Check your OpenEMR
1. Enable the **REST API**, **FHIR API** and **OAuth2** (*Administration → Config → Connectors*; exact names vary by version).
2. OpenEMR must use HTTPS. If its certificate is self-signed, export the CA certificate as a PEM file; you will point `OPENEMR_CA_BUNDLE` at it. Please don't turn certificate checking off.

## 3. Choose a port, then register an API client in OpenEMR

### 3a. Choose the port
This guide uses **8080**. Port 8080 is often already taken on a PC (other dev tools, proxies, containers). If so, uvicorn fails with an error like `[WinError 10048] only one usage of each socket address`. Check, and pick another port such as **8090** if it's busy:
```powershell
Get-NetTCPConnection -LocalPort 8080 -State Listen      # Windows PowerShell: any output = the port is in use
```
```bash
lsof -i :8080                                            # macOS / Linux: any output = the port is in use
```
Don't stop a process you don't recognise just to free the port. Use another one.

**The port appears in three places and they must all match:**
1. the redirect URIs in `register.json` (step 3b),
2. `OIDC_REDIRECT_URI` in `.env` (step 4),
3. the `--port` you start the service with (step 7).

Below, replace `8080` with your port wherever it appears. If you change the port after registering, you must register a new client or edit the existing client's redirect URI in OpenEMR.

### 3b. Create the registration file
Create a file named `register.json` in the folder you are working in (`src/cds-service`). Any plain-text editor works (for example Notepad: *Save as*, set "Save as type" to *All files*, and name it `register.json` so it doesn't become `register.json.txt`). Or create it from PowerShell:
```powershell
@'
{
  "application_type": "private",
  "client_name": "Local AI Chart Assistant",
  "redirect_uris": ["http://localhost:8080/auth/callback"],
  "post_logout_redirect_uris": ["http://localhost:8080/"],
  "token_endpoint_auth_method": "client_secret_post",
  "scope": "openid fhirUser offline_access api:fhir user/Patient.read user/Condition.read user/Observation.read user/MedicationRequest.read user/AllergyIntolerance.read user/Encounter.read user/Procedure.read user/DiagnosticReport.read user/DocumentReference.read user/Binary.read"
}
'@ | Set-Content -Encoding utf8 register.json
```
On macOS/Linux, `cat > register.json` with the same JSON, or any editor. Change `8080` in the two URIs if you chose another port.

### 3c. Send it to OpenEMR
One line. It works the same in PowerShell, cmd and bash. On Windows use `curl.exe`, because plain `curl` in PowerShell is a different command:
```
curl.exe -X POST https://<your-openemr>/oauth2/default/registration -H "Content-Type: application/json" -d "@register.json" --cacert ca.pem
```
Use `--cacert ca.pem` for a private CA, or drop it if OpenEMR has a publicly trusted certificate. For a throwaway local test OpenEMR with a self-signed certificate you can use `-k` instead, which skips certificate checking.

### 3d. Save the result and enable the client
The reply is JSON containing `client_id` and `client_secret`. **Copy only the value, without the surrounding quotes or the trailing comma**, into `.env` in step 4. A stray quote makes OpenEMR answer `invalid_client`, and the service now refuses to start if it sees one.

New clients are usually **disabled until an administrator enables them**: open *Administration → System → API Clients*, open the client, and tick **Is Enabled** (and check **Is Confidential** is ticked and `authorization_code` is among the allowed grant types). Save. Registering again creates a second client, so disable or delete earlier attempts to avoid mixing up ids.

To also index encounters, procedures, reports and documents, add `user/Encounter.read user/Procedure.read user/DiagnosticReport.read user/DocumentReference.read user/Binary.read` to the `scope` in `register.json` **and** to `OPENEMR_SCOPES` in `.env`. Without them the app still works and shows a warning listing which record types are not indexed. Write scopes are rejected at startup.

## 4. Create your `.env`
```bash
cp .env.example .env          # Windows: copy .env.example .env
```
Open `.env` and set at least:

| Setting | What to put |
|---|---|
| `OPENEMR_BASE_URL` | the HTTPS address of your OpenEMR |
| `OPENEMR_CA_BUNDLE` | path to your CA PEM file, only for a self-signed or private certificate |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | from step 3d, the bare values with no quotes, commas or spaces |
| `OIDC_REDIRECT_URI` | exactly the redirect URI you registered, including your port, e.g. `http://localhost:8080/auth/callback` |
| `LLM_MODEL` | the model name shown in LM Studio |

`.env` holds a secret. It is git-ignored: never commit it or post it. Values set as real environment variables override the file. The service refuses to start, with a message naming the problem, if a required value is missing or unsafe.

*Trying it quickly over plain http on your own machine?* Set `APP_ENV=dev` and `COOKIE_SECURE=false`. Don't do this anywhere else.

## 5. Start LM Studio
You can use the LM Studio app (Developer tab, then start the server) or its command-line tool, `lms`. If `lms` isn't found, run LM Studio once and then `~/.lmstudio/bin/lms bootstrap` (Windows: `%USERPROFILE%\.lmstudio\bin\lms.exe bootstrap`), then open a new terminal.

```bash
lms ls                          # list downloaded models; copy the exact name you want
lms server start --port 1234    # start the local server
lms load <model-name>           # load it, e.g.  lms load gemma-3-4b
lms ps                          # confirm the model is loaded
lms server status               # confirm the server is running
```
Set `LLM_MODEL` in `.env` to the model name shown by `lms ls`/`lms ps`. To stop later: `lms server stop`.

Keep the server on `localhost` or a private network: it has no authentication. If you run this service in a container, set `LLM_BASE_URL=http://host.docker.internal:1234/v1` and `LLM_ALLOWED_PLAINTEXT_HOSTS=host.docker.internal`.

Quick test that the server answers: `curl http://localhost:1234/v1/models` should list your model.

## 6. Download the embedding model
```bash
python scripts/precache_model.py      # needs internet once
```
This saves `BAAI/bge-small-en-v1.5` under `data/fastembed_cache`. With `APP_ENV=prod` the service runs offline and will refuse to start if this cache is empty.

## 7. Run
```bash
python -m uvicorn main:create_app --factory --host 127.0.0.1 --port 8080
```
Use the port you chose in step 3a (for example `--port 8090`) and open that port in the browser. If the start fails with `10048` or "address already in use", the port is taken: choose another port and update steps 3b, 4 and 7 to match.
Run **one worker only**; sessions and queues live in memory. Open <http://localhost:8080> (or your port). You are sent to OpenEMR to sign in and consent, then back to the chat. The first time you select a patient, the chart is indexed, which can take a while.

To get the **Admin** role (problem reports, audit log, deleting indexes), sign in once, open `/api/me` on your port, e.g. <http://localhost:8080/api/me>,, copy your `user_id` (it may be a UUID, not your username), put it in `ADMIN_USER_IDS` in `.env`, and restart.

## 8. Quick check that it works
- You can sign in, select a synthetic patient, and see their name, date of birth and a "data as of" time.
- Ask "What is the latest glucose?" The answer lists its sources, and any number not found in the chart is highlighted.
- Ask for a diagnosis or a dose. The assistant should decline. How well it declines depends on your model.
- Select a patient, ask a question, switch to another patient and back: your last conversation with that patient reopens automatically. "New Chat" starts a fresh one.
- Sign out: `/api/patients` should now return 401.

## Troubleshooting
| Symptom | Likely cause |
|---|---|
| Service exits at start with a configuration error | Read the message; it names the setting. Common: placeholder client id/secret, non-HTTPS OpenEMR in prod, empty embedding cache. |
| `.env` seems ignored | It must sit in the same folder as `main.py` (`src/cds-service`) and be named exactly `.env`. Or set `DOTENV_PATH` to its location. |
| Redirected to OpenEMR, then an error | `OIDC_REDIRECT_URI` doesn't exactly match the registration (check the port), or the client is not enabled yet. |
| `invalid_client` on the OpenEMR page | The client id in `.env` is wrong (often a stray `"` or `,` copied from the JSON reply), or the client is not enabled. |
| `[WinError 10048]` / address already in use | The port is taken. Pick another (step 3a), and update the redirect URI in the registration and `.env`. |
| Certificate verification error | Set `OPENEMR_CA_BUNDLE` to your CA PEM. |
| "OpenEMR is unavailable or access was denied" | OpenEMR is down, or your OpenEMR user can't read that patient. |
| No answer / "Model busy" | LM Studio server not running or the model not loaded; check `LLM_BASE_URL` and `LLM_MODEL` at `/api/health`. |
| Record types missing | The matching `user/<Resource>.read` scope isn't in both the registration and `OPENEMR_SCOPES`. |

## Limits to know about
- One process only. A restart signs everyone out.
- Whether a user can see a given patient is decided by **your OpenEMR's** access control, which the app relies on and cannot improve.
- Patient data is written unencrypted to `data/`. Use full-disk encryption and restrict access to that folder.
- The assistant can be wrong. Check answers against the chart.
- Running behind a public address needs a reverse proxy with HTTPS in front.

Questions about the design are answered in `docs/SDD-MVP.md`. Compliance and release work for maintainers is in `docs/MAINTAINERS.md`.
