# MediScan AI

An educational medical-report assistance prototype. It extracts text from PDFs and report images, compares clearly extracted numeric results with reference ranges printed on the report, saves extracted results and conversations to authenticated patient accounts, and can answer questions using retrieved MedlinePlus source notes and a Hugging Face Inference API model.

**It is not a medical device.** OCR and extraction may be incorrect. An out-of-range marker is not a diagnosis; the system does not prescribe or recommend treatment. Patients should verify values against the original report and consult a qualified healthcare professional.

## Run with Docker Compose

Requirements: Docker Desktop with the Compose plugin, plus a Hugging Face account and an Inference Providers token.

1. Copy the example environment file:

   ```powershell
   Copy-Item .env.example .env
   ```
2. Edit `.env`. Set distinct random values for `SECRET_KEY` and `POSTGRES_PASSWORD`; add your Hugging Face token to `HF_TOKEN`. Keep `.env` private and never commit it. Generate app/database secrets with:

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

   Run this twice, once for each secret. `HF_MODEL_ID` can be changed to a model available to your Hugging Face Inference Providers account.
3. Build and start the web app, PostgreSQL, and Redis:

   ```powershell
   docker compose up --build
   ```
4. Visit <http://127.0.0.1:8000>, create an account, and upload a supported report.
5. Stop with `Ctrl+C`. `docker compose down` stops the services; the named database volume remains until explicitly removed.

## Local development

Install Python 3.12+, install Tesseract OCR for your operating system, and add its executable to `PATH`. Then:

```powershell
python -m pip install -r requirements.txt
$env:HF_TOKEN = "your Hugging Face token"
python server.py
```

Open <http://127.0.0.1:8000>. Local development uses SQLite in the ignored `instance` folder. To exercise text extraction without LLM access, tests mock the Hugging Face API. For actual chat answers, `HF_TOKEN` must have Hugging Face Inference Providers access.

## End-to-end workflow

1. A patient registers or signs in.
2. The patient uploads a PDF, PNG, or JPEG (maximum 10 MB; PDFs up to 12 pages).
3. PyMuPDF extracts embedded PDF text. Scanned PDFs and images use Tesseract OCR.
4. Conservative line-based extraction looks for a test name, numeric result, unit, and an explicit two-sided reference range on the same text line. Only clearly extracted ranges are compared; unsupported layouts and values remain unflagged.
5. The patient sees a summary, table, and range visualization. Markers compare values to the range printed on that report; they are not clinical interpretations.
6. The original upload is discarded after processing. The database retains the filename, extraction method, summary, and structured results, associated with that patient's account. Patients can revisit, download a JSON summary, or delete saved results.
7. For chat, the patient chooses a saved report if relevant and must check an explicit consent box. The question and selected extracted values (never the original file) are sent to Hugging Face Inference API. The app retrieves relevant built-in MedlinePlus source notes and asks the model to ground its answer in those notes with citations. Chat answers and questions are saved per account and can be cleared.

## Data and external processing

- **Persisted in PostgreSQL/SQLite:** account email and password hash; per-account chat questions/replies; and per-account extracted report results, filename, method, summary, and timestamp.
- **Not persisted:** original report files or full OCR/PDF text.
- **Sent to Hugging Face:** only after the patient checks the consent box, the chat question and optionally selected report's extracted values/summary. This is external processing of sensitive health information. Review Hugging Face's current terms, privacy settings, model provider, and retention policy before use; this prototype does not provide a regulated healthcare data-processing agreement.
- Hugging Face API tokens belong in server-side environment variables only. Never place them in frontend JavaScript.
- Built-in RAG source notes link to MedlinePlus laboratory test information. Source retrieval is a small curated prototype, not a comprehensive or continuously updated medical knowledge base.

## API

- `GET /api/health` — app/database health.
- `GET /api/csrf` — browser CSRF token.
- `GET /api/me`, `POST /api/register`, `POST /api/login`, `POST /api/logout` — account/session APIs.
- `POST /api/reports` — authenticated multipart upload with one `report` file; performs extraction and saves only structured results.
- `GET /api/reports` — current patient's report history.
- `GET /api/reports/<id>` — one report belonging to the current patient.
- `GET /api/reports/<id>/download` — downloads the extracted result summary as JSON.
- `DELETE /api/reports/<id>` — deletes a saved report record.
- `POST /api/chat` — authenticated JSON `{ "message": "...", "reportId": 1, "externalProcessingConsent": true }`.
- `GET /api/chat/history`, `DELETE /api/chat/history` — current patient's saved conversations and clear-history action.

All browser POST/DELETE requests require `X-CSRFToken` from `/api/csrf`. Report endpoints enforce account ownership.

## Deployment

Compose binds the web port to `127.0.0.1` for local use. For a hosted environment, use HTTPS behind a trusted reverse proxy, set `APP_ENV=production`, supply strong unique secrets, and use private managed PostgreSQL/Redis services. Configure backups, access logging that avoids health contents, retention/deletion processes, monitoring, and an appropriate privacy/security review before accepting real patient information. The Compose database volume retains extracted health information until deleted or backed up data expires.

## Tests

```powershell
python -m unittest discover -s tests -v
```
