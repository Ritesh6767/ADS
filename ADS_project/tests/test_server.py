import io
import json
import os
import unittest
from unittest.mock import patch

import fitz
from PIL import Image
from server import create_app, db
from medical import extract_lab_results, generate_grounded_answer, retrieve_sources


class MediScanApiTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(
            {
                "TESTING": True,
                "WTF_CSRF_ENABLED": False,
                "SQLALCHEMY_DATABASE_URI": "sqlite://",
                "RATELIMIT_ENABLED": False,
            }
        )
        self.client = self.app.test_client()
        with self.app.app_context():
            db.drop_all()
            db.create_all()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def register(self, email="person@example.com", password="correct-horse-battery"):
        return self.client.post("/api/register", json={"email": email, "password": password})

    def sample_pdf(self):
        document = fitz.open()
        page = document.new_page()
        page.insert_text((40, 60), "Hemoglobin 11.2 g/dL 12.0 - 15.5")
        page.insert_text((40, 80), "WBC 7,200 cells/uL 4,000 - 11,000")
        content = document.tobytes()
        document.close()
        return content

    def test_register_login_logout_and_protected_chat(self):
        self.assertEqual(self.client.post("/api/chat", json={"message": "glucose"}).status_code, 401)

        response = self.register()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["email"], "person@example.com")
        self.assertEqual(self.client.get("/api/me").json["authenticated"], True)
        with patch("server.generate_grounded_answer", return_value="Hemoglobin carries oxygen [1]."):
            answer = self.client.post(
                "/api/chat",
                json={"message": "hemoglobin", "externalProcessingConsent": True},
            )
        self.assertEqual(answer.status_code, 200)
        self.assertIn("[1]", answer.json["answer"])
        self.assertTrue(answer.json["sources"])
        self.assertEqual(self.client.post("/api/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/me").json["authenticated"], False)

        login = self.client.post(
            "/api/login",
            json={"email": "PERSON@example.com", "password": "correct-horse-battery"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self.client.post("/api/logout").status_code, 200)

    def test_registration_validation_and_duplicate_account(self):
        self.assertEqual(self.register(password="short").status_code, 400)
        self.assertEqual(self.register(email="invalid").status_code, 400)
        self.assertEqual(self.register().status_code, 201)
        self.assertEqual(self.register(email="PERSON@example.com").status_code, 409)
        self.assertEqual(
            self.client.post("/api/login", json={"email": "person@example.com", "password": "wrong"}).status_code,
            401,
        )

    def test_chat_history_is_saved_per_account_and_can_be_cleared(self):
        self.assertEqual(self.client.get("/api/chat/history").status_code, 401)
        self.register()
        with patch("server.generate_grounded_answer", return_value="Hemoglobin carries oxygen [1]."):
            response = self.client.post(
                "/api/chat",
                json={"message": "What does hemoglobin do?", "externalProcessingConsent": True},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("createdAt", response.json)

        history = self.client.get("/api/chat/history")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(len(history.json["entries"]), 1)
        self.assertEqual(history.json["entries"][0]["question"], "What does hemoglobin do?")
        self.assertIn("carries oxygen", history.json["entries"][0]["answer"])

        self.client.post("/api/logout")
        self.register(email="another@example.com")
        self.assertEqual(self.client.get("/api/chat/history").json["entries"], [])
        self.client.post("/api/logout")
        self.client.post("/api/login", json={"email": "person@example.com", "password": "correct-horse-battery"})

        cleared = self.client.delete("/api/chat/history")
        self.assertEqual(cleared.status_code, 200)
        self.assertTrue(cleared.json["cleared"])
        self.assertEqual(self.client.get("/api/chat/history").json["entries"], [])

    def test_report_upload_validates_signature_and_requires_authentication(self):
        self.assertEqual(
            self.client.post(
                "/api/reports",
                data={"report": (io.BytesIO(self.sample_pdf()), "sample.pdf")},
            ).status_code,
            401,
        )
        self.register()

        valid = self.client.post(
            "/api/reports",
            data={"report": (io.BytesIO(self.sample_pdf()), "sample.pdf")},
        )
        self.assertEqual(valid.status_code, 201)
        self.assertIn("original file was discarded", valid.json["message"])
        self.assertEqual(len(valid.json["report"]["results"]), 2)
        self.assertEqual(valid.json["report"]["results"][0]["flag"], "low")
        self.assertEqual(len(self.client.get("/api/reports").json["reports"]), 1)

        invalid = self.client.post(
            "/api/reports",
            data={"report": (io.BytesIO(b"not a PDF"), "sample.pdf")},
        )
        self.assertEqual(invalid.status_code, 400)

    def test_report_history_download_delete_and_access_isolation(self):
        self.register()
        created = self.client.post(
            "/api/reports",
            data={"report": (io.BytesIO(self.sample_pdf()), "private.pdf")},
        )
        report_id = created.json["report"]["id"]
        self.assertEqual(self.client.get(f"/api/reports/{report_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/reports/{report_id}/download").status_code, 200)

        self.client.post("/api/logout")
        self.register(email="another@example.com")
        self.assertEqual(self.client.get(f"/api/reports/{report_id}").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/reports/{report_id}").status_code, 404)

        self.client.post("/api/logout")
        self.client.post("/api/login", json={"email": "person@example.com", "password": "correct-horse-battery"})
        self.assertEqual(self.client.delete(f"/api/reports/{report_id}").status_code, 200)
        self.assertEqual(self.client.get("/api/reports").json["reports"], [])

    def test_chat_requires_external_processing_consent(self):
        self.register()
        response = self.client.post("/api/chat", json={"message": "What does glucose mean?"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/api/chat/history").json["entries"], [])

    def test_missing_huggingface_configuration_is_reported_without_saving_chat(self):
        self.register()
        with patch.dict(os.environ, {"HF_TOKEN": ""}):
            response = self.client.post(
                "/api/chat",
                json={"message": "What does glucose mean?", "externalProcessingConsent": True},
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("HF_TOKEN", response.json["error"])
        self.assertEqual(self.client.get("/api/chat/history").json["entries"], [])

    def test_lab_range_flags_and_trusted_source_retrieval(self):
        results = extract_lab_results(
            "Hemoglobin 11.2 g/dL 12.0 - 15.5\nWBC 7,200 cells/uL 4,000 - 11,000"
        )
        self.assertEqual([item["status"] for item in results], ["below", "within"])
        self.assertEqual(results[0]["unit"], "g/dL")
        sources = retrieve_sources("What does hemoglobin mean?")
        self.assertTrue(any("Complete Blood Count" in source["title"] for source in sources))
        self.assertTrue(all(source["url"].startswith("https://medlineplus.gov/") for source in sources))

    def test_huggingface_answer_includes_citable_retrieved_sources(self):
        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.close()

        sources = retrieve_sources("hemoglobin")
        response = FakeResponse(
            json.dumps({"choices": [{"message": {"content": "Hemoglobin carries oxygen."}}]}).encode()
        )
        with patch.dict(os.environ, {"HF_TOKEN": "test-token", "HF_MODEL_ID": "test/model"}), patch(
            "medical.urlopen", return_value=response
        ) as hf_request:
            answer = generate_grounded_answer("What does hemoglobin do?", None, sources)
        self.assertIn("[1]", answer)
        self.assertIn("https://medlineplus.gov/", answer)
        self.assertIn("Bearer test-token", hf_request.call_args.args[0].headers.values())

    def test_image_ocr_processing_persists_only_extracted_results(self):
        self.register()
        image_bytes = io.BytesIO()
        Image.new("RGB", (100, 100), color="white").save(image_bytes, format="PNG")
        image_bytes.seek(0)
        with patch("pytesseract.image_to_string", return_value="Glucose 105 mg/dL 70 - 99"):
            response = self.client.post(
                "/api/reports",
                data={"report": (image_bytes, "glucose.png")},
            )
        self.assertEqual(response.status_code, 201)
        report_id = response.json["report"]["id"]
        self.assertEqual(response.json["report"]["extractionMethod"], "Tesseract OCR")
        self.assertEqual(response.json["report"]["results"][0]["flag"], "high")
        with self.app.app_context():
            from server import ReportRecord

            record = db.session.get(ReportRecord, report_id)
            self.assertNotIn("Glucose 105 mg/dL", record.results_json)
            self.assertIn('"name": "Glucose"', record.results_json)

    def test_static_page_health_and_security_headers(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("account-dialog", page.get_data(as_text=True))
        page.close()
        self.assertEqual(self.client.get("/api/health").json["status"], "ok")
        self.assertEqual(page.headers["X-Frame-Options"], "DENY")
        self.assertIn("default-src 'self'", page.headers["Content-Security-Policy"])

    def test_csrf_protection_rejects_missing_token_and_accepts_valid_token(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.register().status_code, 400)

        token = self.client.get("/api/csrf").json["token"]
        response = self.client.post(
            "/api/register",
            json={"email": "person@example.com", "password": "correct-horse-battery"},
            headers={"X-CSRFToken": token},
        )
        self.assertEqual(response.status_code, 201)


if __name__ == "__main__":
    unittest.main()
