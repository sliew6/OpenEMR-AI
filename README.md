# OpenEMR Local AI Assistant

A local-first chat and clinical decision-support (CDS) assistant for [OpenEMR](https://www.open-emr.org/). It reads a patient's chart through OpenEMR's FHIR R4 API, indexes it with hybrid retrieval, and answers questions with a locally hosted LLM. All inference runs on your machine, so no patient data is sent to a cloud model.

> **Research prototype. Not for clinical use.** It has not been validated for accuracy or safety, it can produce wrong or incomplete answers, and it is not a medical device. Use it only with synthetic or de-identified data. See [Limitations](#limitations-and-security-notes).

## Features

- **Chart-grounded chat.** Streaming answers from a local model (via [LM Studio](https://lmstudio.ai/)), constrained by the prompt to the patient's records. The model is told to cite values, units, dates and sources, and to say when something is not in the chart.
- **Per-patient hybrid RAG.** Each patient gets an isolated SQLite database. Retrieval combines dense embeddings (`BAAI/bge-small-en-v1.5` through [fastembed](https://github.com/qdrant/fastembed), running on CPU) with SQLite FTS5/BM25 keyword search, merged with Reciprocal Rank Fusion.
- **Incremental sync.** Chart content is split into chunks and hashed. A re-sync embeds only new or changed chunks and removes ones that no longer exist.
- **Broad FHIR coverage.** Conditions, observations, medications, allergies, encounters, procedures, diagnostic reports and document references. Pagination is followed, and PDF, HTML and text attachments are decoded to searchable text.
- **Source transparency.** The UI shows which chart chunks were retrieved for each answer.
- **CDS Hooks service.** `GET /cds-services` and `POST /cds-services/ai-patient-brief` implement a `patient-view` hook that returns a card (`info`, `warning` or `critical`) whose structure is enforced with a JSON schema (Pydantic).
- **Single-page web UI.** Patient search, chart summary, RAG status and sync controls, and streaming chat.
- **Windows helper scripts** to run OpenEMR in containers, back it up and restore it, and launch the whole stack.

## Architecture

```
                 +---------------------------+
   Browser  ---> |  FastAPI service (:8000)  |
  (static UI)    |  main.py                  |
                 +------+-------------+------+
                        |             |
            OAuth2 +    |             |  OpenAI-compatible API
            FHIR R4     |             |
                        v             v
                 +-----------+   +-------------+
                 |  OpenEMR  |   |  LM Studio  |
                 |  (:8443)  |   |  (:1234)    |
                 +-----------+   +-------------+

   fhir_ingest.py : FHIR fetch, normalize, chunk, attachment text extraction
   rag_store.py   : per-patient SQLite (chunks + FTS5 + embeddings), hybrid search
```

Chat request flow:

1. The UI posts the conversation and the selected patient ID to `/api/chat`.
2. If the patient is not indexed yet, the service pulls the full chart from OpenEMR and builds the index.
3. The latest user question runs a hybrid search (dense plus BM25, fused with RRF) over that patient's chunks.
4. The service builds a system prompt from an active-chart snapshot plus the top-k retrieved chunks.
5. The model's reply streams back to the browser over server-sent events, along with the retrieved sources.

## Repository layout

```
src/cds-service/
  main.py          FastAPI app: OAuth2 token cache, FHIR client, chat and CDS endpoints
  fhir_ingest.py   FHIR parsing, chunking, pagination, attachment decoding
  rag_store.py     Per-patient SQLite store, embeddings, hybrid retrieval
  static/index.html  Single-page chat UI
scripts/
  start-ai-chat.ps1       Start LM Studio's server, load a model, run the FastAPI service
  start-openemr-wslc.ps1  Start the OpenEMR and MariaDB containers
  backup-openemr-wslc.ps1 / restore-openemr-wslc.ps1  Back up and restore OpenEMR data
```

## Requirements

- Python 3.11 or newer (the code uses modern type syntax)
- [LM Studio](https://lmstudio.ai/) with a chat model downloaded
- A running OpenEMR instance with the FHIR REST API and OAuth2 enabled, loaded with **synthetic** data
- Python packages: `fastapi`, `uvicorn`, `httpx`, `openai`, `pydantic`, `python-dotenv`, `pypdf`, `fastembed`, `numpy`
- Windows with PowerShell, only if you use the helper scripts. The service itself is plain Python and runs anywhere.

## Setup

### 1. Install

```bash
cd src
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install fastapi uvicorn httpx openai pydantic python-dotenv pypdf fastembed numpy
```

The embedding model downloads on first use and is cached under `src/cds-service/data/fastembed_cache`.

### 2. Register an OpenEMR API client

In OpenEMR, enable the REST/FHIR API and register an OAuth2 client with the scopes listed under `OPENEMR_SCOPES` below. The service authenticates with OAuth2's password grant using a service account, so enable that grant in OpenEMR's connector settings. Check OpenEMR's [API documentation](https://github.com/openemr/openemr/blob/master/API_README.md) for the steps in your version.

### 3. Configure

Create `src/cds-service/.env`. **Never commit this file.**

```ini
OPENEMR_BASE_URL=https://localhost:8443
OPENEMR_CLIENT_ID=<your client id>
OPENEMR_CLIENT_SECRET=<your client secret>
OPENEMR_USERNAME=<service account username>
OPENEMR_PASSWORD=<service account password>
LMSTUDIO_BASE_URL=http://localhost:1234/v1
LMSTUDIO_MODEL=<model id as shown in LM Studio>

# Optional
# OPENEMR_SCOPES=openid fhirUser api:fhir user/Patient.read user/Condition.read user/Observation.read user/MedicationRequest.read
# RAG_DATA_DIR=<where per-patient SQLite files are stored>
# FASTEMBED_MODEL=BAAI/bge-small-en-v1.5
```

The default scopes cover patient, condition, observation and medication reads. Ingesting allergies, encounters, procedures, reports and documents requires the matching `user/<Resource>.read` scopes. The service skips optional resource types that your scopes don't allow and reports them as warnings.

### 4. Run

Start LM Studio's local server with a model loaded, then:

```bash
cd src/cds-service
uvicorn main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. On Windows, `scripts/start-ai-chat.ps1` starts the LM Studio server, loads a model, and launches the service in one step.

## API overview

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Chat UI |
| GET | `/api/health` | Connectivity check for OpenEMR and LM Studio |
| GET | `/api/patients?q=` | Search patients by name |
| GET | `/api/patients/{id}/summary` | Live chart summary and RAG index status |
| POST | `/api/patients/{id}/sync` | Build or refresh the patient's retrieval index |
| GET / DELETE | `/api/patients/{id}/rag` | Index status / delete the patient's index |
| POST | `/api/chat` | Streaming chat (server-sent events) |
| GET | `/cds-services` | CDS Hooks discovery |
| POST | `/cds-services/ai-patient-brief` | CDS Hooks `patient-view` card |

## Limitations and security notes

This project is a local demo. Before using it with anything beyond synthetic data, be aware of these gaps:

- **No authentication or authorization on the API.** Anyone who can reach the port can query patient data through the service account. Bind to `127.0.0.1`, and add real authentication before any wider use.
- **One shared service account.** OpenEMR access is not scoped per user.
- **CORS allows all origins.**
- **TLS verification is disabled** for the OpenEMR connection, to accept a self-signed local certificate. Use a trusted certificate for anything non-local.
- **Patient data is stored in plaintext** in local SQLite files under the RAG data directory.
- **Default container credentials** in the helper scripts (such as the database root password) are for local demos only. Change them.
- **No clinical validation.** Answers depend on a small local model and on what was retrieved. The model can miss or misstate chart facts, and the CDS card is a demonstration, not a validated rule set.
- **Testing so far is manual**, using a handful of queries against synthetic data. There is no automated test or evaluation suite yet.

## Possible next steps

- Add authentication, per-user authorization and audit logging
- Build an evaluation set of questions with expected answers, and measure retrieval and answer accuracy
- Add automated tests and a `requirements.txt` or `pyproject.toml`
- Add citation checking, to verify that cited values appear in the retrieved chunks

## License and third-party software

Add your own license for this code (for example MIT or Apache-2.0). OpenEMR is a separate project under the GPL; this repository contains none of its code and only communicates with it through its public API. Models you load in LM Studio and the embedding model each carry their own licenses.
