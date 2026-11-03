import json
import logging
import os
import re
from datetime import timedelta
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, session
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFError, CSRFProtect, generate_csrf
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix

from medical import (
    MedicalProcessingError,
    analyze_report,
    citations_from_answer,
    generate_grounded_answer,
    retrieve_sources,
)


ROOT = Path(__file__).resolve().parent
MAX_MESSAGE_LENGTH = 180
MAX_UPLOAD_SIZE = 10 * 1024 * 1024
MAX_REQUEST_SIZE = MAX_UPLOAD_SIZE + 64 * 1024
EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")

REPORT_SIGNATURES = {
    ".pdf": (b"%PDF-", "application/pdf"),
    ".png": (b"\x89PNG\r\n\x1a\n", "image/png"),
    ".jpg": (b"\xff\xd8\xff", "image/jpeg"),
    ".jpeg": (b"\xff\xd8\xff", "image/jpeg"),
}

db = SQLAlchemy()
csrf = CSRFProtect()
login_manager = LoginManager()
limiter = Limiter(key_func=get_remote_address)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.now())

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class ChatEntry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    question = db.Column(db.String(MAX_MESSAGE_LENGTH), nullable=False)
    answer = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.now(), index=True)


class ReportRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    summary = db.Column(db.Text, nullable=False)
    extraction_method = db.Column(db.String(40), nullable=False)
    results_json = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.now(), index=True)

    def to_dict(self):
        return {
            "id": self.id,
            "filename": self.filename,
            "summary": self.summary,
            "extractionMethod": self.extraction_method,
            "results": json.loads(self.results_json),
            "createdAt": self.created_at.isoformat(),
        }


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def validate_report(filename, data):
    suffix = Path(filename).suffix.lower()
    signature = REPORT_SIGNATURES.get(suffix)
    if signature is None:
        raise RequestError(415, "Choose a PDF, PNG, or JPEG report.")
    if not data:
        raise RequestError(400, "The selected file is empty.")
    if len(data) > MAX_UPLOAD_SIZE:
        raise RequestError(413, "Files must be 10 MB or smaller.")
    expected_signature, content_type = signature
    if not data.startswith(expected_signature):
        raise RequestError(400, "The file contents do not match its extension.")
    return content_type


def create_app(test_config=None):
    app = Flask(__name__, static_folder=None)
    production = os.environ.get("APP_ENV", "development").lower() == "production"
    secret_key = os.environ.get("SECRET_KEY")
    if production and (not secret_key or len(secret_key) < 32):
        raise RuntimeError("Set SECRET_KEY to a random value of at least 32 characters in production.")

    database_url = os.environ.get("DATABASE_URL", "sqlite:///mediscan.db")
    if database_url.startswith("postgres://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgres://") :]
    elif database_url.startswith("postgresql://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgresql://") :]

    app.config.update(
        SECRET_KEY=secret_key or "local-development-key-change-before-deployment",
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=MAX_REQUEST_SIZE,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=production,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        WTF_CSRF_TIME_LIMIT=12 * 60 * 60,
        RATELIMIT_STORAGE_URI=os.environ.get("RATELIMIT_STORAGE_URI", "memory://"),
    )
    if test_config:
        app.config.update(test_config)

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    limiter.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'self'; form-action 'self'; "
            "frame-ancestors 'none'; object-src 'none'",
        )
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        return jsonify(error="Your session token expired. Refresh the page and try again."), 400

    @login_manager.unauthorized_handler
    def handle_unauthorized():
        return jsonify(error="Authentication required. Sign in to continue."), 401

    @app.errorhandler(413)
    def handle_request_too_large(_error):
        return jsonify(error="The request is too large. Files must be 10 MB or smaller."), 413

    @app.errorhandler(RequestError)
    def handle_request_error(error):
        return jsonify(error=str(error)), error.status

    @app.errorhandler(MedicalProcessingError)
    def handle_medical_processing_error(error):
        return jsonify(error=str(error)), error.status

    @app.get("/")
    @app.get("/index.html")
    def index():
        return send_from_directory(ROOT, "index.html")

    @app.get("/app.js")
    @app.get("/styles.css")
    def static_assets():
        return send_from_directory(ROOT, request.path.lstrip("/"))

    @app.get("/api/health")
    def health():
        try:
            db.session.execute(text("SELECT 1"))
        except Exception:
            app.logger.exception("Database health check failed")
            return jsonify(status="unavailable"), 503
        return jsonify(status="ok")

    @app.get("/api/csrf")
    def csrf_token():
        return jsonify(token=generate_csrf())

    @app.get("/api/me")
    def me():
        if not current_user.is_authenticated:
            return jsonify(authenticated=False)
        return jsonify(authenticated=True, email=current_user.email)

    @app.post("/api/register")
    @limiter.limit("5 per hour")
    def register():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error="Send email and password as JSON."), 400
        email = payload.get("email")
        password = payload.get("password")
        if not isinstance(email, str) or not isinstance(password, str):
            return jsonify(error="Email and password are required."), 400
        email = email.strip().lower()
        if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
            return jsonify(error="Enter a valid email address."), 400
        if len(password) < 12 or len(password) > 128:
            return jsonify(error="Use a password between 12 and 128 characters."), 400
        if User.query.filter_by(email=email).first() is not None:
            return jsonify(error="An account with that email already exists."), 409

        user = User(email=email)
        user.set_password(password)
        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return jsonify(error="An account with that email already exists."), 409
        except Exception:
            db.session.rollback()
            app.logger.exception("Account creation failed")
            return jsonify(error="The account could not be created. Please try again."), 500
        login_user(user, remember=False, fresh=True)
        session.permanent = True
        return jsonify(authenticated=True, email=user.email), 201

    @app.post("/api/login")
    @limiter.limit("10 per minute")
    def login():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error="Send email and password as JSON."), 400
        email = payload.get("email")
        password = payload.get("password")
        if not isinstance(email, str) or not isinstance(password, str):
            return jsonify(error="Email and password are required."), 400
        user = User.query.filter_by(email=email.strip().lower()).first()
        if user is None or not user.check_password(password):
            return jsonify(error="Email or password is incorrect."), 401
        login_user(user, remember=False, fresh=True)
        session.permanent = True
        return jsonify(authenticated=True, email=user.email)

    @app.post("/api/logout")
    @login_required
    def logout():
        logout_user()
        return jsonify(authenticated=False)

    @app.post("/api/chat")
    @login_required
    @limiter.limit("20 per minute")
    def chat():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("message"), str):
            return jsonify(error="Provide a message as a string."), 400
        message = payload["message"].strip()
        if not message:
            return jsonify(error="Enter a message before sending."), 400
        if len(message) > MAX_MESSAGE_LENGTH:
            return jsonify(error=f"Messages must be {MAX_MESSAGE_LENGTH} characters or fewer."), 400
        if payload.get("externalProcessingConsent") is not True:
            return jsonify(error="Consent is required before sending your question to Hugging Face."), 400

        report = None
        report_id = payload.get("reportId")
        if report_id is not None:
            if not isinstance(report_id, int) or isinstance(report_id, bool):
                return jsonify(error="Select a valid saved report."), 400
            record = ReportRecord.query.filter_by(id=report_id, user_id=current_user.id).first()
            if record is None:
                return jsonify(error="The selected report was not found."), 404
            report = {
                "summary": record.summary,
                "results": json.loads(record.results_json),
            }

        sources = retrieve_sources(message, report["results"] if report else None)
        answer = generate_grounded_answer(message, report, sources)
        entry = ChatEntry(user_id=current_user.id, question=message, answer=answer)
        db.session.add(entry)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.exception("Chat history could not be saved")
            return jsonify(error="Your reply could not be saved. Please try again."), 500
        return jsonify(
            answer=entry.answer,
            createdAt=entry.created_at.isoformat(),
            sources=[{"title": source["title"], "url": source["url"]} for source in sources],
        )

    @app.get("/api/chat/history")
    @login_required
    def chat_history():
        entries = (
            ChatEntry.query.filter_by(user_id=current_user.id)
            .order_by(ChatEntry.created_at.asc(), ChatEntry.id.asc())
            .all()
        )
        return jsonify(
            entries=[
                {
                    "question": entry.question,
                    "answer": entry.answer,
                    "createdAt": entry.created_at.isoformat(),
                    "sources": citations_from_answer(entry.answer),
                }
                for entry in entries
            ]
        )

    @app.delete("/api/chat/history")
    @login_required
    def clear_chat_history():
        try:
            ChatEntry.query.filter_by(user_id=current_user.id).delete(synchronize_session=False)
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.exception("Chat history could not be cleared")
            return jsonify(error="Your chat history could not be cleared. Please try again."), 500
        return jsonify(cleared=True)

    @app.post("/api/reports")
    @login_required
    @limiter.limit("10 per hour")
    def reports():
        if request.mimetype != "multipart/form-data":
            return jsonify(error="Send the report as a multipart file upload."), 415
        files = request.files.getlist("report")
        if len(files) != 1 or not files[0].filename:
            return jsonify(error="Choose exactly one report file."), 400
        report = files[0]
        filename = Path(report.filename.replace("\\", "/")).name
        data = report.stream.read(MAX_UPLOAD_SIZE + 1)
        analysis = analyze_report(filename, data, validate_report)
        record = ReportRecord(
            user_id=current_user.id,
            filename=filename[:255],
            summary=analysis["summary"],
            extraction_method=analysis["extractionMethod"],
            results_json=json.dumps(analysis["results"]),
        )
        db.session.add(record)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.exception("Report results could not be saved")
            return jsonify(error="Extracted report results could not be saved. Please try again."), 500
        return jsonify(
            report=record.to_dict(),
            message=f"{filename} processed. The original file was discarded; extracted results were saved to your account.",
        ), 201

    @app.get("/api/reports")
    @login_required
    def report_history():
        records = (
            ReportRecord.query.filter_by(user_id=current_user.id)
            .order_by(ReportRecord.created_at.desc(), ReportRecord.id.desc())
            .all()
        )
        return jsonify(reports=[record.to_dict() for record in records])

    @app.get("/api/reports/<int:report_id>")
    @login_required
    def report_detail(report_id):
        record = ReportRecord.query.filter_by(id=report_id, user_id=current_user.id).first()
        if record is None:
            return jsonify(error="Report not found."), 404
        return jsonify(report=record.to_dict())

    @app.get("/api/reports/<int:report_id>/download")
    @login_required
    def download_report_summary(report_id):
        record = ReportRecord.query.filter_by(id=report_id, user_id=current_user.id).first()
        if record is None:
            return jsonify(error="Report not found."), 404
        response = jsonify(report=record.to_dict())
        response.headers["Content-Disposition"] = f'attachment; filename="mediscan-report-{record.id}.json"'
        return response

    @app.delete("/api/reports/<int:report_id>")
    @login_required
    def delete_report(report_id):
        record = ReportRecord.query.filter_by(id=report_id, user_id=current_user.id).first()
        if record is None:
            return jsonify(error="Report not found."), 404
        try:
            db.session.delete(record)
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.exception("Report history could not be deleted")
            return jsonify(error="The saved report could not be deleted. Please try again."), 500
        return jsonify(deleted=True)

    with app.app_context():
        db.create_all()

    return app


app = create_app()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))
